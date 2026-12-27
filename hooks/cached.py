"""Run a note hook from cached bytecode: `python3 cached.py <script.py> [args]`. Never for a hook that can refuse.

`python3 script.py` compiles the script on every run. Here its bytecode is kept in the user's cache folder, not in the plugin's, and
read back while the script is unchanged, so what runs is whatever that file holds: a changed or planted one is run as it is. Only
the script itself is redirected there: every import uses its usual cache. A relative XDG_CACHE_HOME is ignored. When no cached code
can be written or loaded, the script is compiled from source; damage that still loads is not detected. __name__, __file__,
sys.argv, stdin and the exit code are those of a direct run."""
import os
import sys
from importlib.machinery import SourceFileLoader

script = sys.argv.pop(1)
sys.argv[0] = script
sys.path[0] = os.path.dirname(script)
cache = os.environ.get("XDG_CACHE_HOME", "")
if not os.path.isabs(cache):
    cache = os.path.join(os.path.expanduser("~"), ".cache")
code = None
if os.path.isabs(cache):
    usual = sys.pycache_prefix
    sys.pycache_prefix = os.path.join(cache, "stackshot-plugin", "pycache")
    try:
        code = SourceFileLoader("__main__", script).get_code("__main__")
    except Exception:   # an unreadable cache file
        pass
    sys.pycache_prefix = usual
if code is None:
    with open(script, "rb") as f:
        code = compile(f.read(), script, "exec")
main = type(sys)("__main__")
main.__file__ = script
sys.modules["__main__"] = main
exec(code, main.__dict__)
