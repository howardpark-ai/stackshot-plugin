"""build-stops at SessionStart: a subagent's compaction gets nothing, the front agent's own compaction still gets its line.

The hook runs as the CLI runs it (hook JSON on stdin), with the settings, roles file and state under a temp home that is removed
after, pass or fail."""
import json
import os
import unittest

import _support as S

SID = "11111111-2222-3333-4444-555555555555"
PANE = "acme-front"
PROJECT = "prj_testproj"


class BuildStopsSessionStart(unittest.TestCase):
    def start(self, **extra):
        with S.temp_home() as home:
            roles = os.path.join(home, "roles.json")
            with open(roles, "w", encoding="utf-8") as f:
                json.dump({"sessions": {PANE: {"role": "front", "project": PROJECT}}}, f)
            env = S.env_for(home, BUILD_STOPS_NAME=PANE, BUILD_STOPS_ROLES=roles, STACKSHOT_DIR=S.make_stub_stackshot(home),
                            STACKSHOT_PLUGIN_BUILD_STOPS=json.dumps({"projects": {PROJECT: {"short": "Acme", "builder": "acme-build"}}}))
            rc, out, err = S.run_hook("build-stops.py", {"hook_event_name": "SessionStart", "source": "compact", "session_id": SID, **extra}, env)
            self.assertEqual(rc, 0, err)
            return out

    def test_own_compaction_gets_the_line(self):
        self.assertIn("front agent of Acme", S.context(self.start()))

    def test_subagent_compaction_is_silent(self):
        self.assertEqual(self.start(agent_id="a1"), "")


if __name__ == "__main__":
    unittest.main()
