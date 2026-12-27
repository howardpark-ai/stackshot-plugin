"""The PostToolUse shell prefilters of hooks.json: a shell test stands in front of two scripts, so that a Bash call that can need
neither starts no interpreter. No note or page touch may be lost or doubled by it.

The handlers are run as hooks.json writes them, with sh and with bash. Each script is a stub that records its stdin, except where a
test compares the real script's output with and without the prefilter."""
import fnmatch
import importlib.util
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import time
import unittest

import _support as S

SHELLS = [s for s in ("sh", "bash") if shutil.which(s)]
TOUCH_RULES = ("*git*commit*", "*git*push*", "*gh*pr*", "*deploy*.sh*", "*release*.sh*")
PR = "https://github.com/acme/widgets/pull/7"

COMMANDS = [
    "ls", "echo ok", "gh --version", "tmux -V", "tmux capture-pane -p", "tmux -L x capture-pane -pe", "tmux capturep -t a",
    "cd /tmp && tmux capture-pane -p", "tmux capture-pane -p; gh pr create -t a", 'echo "$(tmux capture-pane -p)"',
    "echo `tmux capture-pane -p`", "{ tmux capture-pane -p; }", "f() { tmux capture-pane -p; }; f", "X=1 tmux capture-pane -p",
    "timeout 5 tmux capture-pane -p", "bash -c 'tmux capture-pane -p'", "bash <<'EOF'\ntmux capture-pane -p\nEOF", "tmux \\\n capture-pane",
    "gh pr create --fill", "gh issue create -t a -b b", "gh repo create acme/x --private", "gh -R acme/widgets pr create -f",
    "gh pr merge 7", 'gh pr create --body "$(cat <<\'EOF\'\nhello\nEOF\n)"', "bash <<'EOF'\ngh pr create -f\nEOF",
    "git commit -m x", "git -C /tmp/x commit -m x", "git push", "git status && git push origin x", "bash <<'EOF'\ngit push\nEOF",
    "echo $(git commit -m x)", "./deploy.sh", "bash scripts/release.sh --now", "git log", "echo merge",
]


def hooks():
    return json.loads(S.read(os.path.join(S.HOOKS, "hooks.json")))["hooks"]["PostToolUse"]


def handlers(script):
    return [(g["matcher"], h) for g in hooks() for h in g["hooks"] if script in h["command"]]


def bash_handler(script):
    [h] = [h for m, h in handlers(script) if m == "Bash"]
    return h["command"]


def payload(cmd, stdout="", keys=None):
    ev = {"session_id": "s", "transcript_path": "/tmp/t.jsonl", "cwd": "/tmp", "hook_event_name": "PostToolUse", "tool_name": "Bash",
          "tool_input": {"command": cmd}, "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False},
          "tool_use_id": "toolu_1"}
    if keys:
        ev = {k: ev[k] for k in keys}
    return json.dumps(ev, separators=(",", ":"))


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def stub_root(home):
    """A plugin root whose two scripts append their stdin to a file, one line per run."""
    root = os.path.join(home, "plugin")
    os.makedirs(os.path.join(root, "hooks"))
    write(os.path.join(root, "hooks", "post-tool-note.py"),
            "import os, sys\nopen(os.environ['RUNS'], 'a').write(sys.stdin.read() + '\\n')\n")
    write(os.path.join(root, "hooks", "claude-project-page.sh"), 'cat >> "$RUNS"; echo >> "$RUNS"\n')
    shutil.copy(os.path.join(S.HOOKS, "cached.py"), os.path.join(root, "hooks"))
    return root


def shell(command, data, env, sh="sh"):
    return subprocess.run([sh, "-c", command], input=data.encode(), capture_output=True, env=env, timeout=30)


class Prefilter(unittest.TestCase):
    def ran(self, command, data, sh="sh"):
        """How many times the stub ran for one payload, after checking it got the payload whole."""
        runs = os.path.join(self.home, "runs")
        if os.path.exists(runs):
            os.remove(runs)
        p = shell(command, data, dict(self.env, RUNS=runs), sh)
        self.assertEqual((p.returncode, p.stderr), (0, b""), data[:200])
        if not os.path.exists(runs):
            return 0
        got = S.read(runs).splitlines()
        self.assertEqual(set(got), {data})
        return len(got)

    def setUp(self):
        cm = S.temp_home()
        self.home = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.env = {"HOME": self.home, "PATH": os.environ["PATH"], "CLAUDE_PLUGIN_ROOT": stub_root(self.home)}

    def test_one_bash_handler_each_and_no_if_rule(self):
        for script in ("post-tool-note.py", "claude-project-page.sh"):
            mine = [(m, h) for m, h in handlers(script) if m == "Bash"]
            self.assertEqual(len(mine), 1, script)
            self.assertNotIn("if", mine[0][1])
        self.assertEqual(sorted(m for m, _ in handlers("post-tool-note.py")), ["Bash", "mcp__.*"])
        self.assertEqual(sorted(m for m, _ in handlers("claude-project-page.sh")), ["Bash", "mcp__.*|SendMessage"])

    def test_note_runs_once_whenever_the_script_would_note(self):
        spec = importlib.util.spec_from_file_location("post_tool_note_prefilter", os.path.join(S.HOOKS, "post-tool-note.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.anchor_note = lambda ev, url, trusted=False: "anchor " + url
        command = bash_handler("post-tool-note.py")
        outputs = ["", "a\nb", PR, "made https://github.com/acme/widgets/issues/3\n", "https://github.com/acme/x"]
        rng = random.Random(1)
        words = ["gh", "pr", "create", "tmux", "capture-pane", "-p", "&&", ";", "|", "\n", "'", '"', "$(", ")", "echo", "issue", "repo"]
        generated = [" ".join(rng.choice(words) for _ in range(rng.randint(1, 9))) for _ in range(200)]
        noted = 0
        for i, (cmd, out) in enumerate(itertools.chain(itertools.product(COMMANDS, outputs), ((c, PR) for c in generated))):
            data = payload(cmd, out)
            wants = bool(mod.notes(json.loads(data)))
            noted += wants
            got = self.ran(command, data, SHELLS[i % len(SHELLS)])
            self.assertLessEqual(got, 1)
            if wants:
                self.assertEqual(got, 1, (cmd, out))
        self.assertGreater(noted, 40)

    def test_note_skips_a_call_that_can_carry_none(self):
        command = bash_handler("post-tool-note.py")
        for sh in SHELLS:
            for cmd, out in (("ls", "a"), ("gh --version", "gh version 2"), ("tmux -V", "tmux 3.4"), ("echo $(date)", "highlight")):
                self.assertEqual(self.ran(command, payload(cmd, out), sh), 0, cmd)

    def test_note_output_is_the_same_through_the_prefilter(self):
        env = dict(self.env, CLAUDE_PLUGIN_ROOT=S.ROOT)
        script = os.path.join(S.HOOKS, "post-tool-note.py")
        for cmd in ("tmux capture-pane -p", "tmux capture-pane -pe", "{ tmux capture-pane -p; }", "bash <<'EOF'\ntmux capture-pane\nEOF"):
            data = payload(cmd, "text")
            direct = subprocess.run([sys.executable, script], input=data.encode(), capture_output=True, env=env, timeout=30)
            through = shell(bash_handler("post-tool-note.py"), data, env)
            self.assertIn(b"additionalContext", direct.stdout)
            self.assertEqual((through.returncode, through.stdout), (direct.returncode, direct.stdout), cmd)

    def test_touch_runs_once_for_every_command_the_rules_named(self):
        command = bash_handler("claude-project-page.sh")
        for sh in SHELLS:
            for cmd in COMMANDS:
                named = any(fnmatch.fnmatchcase(cmd, rule) for rule in TOUCH_RULES)
                self.assertEqual(self.ran(command, payload(cmd, "out"), sh), int(named), (sh, cmd))

    def test_touch_reads_the_command_not_the_output(self):
        command = bash_handler("claude-project-page.sh")
        for sh in SHELLS:
            self.assertEqual(self.ran(command, payload("cat notes", "git commit, git push, gh pr, ./deploy.sh"), sh), 0)
            self.assertEqual(self.ran(command, payload('echo \'"tool_response"\'; git push', ""), sh), 1)

    def test_touch_runs_when_the_payload_has_another_shape(self):
        command = bash_handler("claude-project-page.sh")
        for keys in (("tool_name", "tool_response", "tool_input"), ("tool_name", "tool_input")):
            self.assertEqual(self.ran(command, payload("ls", "a", keys)), 1, keys)

    def test_a_large_payload_is_decided_quickly(self):
        big = "git high tmux " * 40_000
        for sh in SHELLS:
            for script in ("post-tool-note.py", "claude-project-page.sh"):
                t = time.monotonic()
                self.ran(bash_handler(script), payload("git log", big), sh)
                self.assertLess(time.monotonic() - t, 5, (sh, script))   # the hooks have 10 s in all

    def test_a_payload_over_the_size_limit_goes_to_the_script_untested(self):
        command = bash_handler("claude-project-page.sh")
        for sh in SHELLS:
            self.assertEqual(self.ran(command, payload("ls", "x" * 40_000), sh), 1)
            self.assertEqual(self.ran(command, payload("ls", "x" * 20_000), sh), 0)

    @unittest.skipUnless(shutil.which("dash"), "dash is not installed")
    def test_repeated_near_matches_are_decided_quickly_under_dash(self):
        # A pattern with two stars in a row of words is quadratic: every start of the first word scans on for the second.
        for unit in ("git ", "gh ", "g", "deploy ", "release ", ".sh ", "tmux ", "github.co"):
            for size in (31_000, 1_000_000):
                text = (unit * size)[:size]
                for data in (payload(text), payload("ls", text)):
                    for script in ("post-tool-note.py", "claude-project-page.sh"):
                        t = time.monotonic()
                        self.ran(bash_handler(script), data, "dash")
                        self.assertLess(time.monotonic() - t, 5, (unit, size, script))   # the hooks have 10 s in all


if __name__ == "__main__":
    unittest.main()
