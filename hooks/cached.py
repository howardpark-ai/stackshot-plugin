"""Run a hook script from cached bytecode: `python3 cached.py <script.py> [args]`.

`python3 script.py` compiles the script on every run. Here its bytecode is kept in the user's cache folder, not in the plugin's, and
read back while the script is unchanged. Only the script itself is redirected there: every import uses its usual cache. When the
folder cannot be written or a cached file is damaged, the script is compiled from source. __name__, __file__, sys.argv, stdin and the exit code are
those of a direct run."""
import os
import sys
from importlib.machinery import SourceFileLoader

script = sys.argv.pop(1)
sys.argv[0] = script
sys.path[0] = os.path.dirname(script)
usual = sys.pycache_prefix
sys.pycache_prefix = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "stackshot-plugin", "pycache")
try:
    code = SourceFileLoader("__main__", script).get_code("__main__")
except Exception:   # a damaged cache file: the hook must still run
    with open(script, "rb") as f:
        code = compile(f.read(), script, "exec")
sys.pycache_prefix = usual
main = type(sys)("__main__")
main.__file__ = script
sys.modules["__main__"] = main
exec(code, main.__dict__)
