"""The one PreToolUse entry (pre-tool-checks.sh, pre-tool-checks.py): a broken bundle still refuses what each guard refuses, one check's hang or
crash leaves the others' answers, several answers are joined with any refusal winning, and a block by exit status stays one."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

import _support as S
import test_guard_prefilter as P

# ways for pre-tool-checks.py not to do its work
BREAKS = {
    "syntax": "def (:\n",
    "empty": "",
    "raises": "raise RuntimeError('broken')\n",
    "ends quietly": "import sys\nsys.exit(0)\n",
}


def broken(text):
    """RefusalsSurvive's tests again, every guard's refusal, on a plugin whose pre-tool-checks.py is `text`."""
    class Broken(P.RefusalsSurvive):
        def root(self):
            if not hasattr(self, "_root"):
                self._root = S.plugin_copy(self.home, text, ("pre-tool-checks.py",))
            return self._root
    return Broken


BrokenBySyntax = broken(BREAKS["syntax"])
BrokenEmpty = broken(BREAKS["empty"])
BrokenByRaising = broken(BREAKS["raises"])
BrokenByEndingQuietly = broken(BREAKS["ends quietly"])


class BrokenForks(P.RefusalsSurvive):
    """pre-tool-checks.py runs, but its forks cannot reach their scripts."""

    def root(self):
        if not hasattr(self, "_root"):
            self._root = S.plugin_copy(self.home)
            path = os.path.join(self._root, "hooks", "pre-tool-checks.py")
            text = S.read(path)
            mark = "        os.setpgid(0, 0)\n"
            assert mark in text
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace(mark, "        raise OSError('broken')\n" + mark))
        return self._root


ALLOW = "import json\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext': %r}}))\n"
DENY = ("import json\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',\n"
        "                                                 'permissionDecisionReason': %r}}))\n")


class Home(unittest.TestCase):
    def setUp(self):
        cm = S.temp_home()
        self.home = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def plugin(self, stubs):
        """A plugin whose every check says nothing, except those `stubs` gives a text."""
        root = S.plugin_copy(self.home)
        for name, *_ in S.checks_module().CHECKS:
            with open(os.path.join(root, "hooks", name), "w", encoding="utf-8") as f:
                f.write(stubs.get(name, ""))
        return root

    def run_entry(self, data, root, sh="sh", **env):
        env = S.env_for(self.home, CLAUDE_PLUGIN_ROOT=root, **env)
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env["PATH"]
        return subprocess.run([sh, "-c", S.entry()["command"]], input=json.dumps(data).encode(), capture_output=True, env=env,
                              cwd=self.home, timeout=60)


BASH = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "gh pgrep while"}}


class Answers(Home):
    def test_refusals_and_notes_of_several_checks_are_joined(self):
        root = self.plugin({"board-repo-guard.py": DENY % "no one", "wait-loop-guard.py": DENY % "no two",
                            "recurring-job-note.py": ALLOW % "a note"})
        p = self.run_entry(BASH, root)
        out = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual((p.returncode, out["permissionDecision"], out["permissionDecisionReason"], out["additionalContext"]),
                         (0, "deny", "no one\n\nno two", "a note"), p.stderr)

    def test_a_crashed_and_a_hung_check_leave_the_others_answers(self):
        root = self.plugin({"board-repo-guard.py": "raise SystemExit(1)\n", "wait-loop-guard.py": "import time\ntime.sleep(60)\n",
                            "front-watch-gate.py": DENY % "no"})
        path = os.path.join(root, "hooks", "pre-tool-checks.py")
        text, n = re.subn(r'("wait-loop-guard\.py", "Bash", holds\([^)]*\)), 60\)', r"\1, 1)", S.read(path))
        self.assertEqual(n, 1)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        p = self.run_entry(BASH, root)
        self.assertEqual((p.returncode, S.decision(p.stdout.decode()), S.reason(p.stdout.decode())), (0, "deny", "no"), p.stderr)

    def test_each_check_is_started_for_its_own_tools(self):
        say = {name: ALLOW % name for name, *_ in S.checks_module().CHECKS}
        root = self.plugin(say)
        roles = os.path.join(self.home, "roles.json")
        open(roles, "w").close()
        words = "gh pgrep run_in_background"
        for tool, names in (
                ("Bash", "build-stops board-repo wait-loop recurring-job front-watch"), ("Edit", "build-stops recurring-job"),
                ("Write", "build-stops recurring-job"), ("MultiEdit", "build-stops recurring-job"), ("NotebookEdit", "build-stops"),
                ("Agent", "subagent-model"), ("Task", "subagent-model"), ("CronCreate", "recurring-job front-watch"),
                ("Skill", "recurring-job"), ("SendMessage", "handoff"), ("ScheduleWakeup", "front-watch"),
                ("Monitor", "front-watch"), ("mcp__x__y", "board-repo gbrain handoff"), ("Read", "")):
            data = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"owner": words}}
            p = self.run_entry(data, root, BUILD_STOPS_ROLES=roles)
            said = S.context(p.stdout.decode()).split()
            self.assertEqual([s.split("-")[0] for s in said], [n.split("-")[0] for n in names.split()], (tool, p.stderr))

    def test_the_entry_matcher_covers_every_check(self):
        [group] = json.loads(S.read(os.path.join(S.HOOKS, "hooks.json")))["hooks"]["PreToolUse"]
        entry = set(group["matcher"].split("|"))
        for name, tools, _, _ in S.checks_module().CHECKS:
            self.assertLessEqual(set(tools.split("|")), entry, name)


    def test_a_block_by_exit_status_stays_one_alone_and_among_others(self):
        blocks = "import sys\nsys.stdin.read()\nsys.stderr.write('not now')\nsys.exit(2)\n"
        root = self.plugin({"subagent-model-gate.py": blocks, "wait-loop-guard.py": blocks})
        for data in (dict(BASH, tool_name="Agent"), BASH):
            for text in (None, *BREAKS.values()):
                if text is not None:
                    with open(os.path.join(root, "hooks", "pre-tool-checks.py"), "w", encoding="utf-8") as f:
                        f.write(text)
                p = self.run_entry(data, root)
                self.assertEqual(p.returncode, 2, (data["tool_name"], text, p.stderr))
                self.assertIn(b"not now", p.stderr)
            shutil.copy(os.path.join(S.HOOKS, "pre-tool-checks.py"), os.path.join(root, "hooks"))


class Fallback(unittest.TestCase):
    def test_the_shell_names_every_check(self):
        text = S.read(os.path.join(S.HOOKS, "pre-tool-checks.sh")).replace("\\\n", " ")
        [line] = re.findall(r"^for check in (.*?); do$", text, re.M)
        self.assertEqual(line.split(), [name for name, *_ in S.checks_module().CHECKS])


if __name__ == "__main__":
    unittest.main()
