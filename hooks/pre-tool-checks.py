"""The PreToolUse checks, run from one Python start: pre-tool-checks.sh is the one entry hooks.json registers.

Each check is its own script, unchanged, run as __main__. A call with one check runs it in this interpreter. A call with several
runs each in a fork of it, so one check's crash, hang, exit, output and module state stay away from the others, each under its own
time limit; where there is no fork (Windows), each is its own process.

Which checks a call is for is CHECKS: the tool and, for some, a test of the raw payload that the check would answer "nothing" to
anyway. A test that is in doubt runs the check.

Answers: when one check alone says something, its output is passed on byte for byte. Of several, any refusal wins and the reasons
and the added context are joined. A check that blocks by exit status 2 blocks here too, with its stderr.

Exit status: 64 done, 65 done and blocked (the shell turns it into 2). Anything else, 0 included, means this file did not do its
work, and the shell then runs each check on its own."""
import io
import json
import os
import re
import signal
import sys
import time

HOOKS = os.path.dirname(os.path.abspath(__file__))
DONE, BLOCKED = 64, 65
NOT_STARTED = 70          # a fork that could not reach its script's code
LARGE = 32768
SIGNALS = tuple(getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, n))


def holds(*words):
    """True for a payload that holds one of `words`, is large, or holds a unicode escape (a word could be spelled with it)."""
    return lambda p: len(p) > LARGE or "\\u" in p or any(w in p for w in words)


def names_a_repo(p):
    low = p.lower()
    return holds("gh", "codemode")(p) or 'owner"' in low or 'repo"' in low


def has_roles(p):
    home = os.environ.get("HOME")
    return not home or os.path.isfile(os.environ.get("BUILD_STOPS_ROLES") or home + "/.local/state/stackshot/roles.json")


# (script, pattern of the tool name, payload test or None, seconds). The order is the order joined answers are in. hooks.json gives
# the entry more seconds than the longest of these.
CHECKS = (
    ("build-stops.py", "Edit|Write|MultiEdit|NotebookEdit|Bash", has_roles, 60),
    ("board-repo-guard.py", "Bash|mcp__.*", names_a_repo, 60),
    ("gbrain-redirect-guard.py", "mcp__.*", None, 60),
    ("subagent-model-gate.py", "Agent|Task", None, 60),
    ("wait-loop-guard.py", "Bash", holds("pgrep", "pkill", "pidof", "while", "until", "journalctl", "tail"), 60),
    ("recurring-job-note.py", "CronCreate|Skill|Bash|Write|Edit|MultiEdit", None, 10),
    ("handoff-item-note.py", "SendMessage|mcp__.*", None, 10),
    ("front-watch-gate.py", "ScheduleWakeup|CronCreate|Monitor|Bash",
     holds("gh", "run_in_background", "ScheduleWakeup", "CronCreate", "Monitor"), 60),
)


def wanted(payload):
    """The checks this call is for. An input that cannot be read goes to all of them."""
    try:
        tool = str(json.loads(payload).get("tool_name") or "")
    except (ValueError, AttributeError):
        return list(CHECKS)
    return [c for c in CHECKS if re.fullmatch(c[1], tool) and (c[2] is None or c[2](payload))]


def as_main(name):
    """Runs the script as `python3 script` would, on the current sys.stdin, stdout and stderr -> its exit status."""
    script = os.path.join(HOOKS, name)
    with open(script, "rb") as f:
        code = compile(f.read(), script, "exec")
    module = type(sys)("__main__")
    module.__file__ = script
    sys.modules["__main__"] = module
    sys.argv = [script]
    try:
        exec(code, module.__dict__)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 0 if e.code is None else 1
    except BaseException:
        import traceback
        traceback.print_exc()
        return 1
    return 0


def alone(name, payload):
    """One check, in this interpreter -> (status, stdout, stderr); its stderr has gone out already."""
    usual = sys.stdin, sys.stdout, sys.modules["__main__"]
    out = io.StringIO()
    sys.stdin, sys.stdout = io.TextIOWrapper(io.BytesIO(payload), encoding=sys.stdin.encoding), out
    try:
        status = as_main(name)
    finally:
        sys.stdin, sys.stdout, sys.modules["__main__"] = usual
    return status, out.getvalue(), ""


def child(name, fds):
    """In a fork: runs the script, then leaves this process; never returns."""
    status = NOT_STARTED
    try:
        os.setpgid(0, 0)
        signal.set_wakeup_fd(-1)
        for sig in SIGNALS + (signal.SIGCHLD,):
            signal.signal(sig, signal.default_int_handler if sig == signal.SIGINT else signal.SIG_DFL)
        for target, f in enumerate(fds):
            os.dup2(f.fileno(), target)
        sys.stdin = sys.__stdin__ = open(0, "r", closefd=False)
        sys.stdout = sys.__stdout__ = open(1, "w", closefd=False)
        sys.stderr = sys.__stderr__ = open(2, "w", errors="backslashreplace", closefd=False)
        status = as_main(name)
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(status & 0xFF)


def scratch(data=b""):
    """An unnamed file holding `data`, read from its start."""
    if hasattr(os, "memfd_create"):
        f = os.fdopen(os.memfd_create("check"), "w+b")
    else:
        import tempfile
        f = tempfile.TemporaryFile()
    f.write(data)
    f.seek(0)
    return f


def said(f):
    f.seek(0)
    return f.read().decode("utf-8", "replace")


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


def together(checks, payload):
    """Several checks at once -> [(status, stdout, stderr) or None for one that did not end in time], in the order of `checks`."""
    results, running, procs = [None] * len(checks), {}, {}    # running: pid -> (index, deadline, fds)
    forks = hasattr(os, "fork")
    if forks:
        import select

        def stop(signum, _frame):
            for pid in running:
                kill_group(pid)
            os._exit(128 + signum)

        for sig in SIGNALS:
            signal.signal(sig, stop)
        wake, woke = os.pipe()                                  # a child's end wakes the select below
        os.set_blocking(wake, False)
        os.set_blocking(woke, False)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        signal.set_wakeup_fd(woke)
    start = time.monotonic()
    for i, (name, _, _, seconds) in enumerate(checks):
        fds = (scratch(payload), scratch(), scratch())
        pid = None
        if forks:
            try:
                pid = os.fork()
            except OSError:
                pass                                            # no fork for it: a process of its own instead
        if pid == 0:
            child(name, fds)
        if pid:
            try:
                os.setpgid(pid, pid)
            except OSError:
                pass                                            # the child did it first and has gone
            running[pid] = (i, start + seconds, fds)
        else:
            import subprocess
            proc = subprocess.Popen([sys.executable, os.path.join(HOOKS, name)], stdin=fds[0], stdout=fds[1], stderr=fds[2])
            procs[i] = (proc, start + seconds, fds)
    while running:
        for pid, (i, deadline, fds) in list(running.items()):
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                results[i] = (os.waitstatus_to_exitcode(status), said(fds[1]), said(fds[2]))
            elif time.monotonic() >= deadline:
                kill_group(pid)
                os.waitpid(pid, 0)
            else:
                continue
            del running[pid]
        if running:
            left = min(v[1] for v in running.values()) - time.monotonic()
            if select.select([wake], [], [], max(0, left))[0]:
                os.read(wake, 512)
    for i, (proc, deadline, fds) in procs.items():
        try:
            status = proc.wait(max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            continue
        results[i] = (status, said(fds[1]), said(fds[2]))
    return results


def merge(texts):
    """The stdout of the checks that ended with status 0, in CHECKS order -> the one stdout that says all of it."""
    texts = [t for t in texts if t.strip()]
    if len(texts) < 2:
        return texts[0] if texts else ""
    answers = []
    for text in texts:
        try:
            inner = json.loads(text)["hookSpecificOutput"]
            inner.get
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        answers.append(inner)
    out = {"hookEventName": "PreToolUse"}
    reasons = [i.get("permissionDecisionReason") or "" for i in answers if i.get("permissionDecision") == "deny"]
    if reasons:
        out["permissionDecision"] = "deny"
        out["permissionDecisionReason"] = "\n\n".join(r for r in reasons if r)
    context = [i["additionalContext"] for i in answers if i.get("additionalContext")]
    if context:
        out["additionalContext"] = "\n\n".join(context)
    return json.dumps({"hookSpecificOutput": out})


def main():
    payload = sys.stdin.buffer.read()
    checks = wanted(payload.decode("utf-8", "replace"))
    if len(checks) == 1:
        results = [alone(checks[0][0], payload)]
    else:
        results = together(checks, payload) if checks else []
    ended = [r for r in results if r is not None]
    if any(r[0] == NOT_STARTED for r in ended):
        return 1
    sys.stderr.write("".join(r[2] for r in ended))
    text = merge([r[1] for r in ended if r[0] == 0])
    if any(r[0] == 2 for r in ended):
        sys.stderr.write(text)    # stdout is not read with status 2, so what the other checks said goes with the block's words
        return BLOCKED
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    return DONE


if __name__ == "__main__":
    sys.exit(main())
