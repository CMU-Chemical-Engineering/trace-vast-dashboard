"""Unit tests for scripts/scratch_purge.py (no VAST access needed).

Run:  python3 -m unittest tests/test_scratch_purge.py -v
"""
import configparser
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

_here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(_here, '..', 'scripts'), os.path.join(_here, '..')]  # repo / package layout
import scratch_purge as sp  # noqa: E402

ET = ZoneInfo('America/New_York')
AGE = timedelta(days=29)
ROOT = '/trace/scratch'


def row(created, name='f', parent=ROOT + '/u/', ctime=None, size=10, owner='alice'):
    """Catalog-style row; times given as aware datetimes."""
    utc = lambda d: d.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    return {'parent_path': parent, 'name': name, 'size': size, 'owner_name': owner,
            'uid': 1, 'creation_time': utc(created), 'ctime': utc(ctime or created)}


def run_at(local):
    """A scheduled run at the given local wall time; returns (now, next_run) in UTC."""
    now = local.astimezone(timezone.utc)
    return now, sp.next_run_after(now, ET, 2)


def lists(rows, local_now):
    now, nxt = run_at(local_now)
    today, tomorrow = sp.classify(rows, now, nxt, AGE, ROOT)
    names = lambda xs: sorted(x['path'].rsplit('/', 1)[1] for x in xs)
    return names(today), names(tomorrow)


class TestNextRun(unittest.TestCase):

    def fmt(self, local):
        return run_at(local)[1].astimezone(ET).strftime('%F %H:%M %Z')

    def test_ordinary_day(self):
        self.assertEqual(self.fmt(datetime(2026, 11, 3, 2, 0, tzinfo=ET)), '2026-11-04 02:00 EST')

    def test_year_end(self):
        self.assertEqual(self.fmt(datetime(2026, 12, 31, 2, 0, tzinfo=ET)), '2027-01-01 02:00 EST')

    def test_spring_forward_02_00_does_not_exist(self):
        # Mar 14 2027 02:00 is skipped; the timer's 03:00 fallback run is the next run.
        self.assertEqual(self.fmt(datetime(2027, 3, 13, 2, 0, tzinfo=ET)), '2027-03-14 03:00 EDT')
        self.assertEqual(run_at(datetime(2027, 3, 13, 2, 0, tzinfo=ET))[1]
                         - run_at(datetime(2027, 3, 13, 2, 0, tzinfo=ET))[0], timedelta(hours=24))

    def test_day_after_spring_forward(self):
        now = datetime(2027, 3, 14, 3, 0, tzinfo=ET)
        self.assertEqual(self.fmt(now), '2027-03-15 02:00 EDT')
        self.assertEqual(run_at(now)[1] - run_at(now)[0], timedelta(hours=23))

    def test_fall_back_25_hour_gap(self):
        now = datetime(2026, 10, 31, 2, 0, tzinfo=ET)
        self.assertEqual(self.fmt(now), '2026-11-01 02:00 EST')
        self.assertEqual(run_at(now)[1] - run_at(now)[0], timedelta(hours=25))

    def test_late_manual_run_still_targets_next_day(self):
        self.assertEqual(self.fmt(datetime(2026, 11, 3, 23, 30, tzinfo=ET)), '2026-11-04 02:00 EST')


class TestClassify(unittest.TestCase):
    RUN = datetime(2026, 12, 31, 2, 0, tzinfo=ET)       # next run Jan 1 02:00

    def test_exactly_29_days_is_not_yet_deleted(self):
        created = self.RUN - AGE
        self.assertEqual(lists([row(created, 'f')], self.RUN), ([], ['f']))
        self.assertEqual(lists([row(created - timedelta(microseconds=1), 'f')], self.RUN), (['f'], []))

    def test_created_today_is_in_neither_list(self):
        self.assertEqual(lists([row(self.RUN - timedelta(hours=1))], self.RUN), ([], []))

    def test_overdue_files_deleted_today(self):
        self.assertEqual(lists([row(self.RUN - timedelta(days=200), 'old')], self.RUN), (['old'], []))

    def test_year_end(self):
        rows = [
            row(datetime(2026, 12, 2, 1, 59, 59, tzinfo=ET), 'due_dec31_015959'),  # deleted today
            row(datetime(2026, 12, 2, 2, 0, 0, tzinfo=ET), 'due_dec31_020000'),    # exactly 29d: tomorrow
            row(datetime(2026, 12, 2, 13, 0, tzinfo=ET), 'due_dec31_1300'),        # tomorrow (next run)
            row(datetime(2026, 12, 3, 0, 0, tzinfo=ET), 'due_jan01_0000'),         # tomorrow
            row(datetime(2026, 12, 3, 1, 59, 59, tzinfo=ET), 'due_jan01_015959'),  # tomorrow
            row(datetime(2026, 12, 3, 2, 0, 0, tzinfo=ET), 'due_jan01_020000'),    # day after
            row(datetime(2026, 12, 3, 13, 0, tzinfo=ET), 'due_jan01_1300'),        # day after
        ]
        today, tomorrow = lists(rows, self.RUN)
        self.assertEqual(today, ['due_dec31_015959'])
        self.assertEqual(tomorrow, ['due_dec31_020000', 'due_dec31_1300',
                                    'due_jan01_0000', 'due_jan01_015959'])

    def test_new_year_run(self):
        run = datetime(2027, 1, 1, 2, 0, tzinfo=ET)
        rows = [row(datetime(2026, 12, 2, 13, 0, tzinfo=ET), 'a'),
                row(datetime(2026, 12, 3, 13, 0, tzinfo=ET), 'b'),
                row(datetime(2026, 12, 4, 13, 0, tzinfo=ET), 'c')]
        self.assertEqual(lists(rows, run), (['a'], ['b']))

    def test_et_day_not_utc_day(self):
        # 23:30 EST Dec 2 = 04:30 UTC Dec 3; due 23:30 EST Dec 31 -> deleted at the Jan 1 02:00 run.
        created = datetime(2026, 12, 3, 4, 30, tzinfo=timezone.utc)
        self.assertEqual(lists([row(created, 'late')], self.RUN), ([], ['late']))
        self.assertEqual(lists([row(created, 'late')], datetime(2027, 1, 1, 2, 0, tzinfo=ET)),
                         (['late'], []))

    def test_spring_forward_day(self):
        # Mar 14 2027: 02:00 does not exist, run happens at 03:00 EDT.
        run = datetime(2027, 3, 14, 3, 0, tzinfo=ET)
        rows = [row(datetime(2027, 2, 13, 2, 30, tzinfo=ET), 'due_0330_edt'),  # 29x24h later = 03:30 EDT
                row(datetime(2027, 2, 13, 1, 30, tzinfo=ET), 'due_0130_est')]
        self.assertEqual(lists(rows, run), (['due_0130_est'], ['due_0330_edt']))

    def test_fall_back_day(self):
        run = datetime(2026, 11, 1, 2, 0, tzinfo=ET)     # 02:00 EST, next run Nov 2 02:00 EST
        created = datetime(2026, 10, 3, 1, 30, tzinfo=ET)  # EDT; +29x24h = Nov 1 00:30 EST
        self.assertEqual(lists([row(created, 'f')], run), (['f'], []))

    def test_leap_day(self):
        created = datetime(2028, 2, 29, 9, 0, tzinfo=ET)
        self.assertEqual(lists([row(created, 'leap')], datetime(2028, 3, 29, 2, 0, tzinfo=ET)),
                         ([], ['leap']))
        self.assertEqual(lists([row(created, 'leap')], datetime(2028, 3, 30, 2, 0, tzinfo=ET)),
                         (['leap'], []))

    def test_rows_outside_root_ignored(self):
        old = datetime(2020, 1, 1, tzinfo=ET)
        rows = [row(old, 'x', parent='/trace/scratchX/u/'), row(old, 'y', parent='/trace/home/u/'),
                row(old, 'z')]
        self.assertEqual(lists(rows, self.RUN)[0], ['z'])


class TestDelete(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, 'scratch')
        os.makedirs(os.path.join(self.root, 'u'))
        self.outside = os.path.join(self.tmp.name, 'outside')
        os.makedirs(self.outside)
        self.cfg = configparser.ConfigParser()
        self.cfg.read_dict({'catalog': {'catalog_root': ROOT},
                            'purge': {'local_root': self.root, 'max_delete_per_run': '0'}})

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, rel, base=None):
        p = os.path.join(base or self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as fh:
            fh.write('x')
        return p

    def item(self, rel, ctime_of=None):
        ct = os.lstat(ctime_of).st_ctime if ctime_of else 0
        return {'path': f"{ROOT}/{rel}", 'owner': 'alice', 'size': 1,
                'created': datetime(2020, 1, 1, tzinfo=timezone.utc),
                'ctime': datetime.fromtimestamp(ct, tz=timezone.utc)}

    def run_delete(self, items, dry=False):
        buf = io.StringIO()
        stats, skipped = sp.delete_files(items, self.cfg, dry, buf)
        return stats, {os.path.basename(i['path']): why for i, why in skipped}, buf.getvalue()

    def test_deletes_matching_file_and_logs(self):
        p = self.make('u/a.txt')
        stats, skipped, logtxt = self.run_delete([self.item('u/a.txt', p)])
        self.assertFalse(os.path.exists(p))
        self.assertEqual((stats['deleted'], skipped), (1, {}))
        self.assertIn('u/a.txt', logtxt)

    def test_dry_run_deletes_nothing(self):
        p = self.make('u/a.txt')
        stats, _, logtxt = self.run_delete([self.item('u/a.txt', p)], dry=True)
        self.assertTrue(os.path.exists(p))
        self.assertEqual((stats['would_delete'], logtxt), (1, ''))

    def test_ctime_mismatch_skipped(self):
        p = self.make('u/a.txt')
        it = self.item('u/a.txt', p)
        it['ctime'] -= timedelta(seconds=5)          # file "changed" after snapshot
        _, skipped, _ = self.run_delete([it])
        self.assertTrue(os.path.exists(p))
        self.assertIn('ctime mismatch', skipped['a.txt'])

    def test_ctime_change_within_a_second_skipped(self):
        p = self.make('u/a.txt')
        it = self.item('u/a.txt', p)
        it['ctime'] -= timedelta(milliseconds=20)     # chmod right after the snapshot
        _, skipped, _ = self.run_delete([it])
        self.assertTrue(os.path.exists(p))
        self.assertIn('ctime mismatch', skipped['a.txt'])

    def test_missing_file_counted_as_gone(self):
        stats, skipped, _ = self.run_delete([self.item('u/nope.txt')])
        self.assertEqual((stats['gone'], skipped), (1, {}))

    def test_symlink_not_deleted(self):
        target = self.make('t.txt', self.outside)
        link = os.path.join(self.root, 'u', 'link')
        os.symlink(target, link)
        _, skipped, _ = self.run_delete([self.item('u/link', link)])
        self.assertTrue(os.path.islink(link) and os.path.exists(target))
        self.assertIn('not a regular file', skipped['link'])

    def test_parent_symlink_escape_refused(self):
        victim = self.make('d/f.txt', self.outside)
        os.symlink(os.path.join(self.outside, 'd'), os.path.join(self.root, 'swapped'))
        _, skipped, _ = self.run_delete([self.item('swapped/f.txt', victim)])
        self.assertTrue(os.path.exists(victim))
        self.assertIn('not a plain directory', skipped['f.txt'])

    def test_dotdot_component_refused(self):
        victim = self.make('v.txt', self.outside)
        _, skipped, _ = self.run_delete([self.item('../outside/v.txt', victim)])
        self.assertTrue(os.path.exists(victim))
        self.assertIn('bad path component', skipped['v.txt'])

    def test_cap_refuses_whole_run(self):
        self.cfg['purge']['max_delete_per_run'] = '1'
        a, b = self.make('u/a'), self.make('u/b')
        with self.assertRaises(RuntimeError):
            self.run_delete([self.item('u/a', a), self.item('u/b', b)])
        self.assertTrue(os.path.exists(a) and os.path.exists(b))

    def test_blank_local_root_lists_without_touching_disk(self):
        self.cfg['purge']['local_root'] = ''
        p = self.make('u/a.dat')
        items = [self.item('u/a.dat', p), self.item('u/missing.dat', p)]
        stats, skipped, logtxt = self.run_delete(items, dry=True)
        self.assertEqual((stats['would_delete'], skipped, logtxt), (2, {}, ''))
        self.assertEqual({i['status'] for i in items}, {'would_delete'})
        self.assertTrue(os.path.exists(p))

    def test_blank_local_root_refuses_delete(self):
        self.cfg['purge']['local_root'] = ''
        with self.assertRaises(RuntimeError):
            self.run_delete([], dry=False)

    def test_missing_local_root_refused(self):
        self.cfg['purge']['local_root'] = os.path.join(self.tmp.name, 'not_mounted')
        with self.assertRaises(RuntimeError):
            self.run_delete([])


class TestReport(unittest.TestCase):

    def test_report_sections_and_escaping(self):
        cfg = configparser.ConfigParser()
        cfg.read_dict({'catalog': {'catalog_root': ROOT}, 'purge': {'max_age_days': '29'}})
        now, nxt = run_at(datetime(2026, 12, 31, 2, 0, tzinfo=ET))
        rows = [row(datetime(2026, 11, 1, 13, 0, tzinfo=ET), 'tab\there'),
                row(datetime(2026, 11, 1, 14, 0, tzinfo=ET), 'skipped.txt'),
                row(datetime(2026, 12, 2, 13, 0, tzinfo=ET), 'tomorrow.txt')]
        today, tomorrow = sp.classify(rows, now, nxt, AGE, ROOT)
        skipped = [(today[1], 'changed since Catalog snapshot (ctime mismatch)')]
        stats = {'deleted': 1, 'deleted_bytes': 10}
        text, body = sp.build_report(today, tomorrow, stats, skipped, now, nxt, ET, cfg, False)
        self.assertIn('DELETED TODAY (Thu 2026-12-31): 1 file(s)', text)
        self.assertIn('SKIPPED TODAY', text)
        self.assertRegex(text, r'1  changed since Catalog snapshot \(ctime mismatch\)')
        self.assertIn('TO BE DELETED TOMORROW (next run Fri 2027-01-01 02:00): 1 file(s)', text)
        self.assertNotIn('tab', text)  # no file names; they're in the CSV
        self.assertIn('1 file(s), 10 B deleted; 1 skipped', body)
        text, _ = sp.build_report(today, tomorrow, {}, [], now, nxt, ET, cfg, True)
        self.assertIn('WOULD BE DELETED', text)


class TestRun(unittest.TestCase):
    """Whole scheduled runs from a saved Catalog file (no VAST, no mail server)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, 'scratch')
        os.makedirs(os.path.join(self.root, 'u'))
        self.old = os.path.join(self.root, 'u', 'old.dat')
        with open(self.old, 'w') as fh:
            fh.write('x')
        ct = datetime.fromtimestamp(os.lstat(self.old).st_ctime, tz=timezone.utc)
        self.rows = os.path.join(self.tmp.name, 'rows.json')
        with open(self.rows, 'w') as fh:
            json.dump([row(datetime(2020, 1, 1, tzinfo=timezone.utc), 'old.dat', ctime=ct),
                       row(datetime.now(timezone.utc), 'new.dat')], fh)
        self.state = os.path.join(self.tmp.name, 'state')
        self.cfg = configparser.ConfigParser()
        self.cfg.read_dict({'catalog': {'catalog_root': ROOT},
                            'purge': {'local_root': self.root, 'delete': 'true',
                                      'state_dir': self.state},
                            'report': {'recipients': 'a@example.com'}})

    def tearDown(self):
        self.tmp.cleanup()

    def run_sched(self, email, mail_error=None):
        self.cfg['report']['email'] = email
        sent = []

        def fake_send(*a, **kw):
            sent.append(a[2])
            if mail_error:
                raise mail_error
        args = sp.argparse.Namespace(now=None, dry_run=False, force=False, force_report=False,
                                     no_email=False, to=None, catalog_file=self.rows,
                                     dump_catalog=None, report_out=None, upload=False)
        with mock.patch.object(sp, 'send_mail', fake_send):
            return sp.run(args, self.cfg), sent

    def run_upload(self, sftp_rc=0, **argv):
        self.cfg['report']['email'] = 'false'
        self.cfg['upload'] = {'enabled': 'true', 'host': 'dash.example', 'user': 'purge-upload',
                              'remote_dir': '/srv/r', 'ssh_key': '/k'}
        calls = []

        def fake_run(cmd, input, **kw):
            calls.append((cmd, input))
            return sp.subprocess.CompletedProcess(cmd, sftp_rc, '', 'Connection refused')
        args = dict(now=None, dry_run=False, force=False, force_report=False, no_email=False,
                    to=None, catalog_file=self.rows, dump_catalog=None, report_out=None,
                    upload=False)
        args.update(argv)
        with mock.patch.object(sp.subprocess, 'run', fake_run):
            return sp.run(sp.argparse.Namespace(**args), self.cfg), calls

    def file_list(self):
        import csv, gzip
        reports = os.path.join(self.state, 'reports')
        [name] = [n for n in os.listdir(reports) if n.endswith('.csv.gz')]
        with gzip.open(os.path.join(reports, name), 'rt', newline='') as fh:
            return list(csv.DictReader(fh))

    def state_json(self):
        with open(os.path.join(self.state, 'state.json')) as fh:
            return json.load(fh)

    def test_email_off_deletes_saves_report_and_sends_nothing(self):
        rc, sent = self.run_sched('false')
        self.assertEqual((rc, sent), (0, []))
        self.assertFalse(os.path.exists(self.old))
        self.assertEqual(sorted(n.split('_')[0] for n in os.listdir(os.path.join(self.state, 'reports'))),
                         ['deletion', 'deletion', 'report'])
        self.assertIn('last_run_date', self.state_json())

    def test_email_on_sends_one_report(self):
        rc, sent = self.run_sched('true')
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)

    def test_mail_failure_still_records_run(self):
        rc, _ = self.run_sched('true', mail_error=OSError('no route to host'))
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(self.old))
        self.assertIn('last_run_date', self.state_json())   # 03:00 fallback won't redo the run

    def test_file_list_csv_and_summary(self):
        self.run_sched('false')
        rows = self.file_list()
        self.assertEqual([(r['status'], r['path'], r['size_bytes']) for r in rows],
                         [('deleted', ROOT + '/u/old.dat', '10')])
        self.assertEqual(sp.CSV_FIELDS, list(rows[0].keys()))
        reports = os.path.join(self.state, 'reports')
        [js] = [n for n in os.listdir(reports) if n.endswith('.json')]
        with open(os.path.join(reports, js)) as fh:
            meta = json.load(fh)
        self.assertEqual(meta['summary'], {'deleted': {'files': 1, 'bytes': 10}})
        self.assertFalse(meta['dry_run'])

    def test_dry_run_file_list_says_would_delete(self):
        self.cfg['purge']['delete'] = 'false'
        self.run_sched('false')
        self.assertEqual([r['status'] for r in self.file_list()], ['would_delete'])
        self.assertTrue(os.path.exists(self.old))

    def test_upload_marks_running_then_sends_csv_report_json_and_clears_marker(self):
        rc, calls = self.run_upload()
        self.assertEqual(rc, 0)
        [(cmd, marker), (_, batch)] = calls
        self.assertEqual(cmd[:3], ['sftp', '-b', '-'])
        self.assertEqual(cmd[-1], 'purge-upload@dash.example')
        self.assertIn('BatchMode=yes', cmd)
        # 1st connection: running.json goes up before the slow Catalog query
        self.assertIn('put "', marker)
        self.assertIn('"/srv/r/running.json.part"', marker)
        with open(os.path.join(self.state, 'running.json')) as fh:
            info = json.load(fh)
        self.assertEqual(set(info), {'host', 'pid', 'started_at', 'catalog_root', 'dry_run'})
        # 2nd connection: csv, txt, json, then the marker is removed in the same batch
        puts = [l.split('"')[3] for l in batch.splitlines() if l.startswith('put ')]
        self.assertTrue(puts[2].endswith('.json.part') and puts[1].endswith('.txt.part'))
        self.assertTrue(puts[0].startswith('/srv/r/deletion_list_') and puts[0].endswith('.csv.gz.part'))
        self.assertIn('rename "/srv/r/', batch)
        self.assertEqual(batch.splitlines()[-1], '-rm "/srv/r/running.json"')
        [j] = [n for n in os.listdir(os.path.join(self.state, 'reports')) if n.endswith('.json')]
        with open(os.path.join(self.state, 'reports', j)) as fh:
            self.assertGreaterEqual(json.load(fh)['duration_s'], 0)

    def test_upload_failure_returns_1_but_records_run(self):
        rc, calls = self.run_upload(sftp_rc=255)
        # marker upload fails (run continues), report upload fails, no marker to clear
        self.assertEqual((rc, len(calls)), (1, 2))
        self.assertFalse(os.path.exists(self.old))
        self.assertIn('last_run_date', self.state_json())

    def test_marker_cleared_when_run_crashes(self):
        calls = []

        def fake_run(cmd, input, **kw):
            calls.append(input)
            return sp.subprocess.CompletedProcess(cmd, 0, '', '')
        self.cfg['upload'] = {'enabled': 'true', 'host': 'h', 'user': 'u', 'remote_dir': '/srv/r'}
        args = sp.argparse.Namespace(now=None, dry_run=False, force=True, force_report=False,
                                     no_email=False, to=None, catalog_file=self.rows,
                                     dump_catalog=None, report_out=None, upload=True)
        with mock.patch.object(sp.subprocess, 'run', fake_run), \
                mock.patch.object(sp, 'classify', side_effect=RuntimeError('boom')), \
                self.assertRaises(RuntimeError):
            sp.run(args, self.cfg)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].strip(), '-rm "/srv/r/running.json"')

    def test_manual_run_uploads_only_with_flag(self):
        self.assertEqual(self.run_upload(dry_run=True)[1], [])
        self.assertEqual(len(self.run_upload(dry_run=True, upload=True)[1]), 2)

    def test_now_and_dump_never_mark_running(self):
        self.assertEqual(self.run_upload(now='2026-12-31T02:00:00-05:00', upload=True)[1], [])

    def test_report_has_no_file_lines_csv_complete(self):
        now = datetime(2026, 11, 12, 9, tzinfo=ET).astimezone(timezone.utc)
        nxt = sp.next_run_after(now, ET, 2)
        cfg = configparser.ConfigParser()
        cfg.read_dict({'catalog': {'catalog_root': ROOT}, 'purge': {'local_root': ''}})
        items = [{'path': f"{ROOT}/u/f{n}", 'owner': 'alice' if n < 7 else 'bob', 'size': 1,
                  'status': 'would_delete',
                  'created': now - timedelta(days=40), 'due': now - timedelta(days=11)}
                 for n in range(10)]
        skipped = [(items[0], 'mtime changed')]
        text, _ = sp.build_report(items, [], {}, skipped, now, nxt, ET, cfg, True)
        self.assertNotIn(f"{ROOT}/u/f", text)
        self.assertRegex(text, r'alice\s+6')
        self.assertRegex(text, r'bob\s+3')
        self.assertRegex(text, r'1  mtime changed')
        out = os.path.join(self.tmp.name, 'l.csv.gz')
        self.assertEqual(sp.write_file_list(out, items, [], ET)['would_delete']['files'], 10)

    def test_email_attaches_report_and_csv_within_limit(self):
        self.cfg['report'].update({'email': 'true', 'from_address': 'p@example.com',
                                   'smtp_host': 'smtp.example', 'attach_max_mb': '1'})
        sent = []

        class FakeSMTP:
            def __init__(self, *a, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def ehlo(self): pass
            def starttls(self): pass
            def send_message(self, msg): sent.append(msg)
        args = sp.argparse.Namespace(now=None, dry_run=False, force=False, force_report=False,
                                     no_email=False, to=None, catalog_file=self.rows,
                                     dump_catalog=None, report_out=None, upload=False)
        with mock.patch.object(sp.smtplib, 'SMTP', FakeSMTP):
            self.assertEqual(sp.run(args, self.cfg), 0)
        [msg] = sent
        names = sorted(p.get_filename() for p in msg.iter_attachments())
        self.assertTrue(names[0].endswith('.csv.gz') and names[1].endswith('.txt'), names)

    def test_second_run_same_day_is_noop(self):
        self.run_sched('false')
        with open(self.old, 'w') as fh:     # would be "deleted" again if the run repeated
            fh.write('x')
        rc, _ = self.run_sched('false')
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(self.old))


class TestCatalogQuery(unittest.TestCase):
    """VMS Catalog client (standard-library urllib), with the network faked."""

    def cfg(self, **catalog):
        c = configparser.ConfigParser()
        c.read_dict({'catalog': dict({'vms_address': 'vms.example', 'vms_user': 'svc'}, **catalog)})
        return c

    def fake_opener(self, pages, status=200):
        reqs = []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        class Opener:
            def open(self, req, timeout):
                reqs.append((req, timeout))
                if status != 200:
                    raise sp.urllib.error.HTTPError(req.full_url, status, 'err', {}, io.BytesIO(b'denied'))
                return Resp(json.dumps(pages[len(reqs) - 1]).encode())
        return Opener(), reqs

    def test_query_params_auth_and_pagination(self):
        pages = [{'prop_list': ['name', 'size'], 'results': [['a', 1], ['b', 2]],
                  'next': 'https://vms.example/api/bigcatalogconfig/query_data/?page=2'},
                 {'prop_list': ['name', 'size'], 'results': [['c', 3]], 'next': None}]
        opener, reqs = self.fake_opener(pages)
        cutoff = datetime(2026, 10, 8, 7, 0, tzinfo=timezone.utc)
        with mock.patch.dict(os.environ, {'TRACE_API_PASSWORD': 'pw'}), \
                mock.patch.object(sp, '_catalog_opener', return_value=opener):
            rows = list(sp.catalog_query(self.cfg(timeout='42'), '/trace/scratch', cutoff))
        self.assertEqual(rows, [{'name': 'a', 'size': 1}, {'name': 'b', 'size': 2}, {'name': 'c', 'size': 3}])
        first, timeout = reqs[0]
        q = sp.urllib.parse.parse_qs(sp.urllib.parse.urlsplit(first.full_url).query)
        self.assertTrue(first.full_url.startswith('https://vms.example/api/bigcatalogconfig/query_data/?'))
        self.assertEqual(q['path'], ['/trace/scratch/'])
        self.assertEqual(json.loads(q['filters'][0]),
                         {'element_type': {'eq': 'FILE'}, 'creation_time': {'lt': 1791442800000}})
        self.assertEqual(first.get_header('Authorization'), 'Basic c3ZjOnB3')   # svc:pw
        self.assertEqual(timeout, 42)
        self.assertEqual(reqs[1][0].full_url, pages[0]['next'])

    def test_http_error_raises(self):
        opener, _ = self.fake_opener([], status=403)
        with mock.patch.dict(os.environ, {'TRACE_API_PASSWORD': 'pw'}), \
                mock.patch.object(sp, '_catalog_opener', return_value=opener), \
                self.assertRaisesRegex(RuntimeError, r'\(403\).*denied'):
            list(sp.catalog_query(self.cfg(), '/x', datetime.now(timezone.utc)))

    def test_missing_password_raises(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(RuntimeError, 'PASSWORD'):
            list(sp.catalog_query(self.cfg(), '/x', datetime.now(timezone.utc)))

    def proxies(self, cfg):
        with mock.patch.dict(os.environ, {'https_proxy': 'http://env-proxy:1', 'HTTPS_PROXY': 'http://env-proxy:1'}):
            opener = sp._catalog_opener(cfg)
        ph = [h for h in opener.handlers if isinstance(h, sp.urllib.request.ProxyHandler)]
        return ph[0].proxies if ph else None

    def test_configured_proxy_used_env_proxy_ignored(self):
        self.assertEqual(self.proxies(self.cfg(proxy='http://proxy.cmu.edu:3128')),
                         {'https': 'http://proxy.cmu.edu:3128'})
        # proxy blank: no proxy at all (urllib's default env-reading ProxyHandler is not added)
        self.assertIn(self.proxies(self.cfg(proxy='')), (None, {}))

    def test_tls_verified_by_default(self):
        opener = sp._catalog_opener(self.cfg())
        h = [h for h in opener.handlers if isinstance(h, sp.urllib.request.HTTPSHandler)][0]
        self.assertEqual(h._context.verify_mode, sp.ssl.CERT_REQUIRED)
        self.assertTrue(h._context.check_hostname)


if __name__ == '__main__':
    unittest.main()
