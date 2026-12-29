"""The PreToolUse guards that can refuse run from one entry, pre-tool-checks.sh: each keeps its 60 s, and pre-tool-checks.py
starts a guard only for the tools it is for and, where the guard's own first check can be asked of the raw payload, only when a
word of it is there. No refusal may be lost by either.

The entry is run as hooks.json writes it, with sh and with bash: against the real guards, where each refusal must be the direct
run's, and against stubs that record their stdin, where every payload a guard's first check reads must reach it."""
import importlib.util
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import unittest

import _support as S
import test_gbrain_redirect_guard as G

SHELLS = [s for s in ("sh", "bash") if shutil.which(s)]
GUARDS = ("build-stops.py", "board-repo-guard.py", "gbrain-redirect-guard.py", "subagent-model-gate.py", "wait-loop-guard.py",
          "front-watch-gate.py")
NOTES = ("recurring-job-note.py", "handoff-item-note.py")
TESTED = ("board-repo-guard.py", "wait-loop-guard.py", "front-watch-gate.py")
PROJECT = "prj_testproj"
FRONT = "acme-front"
LOOP = "while pgrep -f deploy.sh; do sleep 5; done"


def payload(tool, inp, **more):
    ev = {"session_id": "s", "transcript_path": "/tmp/t.jsonl", "cwd": "/tmp", "hook_event_name": "PreToolUse", "tool_name": tool,
          "tool_input": inp, "tool_use_id": "toolu_1"}
    ev.update(more)
    return json.dumps(ev, separators=(",", ":"))


def bash(command, **more):
    return payload("Bash", dict({"command": command}, **more))


def escaped(data, word):
    """`data` with the first letter of `word` written as a JSON escape: the same event, without the word in its bytes."""
    assert word in data
    return data.replace(word, "\\u%04x" % ord(word[0]) + word[1:], 1)


def module(script):
    spec = importlib.util.spec_from_file_location("guard_prefilter_" + script[:-3].replace("-", "_"), os.path.join(S.HOOKS, script))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def shell(command, data, env, sh="sh"):
    return subprocess.run([sh, "-c", command], input=data.encode(), capture_output=True, env=env, cwd=env.get("HOME", env["CLAUDE_PLUGIN_ROOT"]), timeout=60)


def command():
    return S.entry()["command"]


class Timeouts(unittest.TestCase):
    def test_every_guard_that_can_refuse_has_a_minute_and_the_entry_more(self):
        rows = {c[0]: c[3] for c in S.checks_module().CHECKS}
        self.assertEqual(sorted(rows), sorted(GUARDS + NOTES))
        for script in GUARDS:
            self.assertEqual(rows[script], 60, script)
        self.assertGreater(S.entry()["timeout"], max(rows.values()))


class Home(unittest.TestCase):
    def setUp(self):
        cm = S.temp_home()
        self.home = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)


class RefusalsSurvive(Home):
    def root(self):
        return S.ROOT

    def env(self, **extra):
        conf = os.path.join(self.home, ".config", "stackshot")
        os.makedirs(conf, exist_ok=True)
        with open(os.path.join(conf, "stackshot.toml"), "w", encoding="utf-8") as f:
            f.write('[github]\nsync = true\nissues_repo = "acme/board"\n')
        roles = os.path.join(self.home, "roles.json")
        with open(roles, "w", encoding="utf-8") as f:
            json.dump({"sessions": {FRONT: {"role": "front", "project": PROJECT}}}, f)
        env = S.env_for(self.home, BUILD_STOPS_NAME=FRONT, BUILD_STOPS_ROLES=roles, CLAUDE_PLUGIN_ROOT=self.root(),
                        STACKSHOT_DIR=S.make_stub_stackshot(self.home, catalog=False),
                        STACKSHOT_PLUGIN_BUILD_STOPS=json.dumps({"projects": {PROJECT: {"short": "Acme", "repos": ["acme/code"]}}}), **extra)
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env["PATH"]
        return env

    def refused(self, script, data, env):
        direct = subprocess.run([sys.executable, os.path.join(S.HOOKS, script)], input=data.encode(), capture_output=True, env=env,
                                cwd=self.home, timeout=60)
        self.assertEqual(S.decision(direct.stdout.decode()), "deny", (script, data[:200]))
        for sh in SHELLS:
            p = shell(command(), data, env, sh)
            out = p.stdout.decode()
            self.assertEqual((p.returncode, S.decision(out)), (0, "deny"), (sh, script, data[:200], p.stderr))
            self.assertIn(S.reason(direct.stdout.decode()), S.reason(out), (sh, script, data[:200]))

    def test_board_repo_guard(self):
        env = self.env()
        write = bash("gh issue close 5 -R acme/board")
        github = payload("mcp__github__issue_write", {"method": "create", "owner": "acme", "repo": "board", "title": "t"})
        for data in (write, bash("cd /tmp &&\ngh issue close 5 -R acme/board"), bash("bash -c 'gh issue close 5 -R acme/board'"),
                     escaped(write, "gh issue"), bash("gh issue close 5 -R acme/board # " + "x" * 40_000), github,
                     github.replace('"owner"', '"Owner"').replace('"repo"', '"REPO"'), escaped(escaped(github, "owner"), "repo")):
            self.refused("board-repo-guard.py", data, env)

    def test_wait_loop_guard(self):
        env = self.env()
        for data in (bash(LOOP), bash("echo a\n" + LOOP), escaped(escaped(bash(LOOP), "while"), "pgrep"),
                     bash(LOOP + " # " + "x" * 40_000), bash("tail -f x.log | grep -m1 ready")):
            self.refused("wait-loop-guard.py", data, env)

    def test_front_watch_gate(self):
        env = self.env()
        floor = bash("gh run watch 1")
        for data in (floor, escaped(floor, "gh run"), bash("gh run watch 1 # " + "x" * 40_000),
                     payload("Monitor", {"command": "tail -f x.log", "description": "d"}),
                     payload("ScheduleWakeup", {"delaySeconds": 60, "reason": "look", "prompt": "p"}),
                     payload("CronCreate", {"cron": "* * * * *", "prompt": "p"}),
                     bash("sleep 600 && cat done.txt", run_in_background=True), bash('w""atch -n5 ls', run_in_background=True)):
            self.refused("front-watch-gate.py", data, env)

    def test_build_stops(self):
        repo = S.make_git_stub(os.path.join(self.home, "code"), "git@github.com:acme/code.git")
        env = self.env()
        edit = payload("Write", {"file_path": os.path.join(repo, "a.py"), "content": "x"}, cwd=repo)
        redirect = payload("Bash", {"command": "echo x > a.py"}, cwd=repo)
        self.refused("build-stops.py", edit, env)
        self.refused("build-stops.py", redirect, env)
        default = os.path.join(self.home, ".local", "state", "stackshot", "roles.json")
        os.makedirs(os.path.dirname(default))
        os.replace(env.pop("BUILD_STOPS_ROLES"), default)
        self.refused("build-stops.py", edit, env)

    def test_gbrain_redirect_guard(self):
        world = G.Env(self.home)
        env = dict(world.env, CLAUDE_PLUGIN_ROOT=self.root())
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env["PATH"]
        direct = payload(G.GB + "put_page", {"slug": G.STUB, "content": "x"})
        portal = payload(G.PX, {"code": 'await codemode.gbrain_put_page({slug: "%s", content: "x"})' % G.STUB})
        for data in (direct, direct.replace("GBrain", "GBRAIN"), escaped(direct, "GBrain"), portal,
                     payload(G.GB + "put_page", {"slug": G.STUB, "content": "x" * 40_000})):
            self.refused("gbrain-redirect-guard.py", data, env)

    def test_subagent_model_gate(self):
        self.refused("subagent-model-gate.py", payload("Agent", {"model": "opus", "prompt": "p"}), self.env())


class GuardRuns(Home):
    """A stub in each check's place records its stdin."""

    def setUp(self):
        super().setUp()
        stub = "import os, sys\nopen(os.path.join(os.environ['RUNS'], os.path.basename(__file__)), 'a').write(sys.stdin.read())\n"
        root = S.plugin_copy(self.home, stub, GUARDS + NOTES)
        self.runs = os.path.join(self.home, "runs")
        os.mkdir(self.runs)
        self.env = {"HOME": self.home, "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                    "CLAUDE_PLUGIN_ROOT": root, "RUNS": self.runs}
        self.seen = {}

    def ran(self, script, data, sh="sh"):
        """Whether `script` got this payload; one run of the entry answers for every script."""
        if (data, sh, tuple(self.env.items())) not in self.seen:
            for name in os.listdir(self.runs):
                os.remove(os.path.join(self.runs, name))
            p = shell(command(), data, self.env, sh)
            self.assertEqual((p.returncode, p.stderr), (0, b""), data[:200])
            self.seen[data, sh, tuple(self.env.items())] = {n: S.read(os.path.join(self.runs, n)) for n in os.listdir(self.runs)}
        got = self.seen[data, sh, tuple(self.env.items())].get(script)
        if got is None:
            return False
        self.assertEqual(got, data)                                # whole and once
        return True

    def test_every_call_the_guards_first_check_reads_reaches_it(self):
        board, wait = module("board-repo-guard.py"), module("wait-loop-guard.py")
        words = ["gh", "pr", "pgrep", "pkill", "pidof", "while", "until", "journalctl", "tail", "ls", "g", "h", "\\", '"', "'",
                 "\n", " ", ";", "|", "$(", ")", "-f", "watch", "é", "\x1b"]
        keys = ["owner", "Owner", "REPO", "head_repo", "slug", "code", "title"]
        rng = random.Random(1)
        read = dict.fromkeys(TESTED, 0)
        for i in range(400):
            sh = SHELLS[i % len(SHELLS)]
            cmd = "".join(rng.choice(words) for _ in range(rng.randint(1, 12)))
            background = rng.random() < 0.3
            data = bash(cmd, run_in_background=background)
            floor = bool(re.search(r"\bgh\b", cmd))
            for script, wants in (("board-repo-guard.py", "gh" in cmd and bool(board.GH_WORD.search(cmd))),
                                  ("wait-loop-guard.py", bool(wait.FAST.search(cmd))),
                                  ("front-watch-gate.py", floor or background)):
                got = self.ran(script, data, sh)
                if wants:
                    read[script] += 1
                    self.assertTrue(got, (script, cmd))
            inp = {rng.choice(keys): rng.choice(["a", "codemode.x()", "owner", "gh"])}
            if board.mcp_worth_reading(inp):
                read["board-repo-guard.py"] += 1
                self.assertTrue(self.ran("board-repo-guard.py", payload("mcp__x__get", inp), sh), inp)
        for script, n in read.items():
            self.assertGreater(n, 40, script)

    def test_a_plain_call_starts_no_interpreter(self):
        for sh in SHELLS:
            for script in ("board-repo-guard.py", "wait-loop-guard.py", "front-watch-gate.py"):
                self.assertFalse(self.ran(script, bash("ls -la"), sh), script)
            self.assertFalse(self.ran("board-repo-guard.py", payload("mcp__x__get", {"id": "a"}), sh))

    def test_a_large_or_escaped_payload_reaches_the_guard_untested(self):
        for sh in SHELLS:
            for script in TESTED:
                self.assertTrue(self.ran(script, bash("x" * 40_000), sh), script)
                self.assertTrue(self.ran(script, bash("\x1b"), sh), script)

    def test_build_stops_is_skipped_only_without_a_roles_file(self):
        script, data = "build-stops.py", bash("ls")
        for sh in SHELLS:
            self.assertFalse(self.ran(script, data, sh))
        roles = os.path.join(self.home, "elsewhere.json")
        open(roles, "w").close()
        self.seen.clear()
        self.env["BUILD_STOPS_ROLES"] = roles
        self.assertTrue(self.ran(script, data))
        del self.env["BUILD_STOPS_ROLES"]
        default = os.path.join(self.home, ".local", "state", "stackshot")
        os.makedirs(default)
        open(os.path.join(default, "roles.json"), "w").close()
        self.seen.clear()
        self.assertTrue(self.ran(script, data))
        os.remove(os.path.join(default, "roles.json"))
        self.seen.clear()
        del self.env["HOME"]                              # Python then takes the home from the password file: the shell must not guess
        self.assertTrue(self.ran(script, data))

    @unittest.skipUnless(shutil.which("dash"), "dash is not installed")
    def test_repeated_near_matches_are_decided_quickly_under_dash(self):
        for unit in ("g", "owne", "rep", "codemod", "whil", "tai", "journalct", "run_in_backgroun", "Monito", "\\"):
            data = bash((unit * 31_000)[:15_000])
            for script in TESTED:
                t = time.monotonic()
                self.ran(script, data, "dash")
                self.assertLess(time.monotonic() - t, 5, (unit, script))


if __name__ == "__main__":
    unittest.main()
