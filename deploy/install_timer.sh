#!/usr/bin/env bash
# Install the daily trigger on your server. Run it on your own computer, in this repository:
#
#   bash deploy/install_timer.sh             install, or install again after a change
#   bash deploy/install_timer.sh check       next run, last log lines, state of the js- timers
#   bash deploy/install_timer.sh run         start one update now
#   bash deploy/install_timer.sh uninstall   remove everything this script installed
#
# Reads TRIGGER_SSH_HOST and TRIGGER_TOKEN from .env. The token travels through the encrypted
# connection as input, never as an argument, and is stored readable by root only.
# If ssh asks whether you trust the server, compare the fingerprint with the one shown in the
# console of your cloud provider before you answer yes.
set -euo pipefail
cd "$(dirname "$0")/.."
command=${1:-install}
case "$command" in install | check | run | uninstall) ;; *) sed -n '2,14p' "$0"; exit 2 ;; esac

setting() { sed -n "s/^$1=//p" .env | tail -n 1 | sed -e 's/[[:space:]]*$//' -e "s/^['\"]//" -e "s/['\"]\$//"; }
[ -f .env ] || { echo ".env is missing in $(pwd)"; exit 1; }
host=$(setting TRIGGER_SSH_HOST)
[ -n "$host" ] || { echo "TRIGGER_SSH_HOST is empty in .env"; exit 1; }
case "$host" in -*) echo "TRIGGER_SSH_HOST must not start with -"; exit 1 ;; esac

{
  if [ "$command" = install ]; then
    token=$(setting TRIGGER_TOKEN)
    [ -n "$token" ] || { echo "TRIGGER_TOKEN is empty in .env" >&2; exit 1; }
    printf 'TME_TOKEN=%q\n' "$token"
    printf 'TME_SCRIPT=%q\n' "$(cat deploy/tme-trigger)"
  fi
  cat deploy/timer_remote.sh
} | ssh "$host" "bash -s -- $command"
