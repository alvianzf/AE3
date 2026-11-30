#!/usr/bin/env bash
# Reusable remote-script runner for the production VPS, replacing the
# scp-then-one-shot-sshpass-command-then-rm pattern this session kept
# hand-typing (password included, in full, in every single command).
#
# Found live, 2026-11-30: a long-running script (the library re-ingest)
# launched via a plain foreground `ssh "... python script.py"` gets
# killed the moment the local Bash tool's command times out and moves
# it to "background" — the remote process survives, but its stdout,
# which was only ever streaming back over that one SSH channel, is
# gone for good. This wrapper runs the remote script under `nohup ...
# &`, writing to a log file ON THE REMOTE SIDE from the start, so it
# survives the SSH session ending and can be polled with a plain `cat`/
# `tail` at any point, independent of whatever local tool invoked it.
#
# Credentials come from the gitignored `vps` file (SSH: user@host /
# Password: ...) at the repo root — never hardcoded here.
#
# Usage:
#   scripts/vps_run.sh start <local_script.py> [args...]   # launch, print log path
#   scripts/vps_run.sh tail  <basename>                     # last 50 lines of its log
#   scripts/vps_run.sh status <basename>                    # is it still running?
#   scripts/vps_run.sh stop  <basename>                     # kill it
#
# <basename> is the script's filename without its directory, e.g.
# "reingest_library.py" — that's also the name its remote /tmp/ log and
# pid files are based on.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
VPS_FILE="vps"
[ -f "$VPS_FILE" ] || { echo "No $VPS_FILE file found — expected 'SSH: user@host' / 'Password: ...'." >&2; exit 1; }

HOST=$(grep '^SSH:' "$VPS_FILE" | sed 's/^SSH: *//')
PASS=$(grep '^Password:' "$VPS_FILE" | sed 's/^Password: *//')
RUN_AS='sudo -u clinic bash -c'
REMOTE_PY='env PYTHONPATH=/opt/clinic /opt/clinic/.venv/bin/python'

cmd="${1:-}"
case "$cmd" in
  start)
    local_script="${2:?usage: $0 start <local_script.py> [args...]}"
    shift 2
    base=$(basename "$local_script")
    log="/tmp/${base}.log"
    pidfile="/tmp/${base}.pid"
    sshpass -p "$PASS" scp -o StrictHostKeyChecking=no "$local_script" "$HOST:/tmp/$base"
    # Quoting note: "$@" (the script's own args) is appended outside the
    # single-quoted remote command, so each arg still goes through this
    # local shell's normal word-splitting — fine for the plain flags
    # this script's callers pass (--limit 5, --min-grade 1), not meant
    # for arguments containing spaces or shell metacharacters.
    sshpass -p "$PASS" ssh -o StrictHostKeyChecking=no "$HOST" \
      "$RUN_AS 'cd /opt/clinic && nohup $REMOTE_PY /tmp/$base $* > $log 2>&1 < /dev/null & echo \$! > $pidfile; disown'"
    echo "started — log: $log   pid file: $pidfile"
    echo "check with: $0 tail $base   /   $0 status $base"
    ;;
  tail)
    base="${2:?usage: $0 tail <basename>}"
    sshpass -p "$PASS" ssh -o StrictHostKeyChecking=no "$HOST" "tail -n 50 /tmp/${base}.log 2>&1"
    ;;
  status)
    # Found live, 2026-11-30: the pidfile written by `start` is unreliable
    # — `$!` captured through the sudo/bash-c/nohup/env layering can name
    # an intermediate shell that's already idle, not the actual worker
    # (observed directly: the pidfile's pid sat at 0% CPU while its own
    # child, a different pid, was the one actually burning CPU). `pgrep
    # -f` against the script's own /tmp path finds the real worker
    # directly, sidestepping the whole layering problem.
    base="${2:?usage: $0 status <basename>}"
    # Anchored to the start of the reconstructed command line: the real
    # worker's own argv[0] is the python interpreter path itself, while
    # the sudo/bash-c wrapper's argv[0] is "bash" — even though the
    # wrapper's single quoted-script argument contains this same path
    # as a substring too, so an unanchored match picks up both.
    sshpass -p "$PASS" ssh -o StrictHostKeyChecking=no "$HOST" \
      "pid=\$(pgrep -f \"^/opt/clinic/.venv/bin/python /tmp/${base}\" || true); if [ -n \"\$pid\" ]; then echo \"running (pid \$pid)\"; ps -o etime=,%cpu= -p \$pid; else echo \"not running\"; fi"
    ;;
  stop)
    base="${2:?usage: $0 stop <basename>}"
    sshpass -p "$PASS" ssh -o StrictHostKeyChecking=no "$HOST" \
      "pkill -9 -f \"^/opt/clinic/.venv/bin/python /tmp/${base}\" 2>/dev/null; echo stopped"
    ;;
  *)
    echo "Usage: $0 {start|tail|status|stop} ..." >&2
    exit 1
    ;;
esac
