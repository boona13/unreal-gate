#!/bin/sh
# enter.sh <kind> <label> <key> <session>
# The hook puts this in front of a command that starts Unreal, as a line of its own. It waits for a place in the queue.
# The place is given back by itself when the command and its Unreal have ended.
# If there is no place to be had, it stops the shell that called it, so nothing after this line runs.
unset DEVELOPER_DIR
/usr/bin/python3 -I "$(dirname "$0")/gate.py" acquire "$PPID" "$@"
case $? in
  0) ;;
  75 | 130 | 137 | 143) kill -TERM "$PPID"; sleep 1; exit 75 ;;
  *) echo "Unreal gate: the gate itself failed, so this run was NOT checked. Look at memory and disk yourself, and tell the user." >&2 ;;
esac
exit 0
