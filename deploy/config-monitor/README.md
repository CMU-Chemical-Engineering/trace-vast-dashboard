# Config monitor (systemd)

`scripts/config-monitor.sh` watches `config.ini` and does a full `httpd` restart when it changes, which clears the mod_wsgi cache.

The unit file here is the version that runs on `trace-vast-dashboard`. Install it as root:

```bash
sudo install -m 644 deploy/config-monitor/vast-quota-config-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vast-quota-config-monitor.service
systemctl is-active vast-quota-config-monitor.service   # expect: active
```

Notes:
- `ExecStart` must point at `scripts/config-monitor.sh`. The old unit pointed at a path that didn't exist and crash-looped with status 127.
- `RestartSec=30` keeps a future failure from spinning.
- `inotifywait` (inotify-tools) must be installed.
- `vast-quota-config-reload.path` also exists on the server but is disabled. It only touches `wsgi.py`, and this monitor's full Apache restart is what runs in production. Don't enable both.

Future: TLS certificate renewal should move to the `cmu-cert` skill (certproxy ACME, certbot). The current cert is Let's Encrypt–managed under `/etc/letsencrypt/live/`.
