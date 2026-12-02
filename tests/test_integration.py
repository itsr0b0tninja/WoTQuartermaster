"""Foundation integration regressions using isolated synthetic data."""
import json, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch
from src.core.foundation import Paths, Settings, Tasks, Events, VERSION
from src.core.diagnostics import Diagnostics
from src.core.health import Health
from src.core.database import PlayerDB
from src.core.backups import Backups, apply_pending
from src.core.modules import Runtime, ModuleStore, Package, EXAMPLE
from src.core import updater as u
from src.core.qmpack import Catalogue
from test_database import fixture

class Integration(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root=Paths(Path(t.name)/'portable').prepare().root
        self.log=Diagnostics(self.root/'logs'); self.addCleanup(self.log.close)
        self.tasks=Tasks(self.log,workers=1); self.addCleanup(self.tasks.close)

    def test_startup_timing_and_real_delay(self):
        with patch('src.core.health.time.monotonic',return_value=10):
            health=Health(self.log,self.tasks)
        with patch('src.core.health.time.monotonic',return_value=15):
            health.start_monitor()
        with patch('src.core.health.time.monotonic',return_value=15.1):
            health.tick()
        self.assertAlmostEqual(health.delay,0,places=5)
        with patch('src.core.health.time.monotonic',return_value=15.5):
            health.tick()
        self.assertAlmostEqual(health.delay,300,places=5)
        self.assertIn('UI_DELAY',[r['event'] for r in self.log.records()])

    def test_immediate_repeat_job_uses_new_future(self):
        release=threading.Event(); submitted=threading.Event(); results=[]
        first=self.tasks.submit('same',lambda c:(release.wait(2),1)[1])
        def again(_):
            results.append(self.tasks.submit('same',lambda c:2))
            submitted.set()
        first.add_done_callback(again); release.set()
        self.assertEqual(first.result(2),1); self.assertTrue(submitted.wait(2))
        self.assertIsNot(results[0],first); self.assertEqual(results[0].result(2),2)

    def test_effective_logging_isolation_and_expiry(self):
        self.log.set_component_mode('Module:example','Normal')
        self.log.debug('Module:example','SUPPRESSED','test')
        self.log.debug('Core','CORE_DEBUG','test')
        self.log.normal('Module:example','MODULE_NORMAL','test')
        self.log.set_component_mode('Module:example',None)
        self.log.debug('Module:example','INHERITED','test')
        codes=[r['event'] for r in self.log.records()]
        self.assertNotIn('SUPPRESSED',codes)
        for code in ('CORE_DEBUG','MODULE_NORMAL','INHERITED'):self.assertIn(code,codes)
        self.log.set_mode('Trace',seconds=0)
        self.assertEqual(self.log.component_mode('Module:example'),'Debug')

    def test_previous_full_backup_safe_recovery_and_offline_update(self):
        db=PlayerDB(self.root);a=db.activate('eu','synthetic','ci');db.add_battles(a,[('battle',{'xp':42})])
        cat=Catalogue(self.root);p=self.root/'fixture.qmpack';fixture(p);cat.install(p)
        digest=cat.sha; store=ModuleStore(self.root);pkg=Package.parse(EXAMPLE)
        store.install(EXAMPLE,approved_digest=pkg.digest)
        mgr=Backups(self.root,db,self.log,cat)
        with patch('src.core.backups.VERSION','A-v0.1.4.1'):
            archive=mgr.create('full')
        mgr.stage_restore(archive);self.assertEqual(apply_pending(self.root),'restored')
        self.assertEqual(PlayerDB(self.root).status()['battles'],1)
        reopened=Catalogue(self.root);reopened.load();self.assertEqual(reopened.sha,digest)
        settings=Settings(self.root);self.assertTrue(settings.flag('safe_modules'))
        rt=Runtime(ModuleStore(self.root),self.log,self.tasks,Events(self.log),safe=True).load()
        self.assertEqual(rt.status['example'],'Safe mode');self.assertFalse(rt.loaded);rt.shutdown()
        settings.update(safe_modules='no')
        rt=Runtime(ModuleStore(self.root),self.log,self.tasks,Events(self.log),safe=False).load()
        self.assertEqual(rt.call('example','example_value'),42);rt.shutdown()
        with patch.object(u,'open_url',side_effect=OSError('offline')):
            with self.assertRaises(OSError):u.fetch_manifest(threading.Event())
        self.assertEqual(PlayerDB(self.root).status()['battles'],1)
        self.assertIsNone(u.active_token(self.root));self.assertTrue(archive.exists())
