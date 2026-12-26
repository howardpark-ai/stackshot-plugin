"""board-repo-guard checks every command bash would run, inside the hook's time limit.

The hook runs as the CLI runs it: the event as JSON on stdin, the answer on stdout. Nothing here runs a command of a test case: the
guard only reads it. A hook that runs into its 10 s limit lets the call through, so a command too hard to read in time is refused.
"""
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from _support import decision, env_for, make_stub_stackshot, place_stub_module, reason, run_hook, temp_home

LIMIT = 9.0                                                  # seconds; the hook is registered with a timeout of 10
WRITE = "gh issue close 5 -R acme/board"

# forms in which bash runs the command; `{}` is the command
RUN = [
    "# check\n{}", "ls  # it's\n{}", "echo a#b; {}", "# say \"hi\n{}", "ls # one\n# two\n\n{}", "bash -c '# check\n{}'",
    "eval '# check\n{}'", "cat <<EOF\nit's\nEOF\n# say \"hi\n{}", "grep a <<<x\n{}", "echo \"$#\"  # it's\n{}",
    "if true; then {}; fi", "if {}; then :; fi", "if ! {}; then :; fi", "if false; then :; else {}; fi", "{{ {}; }}", "! {}",
    "for i in 1 2; do {}; done", "for i in 1 2\ndo\n  {}\ndone", "while :; do {}; done", "until {}; do :; done", "f() {{ {}; }}; f",
    "case x in x) {} ;; esac", "( {} )", "[[ a =~ ^b ]]\n{}", "echo \"$({})\"", "echo \"`{}`\"", "x=\"it's $({})\"",
    "bash -c -x '{}'", "bash -c -- '{}'", "`:`{}", "$X {}", "cat <({})", "timeout 60 bash -c '{}'",
    "sudo -u dev bash -c '# check\n{}'", "time A=1 {}", "time {{ {}; }}", "time ! {}", "time -p {}", "time (ls; {})", "${{X:-{}}}",
]
# forms in which the same words are only text
TEXT = [
    "ls # {}", "# {}\nls", "ls # it's\n# {}\nls", "git commit -m '{}'", "git commit -m 'one\n\n# {}'", "cat <<'EOF'\n{}\nEOF",
    "echo \"never run {}\"", "if true; then echo '{}'; fi", "grep -c '{}' notes.txt  # it's\nls", "ls '{}' | head -3",
]

DOUBT = "[[ a =~ ^b ]]; "                  # the reader does not follow a regex, so what comes after it is read every way
SLOW = {
    "nested substitutions": lambda x: ": " + "$(" * 4000 + x + ")" * 4000,
    "nested quoted substitutions": lambda x: ': "$(' * 2000 + x + ')"' * 2000,
    "eval chain": lambda x: "eval " * 20000 + x,
    "eval chain with case": lambda x: "eval case x in " * 20000 + x,
    "heredocs": lambda x: "cat <<A\n$y\nA\n" * 50000 + x,
    "heredocs on one line": lambda x: "cat " + "<<A " * 20000 + "\n" + "A\n" * 20000 + x,
    "heredocs never closed": lambda x: "cat <<A; " * 20000 + x,
    "quotes": lambda x: "echo " + "'a' \"b\" " * 200000 + "\n" + x,
    "one long word": lambda x: "echo '" + "a" * 3000000 + "'\n" + x,
    "a long option": lambda x: "bash -" + "c" * 300000 + "! x\n" + x,
    "many hard words": lambda x: DOUBT + "echo " + "x " * 300000 + "\n" + x,
    "many hard commands": lambda x: DOUBT + "bash -c -x y; sudo a; ssh $h ls; git add a; gh api a -f b=c; " * 20000 + x,
    "open braces": lambda x: DOUBT + "echo '" + "${" * 300000 + "'\n" + x,
    "case words": lambda x: "echo " + "case " * 200000 + "\n" + x,
    "many directories": lambda x: "cd a; cat b; " * 50000 + x,
}
LONG = {                                   # everyday shapes near the longest command Linux takes (128 KB), naming the words
    "a heredoc": lambda x: "cat > notes.txt <<'EOF'\n" + f"a line: `{x}` isn't \"run\" (here)\n" * 2000 + "EOF\nls",
    "an unquoted heredoc": lambda x: "cat > notes.txt <<EOF\n" + f"$HOME: {x} isn't run, a line of text\n" * 2000 + "EOF\nls",
    "a quoted script": lambda x: "python3 -c '" + f"print(\"{x}\", 1 + 2, [3])\n" * 2000 + "'",
    "a list of commands": lambda x: "echo one two; ls -la three | head -5\n" * 3000 + f"echo {x}",
    "a hard line": lambda x: DOUBT + "echo one two\n" * 3000 + f"echo '{x.replace(' ', '_')}'",
}


def write_config(home):
    d = os.path.join(home, ".config", "stackshot")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "stackshot.toml"), "w", encoding="utf-8") as f:
        f.write('[github]\nsync = true\nissues_repo = "acme/board"\n')


def ask(env, command):
    """(decision, the refusal's reason, seconds) for one Bash call."""
    began = time.monotonic()
    rc, out, err = run_hook("board-repo-guard.py", {"tool_name": "Bash", "tool_input": {"command": command}}, env, timeout=60)
    took = time.monotonic() - began
    assert rc == 0, err[-2000:]
    return decision(out), reason(out), took


class ReadsEveryCommand(unittest.TestCase):
    def answers(self, env, commands):
        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(lambda c: ask(env, c)[0], commands))

    def test_a_command_bash_runs_is_refused(self):
        with temp_home() as home:
            write_config(home)
            for form, got in zip(RUN, self.answers(env_for(home), [f.format(WRITE) for f in RUN])):
                with self.subTest(form=form):
                    self.assertEqual(got, "deny")

    def test_the_same_words_as_text_pass(self):
        with temp_home() as home:
            write_config(home)
            for form, got in zip(TEXT, self.answers(env_for(home), [f.format(WRITE) for f in TEXT])):
                with self.subTest(form=form):
                    self.assertEqual(got, "allow")

    def test_a_command_too_hard_to_read_in_time_is_refused(self):
        with temp_home() as home:
            write_config(home)
            env = env_for(home)
            for kind, make in SLOW.items():
                with self.subTest(kind=kind):
                    got, _, took = ask(env, make(WRITE))
                    self.assertEqual(got, "deny")
                    self.assertLess(took, LIMIT)

    def test_a_long_everyday_command_passes(self):
        with temp_home() as home:
            write_config(home)
            env = env_for(home)
            for kind, make in LONG.items():
                with self.subTest(kind=kind):
                    self.assertEqual(ask(env, make(WRITE))[0], "allow")

    def test_a_hard_command_with_no_board_write_passes(self):
        with temp_home() as home:
            write_config(home)
            env = env_for(home)
            for kind in ("quotes", "one long word", "many hard words"):
                with self.subTest(kind=kind):
                    self.assertEqual(ask(env, SLOW[kind]("ls"))[0], "allow")

    def test_a_portal_script_not_read_in_time_is_refused_only_when_it_names_github(self):
        with temp_home() as home:
            write_config(home)
            stub = make_stub_stackshot(home)                     # its reader of portal scripts never comes back
            place_stub_module(stub, "connectors", "def load_catalog():\n    return None\n\n\n"
                              "def read_script(code, cat):\n    while True:\n        pass\n")
            env = env_for(home, STACKSHOT_DIR=stub)
            for code, want in (("await codemode.github_fork_repository({})", "deny"), ("await codemode.slack_list({})", "allow")):
                with self.subTest(code=code):
                    ev = {"tool_name": "mcp__x__portal_codemode_execute", "tool_input": {"code": code}}
                    began = time.monotonic()
                    rc, out, err = run_hook("board-repo-guard.py", ev, env, timeout=60)
                    self.assertEqual((rc, decision(out)), (0, want), err[-2000:])
                    self.assertLess(time.monotonic() - began, LIMIT)


if __name__ == "__main__":
    unittest.main()
