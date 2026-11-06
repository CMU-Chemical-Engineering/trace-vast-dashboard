#!/bin/bash
# Install or upgrade scratch-purge on this host. Run from the unpacked package:
#   sudo ./install.sh            install/upgrade, run checks, leave the timer as it is
#   sudo ./install.sh --enable   ... and enable the daily 02:00 timer
#   sudo ./install.sh --no-check skip the live Catalog dry run at the end
#
# Safe to re-run: existing /etc/scratch-purge/scratch-purge.ini, env and
# /var/lib/scratch-purge (state, deletion log, reports) are never overwritten.
set -euo pipefail

ENABLE=0 CHECK=1
for a in "$@"; do
    case "$a" in
        --enable)   ENABLE=1 ;;
        --no-check) CHECK=0 ;;
        -h|--help)  sed -n '2,9p' "$0"; exit 0 ;;
        *) echo "unknown option: $a" >&2; exit 2 ;;
    esac
done

HERE=$(cd "$(dirname "$0")" && pwd)
APP=/opt/scratch-purge ETC=/etc/scratch-purge VAR=/var/lib/scratch-purge UNITS=/etc/systemd/system
export PYTHONDONTWRITEBYTECODE=1
ok()   { echo "  ok    $*"; }
warn() { echo "  WARN  $*"; }
die()  { echo "  FAIL  $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root (sudo $0)"
echo "scratch-purge $(cat "$HERE/VERSION" 2>/dev/null || echo dev) -> $(hostname)"

echo "== prerequisites"
# First Python >= 3.9 found (RHEL 8's default python3 is 3.6); PYTHON=/path overrides.
PY=${PYTHON:-}
if [ -z "$PY" ]; then
    for c in /usr/bin/python3 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11 \
             /usr/bin/python3.10 /usr/bin/python3.9; do
        [ -x "$c" ] && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null && { PY=$c; break; }
    done
fi
[ -n "$PY" ] && [ -x "$PY" ] || die "need Python >= 3.9 (e.g. dnf install python3.11), or set PYTHON=/path"
$PY -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "$PY is $($PY -V 2>&1); need >= 3.9"
ok "$PY ($($PY -V 2>&1))"
$PY -c 'from zoneinfo import ZoneInfo; ZoneInfo("America/New_York")' 2>/dev/null \
    || die "no timezone data for zoneinfo (dnf install tzdata)"
ok "zoneinfo / tzdata"
command -v systemctl >/dev/null || die "systemd required"

echo "== unit tests"
$PY -m unittest discover -s "$HERE/tests" 2>&1 | tail -1 | grep -q '^OK' \
    || { $PY -m unittest discover -s "$HERE/tests" -v; die "unit tests failed"; }
ok "$($PY -m unittest discover -s "$HERE/tests" 2>&1 | grep '^Ran')"

echo "== files"
install -d -m 755 "$APP"
install -m 755 "$HERE/scratch_purge.py" "$APP/scratch_purge.py"
install -m 644 "$HERE/VERSION" "$APP/VERSION" 2>/dev/null || true
ok "$APP/scratch_purge.py"

install -d -m 750 "$ETC" "$VAR"
if [ -e "$ETC/scratch-purge.ini" ]; then
    if ! cmp -s "$HERE/scratch-purge.ini.example" "$ETC/scratch-purge.ini"; then
        install -m 640 "$HERE/scratch-purge.ini.example" "$ETC/scratch-purge.ini.example"
    fi
    ok "$ETC/scratch-purge.ini kept (new template: $ETC/scratch-purge.ini.example)"
else
    install -m 640 "$HERE/scratch-purge.ini.example" "$ETC/scratch-purge.ini"
    warn "$ETC/scratch-purge.ini created from template - edit catalog_root/local_root before enabling"
fi

if [ ! -e "$ETC/env" ]; then
    install -m 600 /dev/null "$ETC/env"
    if [ -t 0 ]; then
        read -rsp "  VMS password for the [catalog] vms_user (blank = set later): " P; echo
        [ -n "$P" ] && printf 'TRACE_API_PASSWORD=%s\n' "$P" > "$ETC/env"
        unset P
    fi
fi
chmod 600 "$ETC/env"; chown root:root "$ETC/env"
if grep -q '^TRACE_API_PASSWORD=.' "$ETC/env"; then ok "$ETC/env (600) has TRACE_API_PASSWORD"
else warn "$ETC/env has no TRACE_API_PASSWORD - add it before running"; fi

install -m 644 "$HERE/scratch-purge.timer" "$UNITS/"
sed "s|^ExecStart=/usr/bin/python3 |ExecStart=$PY |" "$HERE/scratch-purge.service" > "$UNITS/scratch-purge.service"
chmod 644 "$UNITS/scratch-purge.service"
grep -q "^ExecStart=$PY " "$UNITS/scratch-purge.service" || die "could not set ExecStart to $PY"
systemctl daemon-reload
ok "systemd units installed"

ini() { $PY - "$ETC/scratch-purge.ini" "$1" "$2" <<'EOF'
import configparser, sys
c = configparser.ConfigParser(); c.read(sys.argv[1]); print(c.get(sys.argv[2], sys.argv[3], fallback=''))
EOF
}
LOCAL_ROOT=$(ini purge local_root)
if [ -d "$LOCAL_ROOT" ]; then ok "local_root $LOCAL_ROOT is mounted ($(stat -f -c %T "$LOCAL_ROOT"))"
else warn "local_root $LOCAL_ROOT does not exist on this host"; fi

if [ "$CHECK" = 1 ] && grep -q '^TRACE_API_PASSWORD=.' "$ETC/env"; then
    echo "== live check (dry run, no email, nothing deleted)"
    if ( set -a; . "$ETC/env"; set +a
         timeout 1800 $PY "$APP/scratch_purge.py" --config "$ETC/scratch-purge.ini" \
             --dry-run --no-email --report-out "$VAR/install-check.txt" ) >"$VAR/install-check.log" 2>&1; then
        grep -E 'Catalog returned|today=' "$VAR/install-check.log" | sed -E 's/^[0-9-]+ [0-9:,]+ INFO /  ok    /'
        ok "report: $VAR/install-check.txt"
    else
        tail -5 "$VAR/install-check.log" | sed 's/^/        /'
        die "live check failed (full log: $VAR/install-check.log)"
    fi
fi

echo "== timer"
if [ "$ENABLE" = 1 ]; then
    systemctl enable --now scratch-purge.timer
    ok "enabled: $(systemctl list-timers scratch-purge.timer --no-legend | awk '{print $1, $2, $3}') next"
else
    ok "timer is $(systemctl is-enabled scratch-purge.timer 2>/dev/null || true); enable with: systemctl enable --now scratch-purge.timer"
fi
grep -qiE '^\s*delete\s*=\s*true' "$ETC/scratch-purge.ini" \
    && warn "delete = true: the timer WILL delete files" \
    || ok "delete = false (report only)"
