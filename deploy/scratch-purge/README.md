# scratch-purge

Deletes files in scratch more than 29 days after creation (VAST Catalog
`creation_time`). Each run writes a report: what was deleted today, what was
skipped, and what the next run will delete. Runs daily at 02:00 from a systemd
timer, with a 03:00 fallback for the spring-forward DST day, when systemd skips
02:00. The second run of a day does nothing.

## Deploy on a new host

```bash
# on a checkout of this repo
deploy/scratch-purge/build.sh                 # -> dist/scratch-purge-<version>.tar.gz
scp dist/scratch-purge-*.tar.gz HOST:/tmp/

# on HOST
tar xzf /tmp/scratch-purge-*.tar.gz -C /tmp && cd /tmp/scratch-purge-*/
sudo ./install.sh                     # prompts for the VMS password on first install
sudo vi /etc/scratch-purge/scratch-purge.ini  # catalog_root, local_root, proxy, delete
sudo ./install.sh                     # re-run: live dry-run check against the Catalog
sudo ./install.sh --enable            # turn on the 02:00 timer
```

What `install.sh` does:
1. Checks python3 ≥ 3.9, tzdata and urllib3.
2. Runs the unit tests.
3. Installs `/opt/scratch-purge` and the systemd units.
4. Creates `/etc/scratch-purge/env` (mode 600) holding the password.
5. Runs a dry run against the live Catalog: no deletes, no email.

Re-running it upgrades the program and never touches an existing config, env
file or state. `sudo ./uninstall.sh` removes the program and units; add `--purge`
to also remove config and state.

Start with `delete = false` (report only) and read a few reports in
`/var/lib/scratch-purge/reports/` before you set it to true. Production
`/trace/scratch` has about 850k files (9.8 TB) already past 29 days, so the
first real run is a big one. `max_delete_per_run` is a safety cap: a run that
finds more eligible files than the cap deletes nothing.

## Host requirements

- `catalog_root` NFS-mounted at `local_root`, with root able to delete files
  there (no root squash)
- HTTPS to VMS (`vms_address`, by hostname: the TLS cert is verified),
  directly or via `proxy`. proxy.cmu.edu allows only listed source IPs, so ask
  networking to add the new host.
- Email (`[report] email = true`): smtp.andrew.cmu.edu needs a login
  (`smtp_user` plus `SMTP_PASSWORD` in the env file). With `email = false`,
  reports are only written to disk.

## Files

- `/etc/scratch-purge/scratch-purge.ini`: config
- `/etc/scratch-purge/env`: `TRACE_API_PASSWORD=...` (and `SMTP_PASSWORD`), mode 600
- `/var/lib/scratch-purge/deleted.tsv`: every deletion (time, owner, size, created, path)
- `/var/lib/scratch-purge/reports/report_YYYY-MM-DD.txt`: the report from each daily run
- `/var/lib/scratch-purge/state.json`: date of the last completed run
- `journalctl -u scratch-purge`: run logs

## Testing

```bash
python3 -m unittest discover -s tests -v   # in the package dir
scratch_purge.py --now 2026-12-31T02:00 --dry-run --no-email --report-out /tmp/r.txt
scratch_purge.py --force ...                   # run again even if today's run happened
scratch_purge.py --dump-catalog rows.json      # on a host with VMS access
scratch_purge.py --catalog-file rows.json ...  # on the NFS client
```
