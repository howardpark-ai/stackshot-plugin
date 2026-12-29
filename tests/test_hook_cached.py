"""hooks.json runs post-tool-note from cached bytecode (hooks/cached.py) and build-stops, which refuses, from source. A run through
cached.py must give the output and exit code of a direct run, keep its bytecode in the user's cache folder, and still work when that
folder cannot be written."""
import json
import os
import shutil
import subprocess
import sys
import unittest

import _support as S


def commands(script):
    hooks = json.loads(S.read(os.path.join(S.HOOKS, "hooks.json")))["hooks"]
    return [h["command"] for groups in hooks.values() for g in groups for h in g["hooks"] if script in h["command"]]


def files(folder):
    return [os.path.join(d, f) for d, _, names in os.walk(folder) for f in names]


class Cached(unittest.TestCase):
    def setUp(self):
        cm = S.temp_home()
        self.home = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.root = os.path.join(self.home, "plugin")
        shutil.copytree(S.HOOKS, os.path.join(self.root, "hooks"), ignore=shutil.ignore_patterns("__pycache__"))
        self.env = {"HOME": self.home, "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                    "CLAUDE_PLUGIN_ROOT": self.root}

    def run_note(self, **kw):
        [command] = [c for c in commands("post-tool-note.py") if c.startswith("python3")]   # the mcp handler: no shell test before it
        return subprocess.run(["sh", "-c", command],
                              input=b"{}", capture_output=True, env=dict(self.env, **kw.pop("env", {})), timeout=30, **kw)

    def pycs(self, folder, name="post-tool-note."):
        return [f for f in files(folder) if os.path.basename(f).startswith(name) and f.endswith(".pyc")]

    def test_a_note_hook_is_cached_and_a_refusing_hook_never_is(self):
        found = commands("post-tool-note.py")
        self.assertTrue(found)
        for command in found:
            self.assertIn("/hooks/cached.py", command)
        found = commands("build-stops.py")
        self.assertTrue(found)
        for command in found:
            self.assertTrue(command.endswith('python3 "${CLAUDE_PLUGIN_ROOT}/hooks/build-stops.py"'), command)
            self.assertNotIn("cached.py", command)

    def test_bytecode_goes_to_the_cache_folder_and_is_reused(self):
        for extra, cache in (({}, os.path.join(self.home, ".cache")),
                             ({"XDG_CACHE_HOME": os.path.join(self.home, "xdg")}, os.path.join(self.home, "xdg"))):
            for _ in range(2):
                p = self.run_note(env=extra)
                self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(len(self.pycs(os.path.join(cache, "stackshot-plugin", "pycache"))), 1, cache)
        self.assertEqual(self.pycs(self.root), [])

    def test_a_relative_cache_folder_is_ignored(self):
        cwd = os.path.join(self.home, "work")
        os.makedirs(cwd)
        p = self.run_note(env={"XDG_CACHE_HOME": "cache"}, cwd=cwd)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(files(cwd), [])
        self.assertEqual(len(self.pycs(os.path.join(self.home, ".cache"))), 1)

    def test_an_unreadable_cache_file_does_not_stop_the_script(self):
        first = self.run_note()
        [made] = self.pycs(os.path.join(self.home, ".cache"))
        with open(made, "rb") as f:
            head = f.read(16)
        with open(made, "wb") as f:
            f.write(head + b"damaged")
        again = self.run_note()
        self.assertEqual((again.returncode, again.stdout, again.stderr), (first.returncode, first.stdout, first.stderr))

    def test_only_the_script_is_redirected(self):
        script = os.path.join(self.home, "imports.py")
        with open(script, "w") as f:
            f.write("import sys\nprint(sys.pycache_prefix)\n")
        p = subprocess.run([sys.executable, os.path.join(self.root, "hooks", "cached.py"), script], capture_output=True, env=self.env,
                           timeout=30)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, b"None"), p.stderr)

    def test_an_unwritable_cache_folder_changes_nothing(self):
        blocker = os.path.join(self.home, "file")
        with open(blocker, "w") as f:
            f.write("")
        p = self.run_note(env={"XDG_CACHE_HOME": blocker})
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_the_front_agent_refusal_is_the_same_through_the_command(self):
        repo = S.make_git_stub(os.path.join(self.home, "work", "widgets"), "https://example.com/acme/widgets.git")
        roles = os.path.join(self.home, "roles.json")
        with open(roles, "w", encoding="utf-8") as f:
            json.dump({"sessions": {"acme-main": {"role": "front", "project": "prj_testproj"}}}, f)
        cfg = {"projects": {"prj_testproj": {"short": "widgets", "builder": "acme-builder", "release": "ship.sh",
                                             "repos": ["acme/widgets"]}}}
        env = S.env_for(self.home, CLAUDE_PLUGIN_ROOT=self.root, BUILD_STOPS_ROLES=roles, BUILD_STOPS_NAME="acme-main",
                        STACKSHOT_PLUGIN_BUILD_STOPS=json.dumps(cfg))
        del env["PYTHONDONTWRITEBYTECODE"]
        event = json.dumps({"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Edit", "cwd": self.home,
                            "tool_input": {"file_path": os.path.join(repo, "a.py")}}).encode()
        command = commands("build-stops.py")[0]
        for _ in range(2):
            p = subprocess.run(["sh", "-c", command], input=event, capture_output=True, env=env, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(S.decision(p.stdout.decode()), "deny")

    def test_the_exit_code_arguments_and_names_are_those_of_a_direct_run(self):
        script = os.path.join(self.home, "probe-hook.py")
        with open(script, "w") as f:
            f.write("import sys\nprint(__name__, __file__, sys.argv, sys.path[0], sys.stdin.read())\nsys.exit(2)\n")
        launcher = [sys.executable, os.path.join(self.root, "hooks", "cached.py")]
        direct = subprocess.run([sys.executable, script, "a"], input=b"in", capture_output=True, env=self.env, timeout=30)
        for _ in range(2):
            p = subprocess.run(launcher + [script, "a"], input=b"in", capture_output=True, env=self.env, timeout=30)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (2, direct.stdout, b""))


if __name__ == "__main__":
    unittest.main()
