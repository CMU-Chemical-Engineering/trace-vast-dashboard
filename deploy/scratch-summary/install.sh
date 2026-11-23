#!/bin/bash
# Install the 12-hourly scratch age summary build on the dashboard host.
#   sudo deploy/scratch-summary/install.sh        (from /opt/vast-quota-web)
# Installs the units, creates /var/lib/vast-quota-web (SELinux httpd_sys_content_t),
# runs one build now and enables the timer. Safe to re-run.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
install -m 644 "$HERE/scratch-summary.service" "$HERE/scratch-summary.timer" /etc/systemd/system/
install -m 644 "$HERE/scratch-summary.tmpfiles" /etc/tmpfiles.d/vast-quota-web.conf
systemd-tmpfiles --create /etc/tmpfiles.d/vast-quota-web.conf
if command -v semanage >/dev/null; then
    semanage fcontext -l | grep -q '^/var/lib/vast-quota-web' \
        || semanage fcontext -a -t httpd_sys_content_t '/var/lib/vast-quota-web(/.*)?'
    restorecon -R /var/lib/vast-quota-web
fi
systemctl daemon-reload
echo "building summary now (1-3 min)..."
systemctl start scratch-summary.service
systemctl enable --now scratch-summary.timer
systemctl --no-pager status scratch-summary.service | tail -3
systemctl list-timers scratch-summary.timer --no-legend
