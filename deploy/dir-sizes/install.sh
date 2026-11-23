#!/bin/bash
# Install the 6-hourly per-directory size build (VAST Catalog) on the dashboard host.
#   sudo deploy/dir-sizes/install.sh        (from /opt/vast-quota-web)
# Writes /var/lib/vast-quota-web/dir_sizes.json for "Usage by Directory" on quota pages.
# Starts one build now (about 10 minutes, in the background) and enables the timer. Safe to re-run.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
install -m 644 "$HERE/dir-sizes.service" "$HERE/dir-sizes.timer" /etc/systemd/system/
install -d -o apache -g apache -m 750 /var/lib/vast-quota-web
command -v restorecon >/dev/null && restorecon -R /var/lib/vast-quota-web
systemctl daemon-reload
systemctl start --no-block dir-sizes.service
systemctl enable --now dir-sizes.timer
echo "first build started; follow it with: journalctl -fu dir-sizes.service"
systemctl list-timers dir-sizes.timer --no-legend
