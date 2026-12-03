import hashlib,json,tempfile,unittest,threading,time
from pathlib import Path
from unittest.mock import patch
from src.core import updater as u
from src.core.foundation import Paths,Settings
from src.core.backups import Backups
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.modules import ModuleStore,make_package
from test_database import fixture

class Updates(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Paths(Path(t.name)/'alpha').prepare().root
        self.player=PlayerDB(self.root);self.log=Diagnostics(self.root/'logs');self.addCleanup(self.log.close)
        self.b=Backups(self.root,self.player,self.log);self.cancel=threading.Event()
        (self.root/u.EXE).write_bytes(b'MZold')
    def entry(self,key,data,v=None):
        asset=u.EXE if key=='desktop' else key[7:]+'.qmodule'
        v=v or ('A-v0.2.4.1' if key=='desktop' else '0.1.1')
        tag=v if key=='desktop' else 'module-test-'+v
        return dict(version=v,asset=asset,release=tag,url=u.RELEASE+tag+'/'+asset,size=len(data),sha256=hashlib.sha256(data).hexdigest(),min_core='A-v0.1.4',max_core='A-v0.2.4.1.99',player_schema=1,notes='Synthetic test')
    def manifest(self,key,e):return u.parse_manifest(json.dumps(dict(schema=2,components={key:e})).encode())
    def test_manifest_rejects_legacy_external_invalid(self):
        e=self.entry('desktop',b'MZnew')
        self.assertEqual(self.manifest('desktop',e)['desktop'],e)
        for bad in ({'url':'https://example.com/bad'},{'sha256':'bad'},{'size':True},{'player_schema':2},{'release':'v0.6.6'},{'asset':'../bad.exe'}):
            with self.assertRaises(ValueError):self.manifest('desktop',e|bad)
        with self.assertRaises(ValueError):u.parse_manifest(b'{"schema":1,"components":{}}')
        with self.assertRaises(ValueError):u.parse_manifest(b'{"schema":2,"schema":2,"components":{}}')
    def prep(self,key,data,e=None):
        m=self.manifest(key,e or self.entry(key,data))
        def dl(entry,dest,cancel):dest.write_bytes(data)
        with patch.object(u,'game_closed',return_value=True),patch.object(u,'download',side_effect=dl):
            return u.prepare(self.root,self.b,m,[key],self.cancel)
    def test_core_transaction_and_player_preservation(self):
        a=self.player.activate('eu','1','s');self.player.add_battles(a,[('b',{'xp':10})])
        token=self.prep('desktop',b'MZnew');tx=u.transaction(self.root,token);p=u.plan_read(tx)
        self.assertTrue(u.fresh_backup(self.root));self.assertEqual((self.root/u.EXE).read_bytes(),b'MZold')
        u.replace_side(self.root,tx,p,'new');self.assertEqual((self.root/u.EXE).read_bytes(),b'MZnew')
        u.replace_side(self.root,tx,p,'old');self.assertEqual((self.root/u.EXE).read_bytes(),b'MZold')
        self.assertEqual(self.player.status()['battles'],1)
    def test_current_module_api_matches_runtime(self):
        from src.core.foundation import VERSION,MODULE_CORE_VERSION
        self.assertEqual(u.compatible_core(VERSION),MODULE_CORE_VERSION)
    def test_module_exact_approval_and_rollback(self):
        raw=make_package('testmod','Test','def register(ctx): return {}',release='0.1.1')
        token=self.prep('module:testmod',raw);tx=u.transaction(self.root,token);p=u.plan_read(tx)
        u.replace_side(self.root,tx,p,'new');s=ModuleStore(self.root);pkg=s.read('testmod',s.entries['testmod']);self.assertTrue(s.official(pkg))
        u.replace_side(self.root,tx,p,'old');self.assertEqual(ModuleStore(self.root).entries,{})
    def test_dependencies_and_game_block(self):
        raw=make_package('testmod','Test','def register(ctx): return {}',release='0.1.1',dependencies={'missing':'1.0.0'})
        with self.assertRaises(ValueError):self.prep('module:testmod',raw)
        with patch.object(u,'game_closed',return_value=False):
            with self.assertRaises(ValueError):u.prepare(self.root,self.b,self.manifest('desktop',self.entry('desktop',b'MZnew')),['desktop'],self.cancel)
        self.assertEqual((self.root/u.EXE).read_bytes(),b'MZold')
    def test_corrupted_staging_rejected_before_write(self):
        token=self.prep('desktop',b'MZnew');tx=u.transaction(self.root,token);p=u.plan_read(tx)
        (tx/'new'/u.EXE).write_bytes(b'corrupt')
        with self.assertRaises(ValueError):u.replace_side(self.root,tx,p,'new')
        self.assertEqual((self.root/u.EXE).read_bytes(),b'MZold')
    def test_backup_failure_prevents_download(self):
        with patch.object(u,'game_closed',return_value=True),patch.object(self.b,'create',side_effect=OSError('disk full')),patch.object(u,'download') as dl:
            with self.assertRaises(OSError):u.prepare(self.root,self.b,self.manifest('desktop',self.entry('desktop',b'MZnew')),['desktop'],self.cancel)
            dl.assert_not_called()
    def test_holds(self):
        u.toggle_hold(self.root,'module:testmod');self.assertEqual(u.hold_set(self.root),{'module:testmod'})
        u.toggle_hold(self.root,'module:testmod');self.assertEqual(u.hold_set(self.root),set())
    def test_catalogue_update_synthetic(self):
        import sqlite3
        from contextlib import closing
        p=self.root/'synthetic.qmpack';fixture(p)
        with closing(sqlite3.connect(p)) as db,db:
            db.execute('INSERT INTO manifest VALUES(?,?)',('game_patch',json.dumps('2.4.2.1')))
            db.execute("UPDATE qm_reference_manifest SET value=? WHERE key='reference_revision'",(json.dumps('2026-12-02.1'),))
        data=p.read_bytes();e=self.entry('module:unused',data)
        asset='quartermaster-2.4.2.1-2026-12-02.1.qmpack'
        e.update(version='2.4.2.1',asset=asset,url=u.RELEASE+e['release']+'/'+asset,reference_revision='2026-12-02.1',distribution_approved=True)
        token=self.prep('database',data,e);tx=u.transaction(self.root,token);plan=u.plan_read(tx)
        u.replace_side(self.root,tx,plan,'new')
        from src.core.qmpack import Catalogue
        cat=Catalogue(self.root);self.assertEqual(cat.load()['revision'],'2026-12-02.1')
        u.replace_side(self.root,tx,plan,'old');self.assertFalse(cat.pointer.exists())
        with self.assertRaises(ValueError):self.manifest('database',e|{'distribution_approved':False})

    def test_download_revalidation_and_retained_runner(self):
        e=self.entry('desktop',b'MZnew')
        with patch.object(u,'game_closed',return_value=True),patch.object(u,'download',side_effect=lambda entry,dest,c:dest.write_bytes(b'MZbad')):
            with self.assertRaises(ValueError):u.prepare(self.root,self.b,self.manifest('desktop',e),['desktop'],self.cancel)
        token=self.prep('desktop',b'MZnew')
        tx=u.transaction(self.root,token);u.verify(tx/'runner.exe',u.read_json(tx/'runner.json'))
        self.assertEqual((tx/'runner.exe').read_bytes(),b'MZold')
    def test_staging_cleanup_keeps_rollback_and_unfinished(self):
        from PySide6.QtCore import QLockFile
        prior=self.prep('desktop',b'MZfirst');old=u.transaction(self.root,prior);u.set_phase(old,'committed')
        u.save_json(old/'plan.json',{'old_test_plan':True})
        keep=self.prep('desktop',b'MZnew');latest=u.transaction(self.root,keep);u.set_phase(latest,'committed')
        pending=self.prep('desktop',b'MZpending');unfinished=u.transaction(self.root,pending)
        unknown=latest.parent/'unknown';unknown.mkdir()
        u.save_json(self.root/'updates'/'previous.json',{'token':keep})
        u.save_json(self.root/'updates'/'active.json',{'token':pending})
        self.assertIsNone(u.cleanup_staging(self.root,self.cancel));self.assertTrue(old.exists())
        u.clear_active(self.root)
        guard=QLockFile(str(self.root/'updates'/'.update.lock'));self.assertTrue(guard.tryLock(0))
        try:self.assertIsNone(u.cleanup_staging(self.root,self.cancel))
        finally:guard.unlock()
        n,size,deferred=u.cleanup_staging(self.root,self.cancel)
        self.assertEqual(n,1);self.assertGreater(size,0);self.assertFalse(old.exists())
        self.assertTrue(latest.exists());self.assertTrue(unfinished.exists());self.assertTrue(unknown.exists())
        u.verify_side(latest,u.plan_read(latest),'old')
        self.assertEqual(u.cleanup_staging(self.root,self.cancel)[0],0)
    def test_cleanup_requires_valid_rollback(self):
        old=self.prep('desktop',b'MZfirst');u.set_phase(u.transaction(self.root,old),'committed')
        latest=self.prep('desktop',b'MZnew');tx=u.transaction(self.root,latest);u.set_phase(tx,'committed')
        u.save_json(self.root/'updates'/'previous.json',{'token':latest})
        (tx/'old'/u.EXE).write_bytes(b'broken')
        with self.assertRaises(ValueError):u.cleanup_staging(self.root,self.cancel)
        self.assertTrue(u.transaction(self.root,old).exists())
    def test_module_hold_rejects_batch(self):
        raw=make_package('testmod','Test','def register(ctx): return {}',release='0.1.1')
        m=self.manifest('module:testmod',self.entry('module:testmod',raw))
        with self.assertRaises(ValueError):u.prepare(self.root,self.b,m,['module:testmod'],self.cancel,{'module:testmod'})
