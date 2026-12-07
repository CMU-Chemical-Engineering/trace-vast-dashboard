import configparser
import json
import os
import pwd
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (os.path.join(HERE, '..', 'scripts'), os.path.join(HERE, '..')):
    if os.path.exists(os.path.join(d, 'scratch_purge_user.py')):
        sys.path.insert(0, d)
import scratch_purge_user as spu  # noqa: E402

ME = pwd.getpwuid(os.getuid()).pw_name
NOW = datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat()


class TestUserCleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, 'scratch')
        os.makedirs(os.path.join(self.root, 'shen', 'sim'))
        os.makedirs(os.path.join(self.root, 'other'))
        self.rows = []
        self.cfg = os.path.join(self.tmp.name, 'c.ini')
        c = configparser.ConfigParser()
        c['catalog'] = {'catalog_root': '/trace/scratch'}
        c['purge'] = {'local_root': self.root, 'max_age_days': '30', 'state_dir': self.tmp.name}
        with open(self.cfg, 'w') as fh:
            c.write(fh)
        self.catalog = os.path.join(self.tmp.name, 'rows.json')
        self.out = os.path.join(self.tmp.name, 'out.csv')

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, rel, age_days, owner=ME, uid=None):
        local = os.path.join(self.root, rel)
        with open(local, 'w') as fh:
            fh.write('x')
        st = os.stat(local)
        parent, name = os.path.split('/trace/scratch/' + rel)
        self.rows.append({'parent_path': parent + '/', 'name': name, 'size': 1,
                          'owner_name': owner, 'login_name': owner,
                          'uid': os.getuid() if uid is None else uid,
                          'creation_time': iso(NOW - timedelta(days=age_days)),
                          'ctime': iso(datetime.fromtimestamp(st.st_ctime, timezone.utc))})
        return local

    def run_tool(self, *extra):
        with open(self.catalog, 'w') as fh:
            json.dump(self.rows, fh)
        return spu.main(['--config', self.cfg, '--owner', ME, '--path', '/trace/scratch/shen',
                         '--catalog-file', self.catalog, '--list-out', self.out, *extra])

    def test_deletes_only_owner_stale_files_under_path(self):
        old = self.add('shen/sim/old.dat', 31)
        young = self.add('shen/sim/young.dat', 29)
        other_user = self.add('shen/sim/theirs.dat', 60, owner='someoneelse', uid=os.getuid() + 1)
        other_dir = self.add('other/old.dat', 60)
        self.assertEqual(self.run_tool('--delete'), 0)
        self.assertFalse(os.path.exists(old))
        for f in (young, other_user, other_dir):
            self.assertTrue(os.path.exists(f), f)
        log = open(os.path.join(self.tmp.name, f'cleanup_{ME}.tsv')).read()
        self.assertIn('old.dat', log)

    def test_dry_run_deletes_nothing(self):
        old = self.add('shen/sim/old.dat', 31)
        self.assertEqual(self.run_tool(), 0)
        self.assertTrue(os.path.exists(old))
        self.assertIn('would_delete', open(self.out).read())

    def test_uid_mismatch_on_disk_is_skipped(self):
        old = self.add('shen/sim/old.dat', 31)
        self.rows[0]['uid'] = os.getuid() + 1   # Catalog says another uid, but owner name matches
        self.assertEqual(self.run_tool('--delete'), 1)
        self.assertTrue(os.path.exists(old))
        self.assertIn('owner changed on disk', open(self.out).read())

    def test_ctime_mismatch_is_skipped(self):
        old = self.add('shen/sim/old.dat', 31)
        self.rows[0]['ctime'] = iso(NOW - timedelta(days=31))
        self.assertEqual(self.run_tool('--delete'), 1)
        self.assertTrue(os.path.exists(old))

    def test_symlinked_parent_is_skipped(self):
        target = self.add('other/old.dat', 60)
        os.symlink(os.path.join(self.root, 'other'), os.path.join(self.root, 'shen', 'link'))
        self.rows[0].update(parent_path='/trace/scratch/shen/link/')
        self.run_tool('--delete')
        self.assertTrue(os.path.exists(target))

    def test_outputs_never_follow_symlinks_or_overwrite(self):
        self.add('shen/sim/old.dat', 31)
        victim = os.path.join(self.tmp.name, 'victim')
        open(victim, 'w').write('keep')
        os.symlink(victim, self.out)
        with self.assertRaises(OSError):
            self.run_tool()
        self.assertEqual(open(victim).read(), 'keep')
        dump = os.path.join(self.tmp.name, 'dump.json')
        os.symlink(victim, dump)
        with self.assertRaises(OSError):
            spu.main(['--config', self.cfg, '--owner', ME, '--path', '/trace/scratch/shen',
                      '--catalog-file', self.catalog, '--dump-catalog', dump])
        self.assertEqual(open(victim).read(), 'keep')

    def test_default_list_goes_to_state_dir(self):
        self.add('shen/sim/old.dat', 31)
        with open(self.catalog, 'w') as fh:
            json.dump(self.rows, fh)
        spu.main(['--config', self.cfg, '--owner', ME, '--path', '/trace/scratch/shen',
                  '--catalog-file', self.catalog])
        self.assertTrue(any(f.startswith(f'cleanup_{ME}_') and f.endswith('_dryrun.csv')
                            for f in os.listdir(self.tmp.name)))

    def test_refuses_path_outside_root_and_short_age(self):
        with self.assertRaises(SystemExit):
            spu.main(['--config', self.cfg, '--owner', ME, '--path', '/etc', '--catalog-file', self.catalog])
        with self.assertRaises(SystemExit):
            spu.main(['--config', self.cfg, '--owner', ME, '--path', '/trace/scratch/shen',
                      '--days', '7', '--catalog-file', self.catalog])


if __name__ == '__main__':
    unittest.main()
