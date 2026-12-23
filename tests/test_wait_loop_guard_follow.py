"""wait-loop-guard: a follow (`journalctl -f`, `tail -f`) read up to the first match, through a pipe or (by the
shell's `grep` function) a process substitution, is refused."""
import json
import unittest

from _support import decision, env_for, reason, run_hook, temp_home

REFUSED = [
    "timeout 600 journalctl -u app.service -f | grep -m1 'ready'",
    "journalctl -fu app.service | grep -m 1 ready",
    "sudo journalctl --follow -n0 | grep --max-count=1 ready",
    "timeout 600 tail -f /var/log/app.log | grep -m1 ready",
    "tail -n0 -F app.log | grep -Em1 'a|b'",
    "tail --follow=name app.log | grep --max-count 1 ready",
    "tail -100f app.log 2>&1 | grep -m1 ready",
    "tail -f app.log |& command grep -m1 ready",
    "tail -f app.log | timeout 60 grep -m1 ready",
    "tail -f app.log | grep --line-buffered app | grep -m1 ready",
    "tail -f app.log |\n  grep -m1 ready",
    "x=$(journalctl -f | grep -m1 ready); echo \"$x\"",
    "bash -c 'tail -f app.log | grep -m1 ready'",
    "if journalctl -f | grep -q ready; then echo up; fi",
    "tail -f app.log | grep --quiet ready",
    "tail -f app.log | head -n1",
    "tail -f app.log | head -n 1",
    "tail -f app.log | grep --line-buffered ready | head -1",
    "grep -m1 ready < <(timeout 600 journalctl -u app.service -f)",
    "grep -q ready < <(tail -f app.log)",
    "grep -m 1 ready <(timeout 600 tail -F app.log)",
    "LC_ALL=C grep --max-count=1 ready < <(tail --follow app.log)",
    "x=$(grep -m1 ready < <(journalctl -fu app.service)); echo \"$x\"",
    "if grep -q ready < <(timeout 60 tail -f app.log); then echo up; fi",
    "grep -m1 ready < <(tail -f app.log | grep --line-buffered app)",
    "\\grep -m1 ready < <(tail -f app.log)",
    "< <(tail -f app.log) grep -m1 ready",
]

ALLOWED = [
    "command grep -m1 ready < <(timeout 600 journalctl -u app.service -f)",
    "timeout 600 grep -m1 ready <(timeout 600 journalctl -u app.service -f)",
    "timeout 600 head -n1 <(timeout 600 tail -f app.log)",
    "journalctl -u app.service -n 200 | grep -m1 ready",
    "journalctl -ufoo.service | grep -m1 ready",
    "tail -n 200 app.log | grep -m1 ready",
    "tail -f app.log | grep ready",
    "timeout 60 tail -f app.log | grep -c ready",
    "tail -f app.log | grep -m5 ready",
    "tail -f app.log | grep -e -m1",
    "tail -f app.log | head -n 20",
    "tail -f app.log; grep -m1 ready app.log",
    "tail -f app.log & grep -m1 ready app.log",
    "tail -f app.log > out.log || grep -m1 ready app.log",
    "echo 'tail -f app.log | grep -m1 ready'",
    "git commit -m 'journalctl -f | grep -m1 never ends'",
    "tail -f app.log | grep -m1 ready   # wait-loop-guard: ok",
    "timeout 600 grep -m1 ready < <(timeout 600 tail -f app.log)",
    "command grep -q ready <(timeout 600 tail -f app.log)",
    "/usr/bin/grep -m1 ready < <(timeout 600 tail -f app.log)",
    "egrep -m1 ready < <(timeout 600 tail -f app.log)",
    "head -n1 < <(timeout 600 tail -f app.log)",
    "bash -c 'grep -m1 ready < <(timeout 600 tail -f app.log)'",
    "grep ready < <(timeout 60 tail -f app.log)",
    "grep -m1 ready < <(tail -n 200 app.log)",
    "grep -m1 ready <(journalctl -u app.service -n 200)",
    "grep -m1 ready < <(tail -f app.log)   # wait-loop-guard: ok",
    "timeout 30 tail -f app.log | tee out.txt; grep -q ERROR out.txt",
    "timeout 30 tail -f app.log | cat > out.txt\nhead -n1 out.txt",
    "timeout 30 journalctl -f -u app | cat > out.txt\nif grep -q ready out.txt; then echo up; fi",
    "timeout 30 tail -f app.log | grep foo; echo done; ls | grep -q x",
]


class FollowPipedIntoFirstMatch(unittest.TestCase):
    def run_guard(self, env, command):
        rc, out, err = run_hook("wait-loop-guard.py", {"tool_name": "Bash", "tool_input": {"command": command}}, env)
        self.assertEqual(rc, 0, err)
        return out

    def test_refused_and_allowed(self):
        with temp_home() as home:
            env = env_for(home)
            for command in REFUSED:
                with self.subTest(command=command):
                    self.assertEqual(decision(self.run_guard(env, command)), "deny")
            for command in ALLOWED:
                with self.subTest(command=command):
                    self.assertEqual(decision(self.run_guard(env, command)), "allow")

    def test_the_refusal_names_the_form_that_works(self):
        with temp_home() as home:
            out = self.run_guard(env_for(home), REFUSED[0])
            json.loads(out)
            self.assertIn("timeout N grep -m1 'pat' <(timeout N", reason(out))
            self.assertNotIn("wait loop", reason(out))


if __name__ == "__main__":
    unittest.main()
