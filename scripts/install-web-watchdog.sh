#!/usr/bin/env bash
set -euo pipefail

if (( EUID != 0 )); then
  echo "Run this installer with sudo." >&2
  exit 1
fi

if (( $# > 1 )) || [[ ${1:-} != "" && ${1:-} != "--install-only" ]]; then
  echo "Usage: $0 [--install-only]" >&2
  exit 2
fi

SOURCE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if [[ ! -f /opt/ptpbox-web/agent/ptpbox_agent.py ]]; then
  echo "Install the PTPBox agent before installing the watchdog." >&2
  exit 1
fi
for directory in /opt /opt/ptpbox-web /opt/ptpbox-web/agent; do
  if [[ ! -d "$directory" || -L "$directory" ]]; then
    echo "Unexpected watchdog install directory: $directory" >&2
    exit 1
  fi
  read -r owner mode < <(stat -c '%u %a' "$directory")
  if [[ "$owner" != "0" ]] || (( (8#$mode & 8#022) != 0 )); then
    echo "Refusing to run a root service from an untrusted directory: $directory" >&2
    exit 1
  fi
done

systemd-analyze verify "$SOURCE_DIR/agent/ptpbox-web-watchdog.service" "$SOURCE_DIR/agent/ptpbox-web-watchdog.timer"
install -o root -g root -m 0644 "$SOURCE_DIR/agent/ptpbox_web_watchdog.py" /opt/ptpbox-web/agent/ptpbox_web_watchdog.py
install -o root -g root -m 0644 "$SOURCE_DIR/agent/ptpbox-web-watchdog.service" /etc/systemd/system/ptpbox-web-watchdog.service
install -o root -g root -m 0644 "$SOURCE_DIR/agent/ptpbox-web-watchdog.timer" /etc/systemd/system/ptpbox-web-watchdog.timer

if [[ ${1:-} != "--install-only" ]]; then
  systemctl daemon-reload
  systemctl enable --now ptpbox-web-watchdog.timer
fi
