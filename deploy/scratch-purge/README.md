# scratch-purge

Deletes files in scratch more than 30 days after creation (VAST Catalog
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
1. Finds a Python ≥ 3.9 (standard library only, nothing to pip install) and
   checks tzdata. Override with `sudo PYTHON=/usr/bin/python3.11 ./install.sh`.
2. Runs the unit tests.
3. Installs `/opt/scratch-purge` and the systemd units.
4. Creates `/etc/scratch-purge/env` (mode 600) holding the password.
5. Runs a dry run against the live Catalog: no deletes, no email.

Re-running it upgrades the program and never touches an existing config, env
file or state. `sudo ./uninstall.sh` removes the program and units; add `--purge`
to also remove config and state.

Start with `delete = false` (report only) and read a few reports in
`/var/lib/scratch-purge/reports/` before you set it to true. Production
`/trace/scratch` had about 4.3M files (17 TB) past 29 days on 2026-11-23, so
the first real run is a big one. `max_delete_per_run` is a safety cap: a run that
finds more eligible files than the cap deletes nothing.

## Where it must run (production)

**Install it on one of tracevm01–06, and nowhere else.** Root on those VMs is
not squashed, so the purge can delete any user's files. Every other host is
squashed, set by the VAST view `/trace`, policy `trace_hosts`:

| Hosts | Root on that host |
|---|---|
| tracevm01–06 (172.19.21.20–25) | no squash: can delete anything |
| trace01–trace123 compute nodes | root squash: deletes fail |
| trace-vast-dashboard, any other host | not listed: don't use |

Run it on **one** VM only. Two purge hosts would race each other.
`trace.cmu.edu` alternates between tracevm05 and tracevm06, so install on a
specific VM by name, not through `trace.cmu.edu`.

What tracevm05 and tracevm06 have (checked 2026-11-06; tracevm01–04 not checked):

- `/trace` is mounted from `172.19.21.14:/trace`, so use
  `catalog_root = local_root = /trace/scratch`.
- RHEL 8.8. The default `python3` is 3.6, but `/usr/bin/python3.11` is
  installed; `install.sh` finds and uses it.
- No route to VMS. Direct connections time out, and proxy.cmu.edu refuses
  them (403). Ask networking to allow the chosen VM in the proxy ACL, as they
  did for trace-dev.

## Dashboard upload (file lists on /admin/scratch-files)

Each run writes `reports/deletion_list_YYYY-MM-DD.csv.gz`, which lists every file
the run handled and every file the next run will delete. Columns: `status`
(deleted, would_delete, skipped, gone, tomorrow), `path`, `owner`, `size_bytes`,
`created`, `eligible_after`, `reason`. A small `.json` summary sits next to it.
With `[upload] enabled = true`, the run sends the CSV, the text report and the
JSON to the dashboard by sftp. The dashboard lists runs at `/admin/scratch-files`
and has a CSV download plus a preview of the first 1,000 rows. The text report
is a summary only (totals per user, skip reasons); every file is in the CSV.

- Purge host: `install.sh` creates `/etc/scratch-purge/upload_key` and records
  the dashboard's host key in `/etc/scratch-purge/upload_known_hosts`. Check
  the fingerprint it prints against `ssh-keygen -lf
  /etc/ssh/ssh_host_ed25519_key.pub` on the dashboard. It also prints the
  public key.
- Dashboard (already set up): account `purge-upload`, password locked. Add the
  purge host's public key to `~purge-upload/.ssh/authorized_keys`, restricted
  to sftp in the upload directory:
  ```
  restrict,command="/usr/libexec/openssh/sftp-server -d /var/lib/scratch-purge-reports -u 027" ssh-ed25519 AAAA... scratch-purge@HOST
  ```
- `/var/lib/scratch-purge-reports` (owner purge-upload, group apache, mode 2750,
  SELinux type `httpd_sys_content_t`) is created by
  `/etc/tmpfiles.d/scratch-purge-reports.conf`. That file also deletes uploads
  more than **365 days** old (by mtime). The purge host keeps its own copies in
  `reports/` and the full `deleted.tsv` log indefinitely.
- An upload failure makes the run exit 1 but changes nothing else. Re-send
  with a manual run: `--dry-run --upload` (manual runs don't upload without
  `--upload`).

## Host requirements

- `catalog_root` NFS-mounted at `local_root`, with root able to delete files
  there (no root squash: see above)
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
- `/var/lib/scratch-purge/reports/deletion_list_YYYY-MM-DD.csv.gz` / `.json`: full file list and summary
- `/etc/scratch-purge/upload_key`, `upload_known_hosts`: sftp key and host key for the dashboard upload
- `/var/lib/scratch-purge/state.json`: date of the last completed run
- `journalctl -u scratch-purge`: run logs

## One user's stale files only

`scratch_purge_user.py` deletes one user's files under one directory that are
past `max_age_days`, using the same config and the same per-file safety checks,
plus one more: the file's uid on disk must match the Catalog uid. It is a dry run
unless you pass `--delete`, refuses `--days` below 30, and writes a CSV of every
file and its result.

```bash
# on trace-dev (has VMS access): save the user's stale Catalog rows
sudo bash -c 'set -a; . /etc/scratch-purge/env; set +a
  /opt/scratch-purge/scratch_purge_user.py --owner muchuan2 --path /trace/scratch/shen \
      --dump-catalog /var/lib/scratch-purge/muchuan2_rows.json'
# copy muchuan2_rows.json to a tracevm (not into a shared dir like /tmp), then there:
sudo /usr/bin/python3.11 /opt/scratch-purge/scratch_purge_user.py --owner muchuan2 \
    --path /trace/scratch/shen --catalog-file muchuan2_rows.json            # dry run, checks disk
sudo /usr/bin/python3.11 /opt/scratch-purge/scratch_purge_user.py --owner muchuan2 \
    --path /trace/scratch/shen --catalog-file muchuan2_rows.json --delete
```

Output goes to `state_dir` by default: the per-file CSV (`cleanup_<owner>_<timestamp>[_dryrun].csv`)
and the deletion log (`cleanup_<owner>.tsv`). The script runs as root, so it never writes through
a symlink or over an existing file: `--list-out` and `--dump-catalog` must be new paths.

## Testing

```bash
python3 -m unittest discover -s tests -v   # in the package dir
scratch_purge.py --now 2026-12-31T02:00 --dry-run --no-email --report-out /tmp/r.txt
scratch_purge.py --force ...                   # run again even if today's run happened
scratch_purge.py --dump-catalog rows.json      # on a host with VMS access
scratch_purge.py --catalog-file rows.json ...  # on the NFS client
```
