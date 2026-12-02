import json, tempfile, time, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
from src.core.foundation import Paths,Settings
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.backups import Backups,inspect_archive,apply_pending,INTERVAL,PLAYER,atomic_copy

class BackupTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Paths(Path(t.name)/'alpha').prepare().root
        self.player=PlayerDB(self.root)
        self.log=Diagnostics(self.root/'logs');self.addCleanup(self.log.close)
        self.backups=Backups(self.root,self.player,self.log)
    def test_first_daily_and_manual_retention(self):
        rows=self.backups.maintain();self.assertEqual(len(rows),1);self.assertEqual(rows[0]['status'],'Verified')
        self.assertEqual(self.backups.maintain(),rows)
        manual=self.backups.create('manual')
        now=time.time()
        for offset in (400,300,200,100):self.backups.create('automatic',now=now-offset)
        rows=self.backups.inventory()
        self.assertEqual(sum(r['group']=='automatic' for r in rows),3);self.assertTrue(manual.exists())
        self.assertFalse(self.backups.due(rows,now));self.assertTrue(self.backups.due(rows,now+INTERVAL+1))
    def test_restore_all_accounts_and_settings(self):
        a=self.player.activate('eu','a','1');self.player.add_battles(a,[('a1',{'xp':42})])
        b=self.player.activate('eu','b','2');self.player.add_battles(b,[('b1',{'xp':21})])
        Settings(self.root).update(game_path='old')
        archive=self.backups.create('manual')
        self.player.add_battles(b,[('b2',{'xp':100})]);Settings(self.root).update(game_path='new')
        self.backups.stage_restore(archive);self.assertEqual(PlayerDB(self.root).status()['battles'],3)
        self.assertEqual(apply_pending(self.root),'restored')
        self.assertEqual(PlayerDB(self.root).status()['accounts'],2);self.assertEqual(PlayerDB(self.root).status()['battles'],2)
        self.assertEqual(Settings(self.root).values['game_path'],'old')
        self.assertEqual(len(list((self.root/'backups'/'recovery').glob('*.zip'))),1)
    def test_full_restore_fresh(self):
        (self.root/'assets'/'example.bin').write_bytes(b'asset')
        (self.root/'WoTQuartermaster.exe').write_bytes(b'exe')
        (self.root/'updates'/'staging').mkdir();(self.root/'updates'/'staging'/'temp.exe').write_bytes(b'temp')
        archive=self.backups.create('full');m=inspect_archive(archive)
        self.assertIn('assets/example.bin',m['files']);self.assertNotIn('WoTQuartermaster.exe',m['files']);self.assertNotIn('updates/staging/temp.exe',m['files'])
        other=Paths(self.root.parent/'other').prepare().root
        mgr=Backups(other,PlayerDB(other),self.log);mgr.import_file(archive)
        p=mgr.inventory()[0]['path'];mgr.stage_restore(p)
        self.assertEqual(apply_pending(other),'restored');self.assertEqual((other/'assets'/'example.bin').read_bytes(),b'asset')
        self.assertFalse(Settings(other).flag('third_party_modules'));self.assertTrue(Settings(other).flag('safe_modules'))
    def test_failed_creation_keeps_verified(self):
        p=self.backups.create('automatic')
        with patch('src.core.backups.write_archive',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.backups.create('automatic')
        self.assertTrue(p.exists());self.assertEqual(len(self.backups.inventory()),1)
    def test_unsafe_and_corrupt_archives(self):
        p=self.root/'bad.zip'
        with zipfile.ZipFile(p,'w') as z:z.writestr('../outside','bad')
        with self.assertRaises(ValueError):self.backups.import_file(p)
        good=self.backups.create('manual')
        with zipfile.ZipFile(good,'a') as z:z.writestr('unexpected','bad')
        with self.assertRaises(ValueError):self.backups.stage_restore(good)
        self.assertFalse(self.backups.pending.exists());self.assertFalse((self.root.parent/'outside').exists())
    def test_interrupted_restore_rolls_back(self):
        p=self.backups.create('manual');Settings(self.root).update(game_path='retain')
        self.backups.stage_restore(p)
        import src.core.backups as mod
        real=mod.atomic_copy
        fired=[False]
        def interrupt(src,dst,cancel=None):
            if dst==self.root/'settings.ini' and not fired[0]:
                fired[0]=True;raise KeyboardInterrupt()
            return real(src,dst,cancel)
        with patch.object(mod,'atomic_copy',side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):apply_pending(self.root)
        self.assertTrue((self.backups.pending/'journal.json').exists())
        self.assertEqual(apply_pending(self.root),'rolled-back')
        self.assertEqual(Settings(self.root).values['game_path'],'retain')
        self.assertEqual(PlayerDB(self.root).status()['status'],'Ready')

    def test_missing_staged_archive_is_quarantined(self):
        p=self.backups.create('manual');self.backups.stage_restore(p)
        pending=self.backups.pending;(pending/'restore.zip').unlink()
        (pending/'old').mkdir();(pending/'new').mkdir()
        Settings(self.root).update(game_path='retain')
        self.assertEqual(apply_pending(self.root),'abandoned')
        self.assertFalse(pending.exists());self.assertTrue(p.exists())
        self.assertTrue(list(self.backups.folder.glob('.restore_abandoned_*')))
        self.assertEqual(Settings(self.root).values['game_path'],'retain')
        self.assertIsNone(apply_pending(self.root))
        self.assertIn('RESTORE_PREFLIGHT_FAILED',(self.backups.folder/'restore-startup.log').read_text())
    def test_preflight_access_denied(self):
        p=self.backups.create('manual');self.backups.stage_restore(p)
        Settings(self.root).update(game_path='retain')
        with patch('src.core.backups.inspect_archive',side_effect=PermissionError(5,'Access is denied')):
            self.assertEqual(apply_pending(self.root),'abandoned')
        self.assertEqual(Settings(self.root).values['game_path'],'retain')
        self.assertFalse(self.backups.pending.exists());self.assertTrue(p.exists())
    def test_committed_cleanup_denied_no_repeat_restore(self):
        p=self.backups.create('manual');self.backups.stage_restore(p)
        Settings(self.root).update(game_path='changed')
        import src.core.backups as mod
        real=mod.retry_replace
        def locked(src,dst):
            if Path(src)==self.backups.pending:raise PermissionError(5,'Access is denied')
            return real(src,dst)
        with patch.object(mod,'retry_replace',side_effect=locked):
            self.assertEqual(apply_pending(self.root),'restored')
            self.assertTrue(self.backups.pending.exists())
            self.assertFalse((self.backups.pending/'journal.json').exists())
            self.assertEqual(Settings(self.root).values['game_path'],'')
            Settings(self.root).update(game_path='after-restore')
            self.assertEqual(apply_pending(self.root),'restored')
            self.assertEqual(Settings(self.root).values['game_path'],'after-restore')
        self.assertEqual(apply_pending(self.root),'restored')
        self.assertIsNone(apply_pending(self.root))
        self.assertEqual(len(list((self.root/'backups'/'recovery').glob('*.zip'))),1)
    def test_cleanup_after_retirement_nonfatal(self):
        p=self.backups.create('manual');self.backups.stage_restore(p)
        with patch('src.core.backups.shutil.rmtree',side_effect=PermissionError(5,'Access is denied')):
            self.assertEqual(apply_pending(self.root),'restored')
        self.assertFalse(self.backups.pending.exists())
        self.assertTrue(list(self.backups.folder.glob('.restore_restored_*')))
        self.assertIsNone(apply_pending(self.root))
    def test_legacy_full_archive_with_catalogue(self):
        from src.core.qmpack import Catalogue
        from test_database import fixture
        pack=self.root/'fixture.qmpack';fixture(pack);cat=Catalogue(self.root);cat.install(pack)
        p=self.backups.create('full');old=p.with_name('legacy.zip')
        with zipfile.ZipFile(p) as src,zipfile.ZipFile(old,'w',compression=zipfile.ZIP_DEFLATED) as dst:
            for n in src.namelist():
                data=src.read(n)
                if n=='manifest.json':
                    m=json.loads(data);m['core']='A-v0.1.3';data=json.dumps(m).encode()
                dst.writestr(n,data)
        self.backups.stage_restore(old);self.assertEqual(apply_pending(self.root),'restored')
        reopened=Catalogue(self.root);self.assertEqual(reopened.load()['revision'],'test');self.assertEqual(reopened.sha,cat.sha)
    def test_cancel_staged_restore(self):
        p=self.backups.create('manual');self.backups.stage_restore(p)
        self.backups.cancel_restore();self.assertFalse(self.backups.pending.exists());self.assertTrue(p.exists())
        self.assertTrue(list(self.backups.folder.glob('.restore_cancelled_*')))
        self.assertIsNone(apply_pending(self.root))
    def test_missing_rollback_original_preserves_journal(self):
        p=self.backups.create('manual');self.backups.stage_restore(p)
        import src.core.backups as mod
        real=mod.atomic_copy
        def interrupt(src,dst,cancel=None):
            if dst==self.root/'settings.ini':raise KeyboardInterrupt()
            return real(src,dst,cancel)
        with patch.object(mod,'atomic_copy',side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):apply_pending(self.root)
        (self.backups.pending/'old'/'settings.ini').write_text('corrupt')
        with self.assertRaises(ValueError):apply_pending(self.root)
        self.assertTrue((self.backups.pending/'journal.json').exists())
