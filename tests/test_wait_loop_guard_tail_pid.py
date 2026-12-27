"""wait-loop-guard: where `gnutail` is on PATH (there `tail` is uutils, whose `--pid` wait spins), `tail --pid` is refused and
the messages name `gnutail`; without `gnutail` it passes."""
import contextlib
import os
import unittest

from _support import decision, env_for, reason, run_hook, temp_home

REFUSED = [
    "tail --pid=123 -f /dev/null",
    "tail -f /dev/null --pid 123",
    "/usr/bin/tail --pid=$pid -f /dev/null",
    "pid=$!; timeout 600 tail --pid=$pid -f /dev/null; echo done",
    "nohup tail --pid=123 -f /dev/null &",
    "sudo -u app tail --pid=123 -f /dev/null",
    "bash -c 'tail --pid=123 -f /dev/null'",
    "timeout 60 bash -c \"tail --pid=123 -f /dev/null; echo done\"",
    "eval 'tail --pid=123 -f /dev/null'",
    "x=$(tail --pid=123 -f app.log)",
]

ALLOWED = [
    "gnutail --pid=123 -f /dev/null",
    "/usr/bin/gnutail --pid=123 -f /dev/null",
    "echo 'tail --pid=123 -f /dev/null'",
    "grep -rn 'tail --pid' ~/project",
    "git commit -m 'fix: tail --pid=1 spins'",
    "cat <<'EOF' > w.sh\ntail --pid=123 -f /dev/null\nEOF",
    "ls # tail --pid=123",
    "tail -n 5 app.log; echo --pid=1",
    "tail -- --pid=1",
    "tail -f /dev/null --pid=123  # wait-loop-guard: ok",
]

SELF_MATCH = 'until ! pgrep -f "bash tests/run.sh" >/dev/null; do sleep 5; done'


@contextlib.contextmanager
def guard(gnutail):
    """A function running the guard on one command, with a PATH that holds `gnutail` or nothing, whatever this machine has."""
    with temp_home() as home:
        bin_dir = os.path.join(home, "bin")
        os.mkdir(bin_dir)
        if gnutail:
            path = os.path.join(bin_dir, "gnutail")
            with open(path, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            os.chmod(path, 0o755)
        env = env_for(home, PATH=bin_dir)

        def run(command):
            rc, out, err = run_hook("wait-loop-guard.py", {"tool_name": "Bash", "tool_input": {"command": command}}, env)
            assert rc == 0, err
            return out

        yield run


class TailPid(unittest.TestCase):
    def test_refused_where_gnutail_is_installed(self):
        with guard(gnutail=True) as run:
            for command in REFUSED:
                with self.subTest(command=command):
                    out = run(command)
                    self.assertEqual(decision(out), "deny")
                    self.assertIn("Run `gnutail ", reason(out))
                    self.assertNotIn("wait loop", reason(out))
            self.assertIn("Run `gnutail --pid=$pid -f /dev/null`.", reason(run("timeout 600 tail --pid=$pid -f /dev/null")))

    def test_text_gnutail_and_the_bypass_pass(self):
        with guard(gnutail=True) as run:
            for command in ALLOWED:
                with self.subTest(command=command):
                    self.assertEqual(decision(run(command)), "allow")

    def test_passes_without_gnutail(self):
        with guard(gnutail=False) as run:
            for command in REFUSED:
                with self.subTest(command=command):
                    self.assertEqual(decision(run(command)), "allow")

    def test_the_self_match_fix_names_the_tail_that_works_here(self):
        for gnutail, tail in ((True, "gnutail"), (False, "tail")):
            with self.subTest(tail=tail), guard(gnutail) as run:
                self.assertIn(f"`{tail} --pid=$pid -f /dev/null`", reason(run(SELF_MATCH)))


if __name__ == "__main__":
    unittest.main()
