# Runs on the server, sent there by install_timer.sh; $1 is install, check, run or uninstall.
# Touches only its own files (all named tme-*) and never changes a js-* unit.
set -euo pipefail
DIR=/etc/tme-tracker UNITS=/etc/systemd/system BIN=/usr/local/bin/tme-trigger

job_timers() {  # state, last and next run of the job-search timers, wherever they are installed
  local scope units
  for scope in --system --user; do
    units=$(systemctl $scope list-units --all --plain --no-legend 'js-*.timer' 2>/dev/null | awk '{print $1}') || true
    [ -z "$units" ] || systemctl $scope show $units -p Id,ActiveState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime
  done
}

show() {
  systemctl list-timers --all 'tme-*' --no-pager
  echo "Token file: $(sudo stat -c '%A %U' $DIR/tme-token 2>/dev/null || echo missing)"
  echo "Last log lines:"
  sudo journalctl -u tme-trigger.service -n 8 --no-pager -o short-iso
}

case "$1" in
  install)
    command -v curl >/dev/null || { echo "curl is missing on the server"; exit 1; }
    systemd-analyze calendar '*-*-* 06:30:00 America/Toronto' >/dev/null
    before=$(job_timers)
    echo "== js- timers before"; echo "${before:-none found}"
    sudo install -d -m 700 $DIR
    printf '%s' "$TME_TOKEN" | sudo sh -c "umask 077; cat > $DIR/tme-token.new; mv $DIR/tme-token.new $DIR/tme-token"
    printf '%s\n' "$TME_SCRIPT" | sudo sh -c "cat > $BIN.new; chmod 755 $BIN.new; mv $BIN.new $BIN"
    sudo tee $UNITS/tme-trigger.service >/dev/null <<'UNIT'
[Unit]
Description=Start the daily update of the TME paper tracker on GitHub
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/tme-trigger
LoadCredential=token:/etc/tme-tracker/tme-token
DynamicUser=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
UNIT
    sudo tee $UNITS/tme-trigger.timer >/dev/null <<'UNIT'
[Unit]
Description=Every day at 06:30 Toronto time: update the TME paper tracker

[Timer]
OnCalendar=*-*-* 06:30:00 America/Toronto
Persistent=true
AccuracySec=1min

[Install]
WantedBy=timers.target
UNIT
    sudo systemd-analyze verify $UNITS/tme-trigger.service $UNITS/tme-trigger.timer
    sudo systemctl daemon-reload
    sudo systemctl enable --now tme-trigger.timer
    after=$(job_timers)
    echo "== js- timers after"; echo "${after:-none found}"
    if [ "$before" = "$after" ]; then echo "js- timers: unchanged"
    else echo "js- timers: DIFFERENT. This is only normal when one of them ran during the installation."; fi
    echo "== tme- timer"; show ;;
  check) show; echo "== js- timers"; job_timers ;;
  run) sudo systemctl start tme-trigger.service && show ;;
  uninstall)
    sudo systemctl disable --now tme-trigger.timer 2>/dev/null || true
    sudo rm -rf $UNITS/tme-trigger.service $UNITS/tme-trigger.timer $BIN $DIR /var/lib/systemd/timers/stamp-tme-trigger.timer
    sudo systemctl daemon-reload
    echo "removed; js- timers:"; job_timers ;;
  *) echo "unknown command: $1"; exit 2 ;;
esac
