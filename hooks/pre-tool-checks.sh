#!/bin/sh
# The one PreToolUse entry: pre-tool-checks.py runs the checks of the call from one Python start.
# A hook that dies lets its call through, so a pre-tool-checks.py that does not end with its own status (64 done, 65 blocked) is
# not trusted: each check then runs on its own, as it did before there was a bundle.
d=${0%/*}
p=$(cat; echo .)
p=${p%.}
printf %s "$p" | python3 "$d/pre-tool-checks.py"
code=$?
case $code in
    64) exit 0 ;;
    65) exit 2 ;;
esac
echo "stackshot-plugin: pre-tool-checks.py ended with $code; running each check on its own" >&2
# One after another: a refusal is passed on at once; else the first thing any of them said.
said= status=0
for check in build-stops.py board-repo-guard.py gbrain-redirect-guard.py subagent-model-gate.py wait-loop-guard.py \
    recurring-job-note.py handoff-item-note.py front-watch-gate.py; do
    out=$(printf %s "$p" | python3 "$d/$check")
    case $? in
        0) ;;
        2) status=2; continue ;;
        *) continue ;;
    esac
    case $out in
        *'"permissionDecision": "deny"'*) printf '%s\n' "$out"; exit 0 ;;
    esac
    [ -n "$said" ] || said=$out
done
[ -z "$said" ] || printf '%s\n' "$said"
exit $status
