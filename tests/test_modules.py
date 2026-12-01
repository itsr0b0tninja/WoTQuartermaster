"""Isolated package, trust, graph and lifecycle regressions. No real player data."""
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from src.core.foundation import Paths, Settings, Tasks, Events
from src.core.diagnostics import Diagnostics
from src.core.modules import (EXAMPLE, Package, ModuleStore, Runtime, ModuleUnavailable, make_package, MAX_BYTES)

SIMPLE='def register(ctx): return {}\n'

class Modules(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Paths(Path(t.name)/'alpha').prepare().root
        self.log=Diagnostics(self.root/'logs');self.addCleanup(self.log.close)
        self.tasks=Tasks(self.log);self.addCleanup(self.tasks.close);self.events=Events(self.log)
        self.store=ModuleStore(self.root)
    def install(self,mid,source=SIMPLE,**kw):
        raw=make_package(mid,mid,source,**kw)
        return self.store.install(raw,approved_digest=hashlib.sha256(raw).hexdigest(),allow_third_party=True)
    def runtime(self,**kw):
        rt=Runtime(ModuleStore(self.root),self.log,self.tasks,self.events,**kw).load();self.addCleanup(rt.shutdown);return rt
    def test_example_and_service(self):
        p=Package.parse(EXAMPLE);self.store.install(EXAMPLE,approved_digest=p.digest)
        rt=self.runtime();self.assertEqual(rt.status,{'example':'Loaded'});self.assertEqual(rt.call('example','example_value'),42)
        self.assertIn('Example module',rt.pages);self.events.emit('settings_changed');self.assertIn('EXAMPLE_EVENT',[r['event'] for r in self.log.records()])
        rt.shutdown();self.assertNotIn('settings_changed',self.events.handlers);self.assertIn('EXAMPLE_STOP',[r['event'] for r in self.log.records()])
    def test_third_party_gate_and_exact_approval(self):
        raw=make_package('custom','Custom',SIMPLE);digest=hashlib.sha256(raw).hexdigest()
        self.assertRaises(ValueError,self.store.install,raw,approved_digest=digest)
        self.assertRaises(ValueError,self.store.install,raw,approved_digest='0'*64,allow_third_party=True)
        self.store.install(raw,approved_digest=digest,allow_third_party=True)
        self.assertEqual(self.runtime().status['custom'],'Third-party blocked')
        self.assertEqual(self.runtime(allow_third_party=True).status['custom'],'Loaded')
    def test_validation_format_api_size_hash_version(self):
        for changes in ({'format':'legacy'},{'api':True},{'source_sha256':'0'*64},{'min_core':'8.0.0','max_core':'9.0.0'},{'id':'../unsafe'},{'dependencies':{'bad':'nope'}}):
            d=json.loads(EXAMPLE);d.update(changes)
            with self.subTest(changes=changes):self.assertRaises(ValueError,Package.parse,json.dumps(d).encode())
        self.assertRaises(ValueError,Package.parse,b'x'*(MAX_BYTES+1));self.assertRaises(ValueError,Package.parse,b'{"api":1,"api":2}')
    def test_changed_package_rejected_before_execution(self):
        p=self.install('custom');path=self.store.path(p.digest);path.write_bytes(path.read_bytes()+b' ')
        rt=self.runtime(allow_third_party=True);self.assertTrue(rt.status['custom'].startswith('Invalid package'));self.assertFalse(rt.loaded)
    def test_repair_empty_and_oversized_package(self):
        p=Package.parse(EXAMPLE);self.store.install(EXAMPLE,approved_digest=p.digest)
        for bad in (b'',b'x'*(MAX_BYTES+1)):
            self.store.path(p.digest).write_bytes(bad)
            self.store.install(EXAMPLE,approved_digest=p.digest)
            self.assertEqual(self.store.read('example',self.store.entries['example']).raw,EXAMPLE)
    def test_no_unregistered_execution(self):
        (self.root/'modules'/'rogue.qmodule').write_bytes(make_package('rogue','Rogue','raise AssertionError("must not execute")'))
        rt=self.runtime(allow_third_party=True);self.assertFalse(rt.loaded);self.assertTrue((self.root/'modules'/'rogue.qmodule').exists())
    def test_reserved_official_identity(self):
        self.assertRaises(ValueError,self.install,'example')
    def test_independent_replace_disable_remove(self):
        a=self.install('a','def register(ctx): return dict(services={"a_value":lambda:1})');self.install('b')
        rt=Runtime(self.store,self.log,self.tasks,self.events,allow_third_party=True).load();self.addCleanup(rt.shutdown);self.assertEqual(rt.call('a','a_value'),1)
        before_b=self.store.entries['b'].copy()
        self.install('a','def register(ctx): return dict(services={"a_value":lambda:2})',release='0.2.0')
        self.assertEqual(self.store.entries['b'],before_b);self.assertTrue(rt.pending());self.store.enable('b',False)
        self.assertEqual(rt.call('a','a_value'),1);self.assertTrue(rt.active('b'))
        rt.shutdown();rt2=self.runtime(allow_third_party=True);self.assertEqual(rt2.call('a','a_value'),2);self.assertEqual(rt2.status['b'],'Disabled')
        record=self.root/'database'/'player.sqlite';record.write_bytes(b'preserve')
        self.store.remove('a');self.store.remove('b');rt2.shutdown();rt3=self.runtime(allow_third_party=True)
        self.assertFalse(rt3.loaded);self.assertEqual(record.read_bytes(),b'preserve');self.assertFalse(self.store.path(a.digest).exists())
    def test_live_desired_index_staged(self):
        rt=Runtime(self.store,self.log,self.tasks,self.events,allow_third_party=True).load();self.addCleanup(rt.shutdown)
        self.install('a');self.assertTrue(rt.pending());self.assertFalse(rt.loaded)
    def test_dependency_order_and_service(self):
        self.install('z','def register(ctx): return dict(services={"answer":lambda:42})')
        self.install('a','def register(ctx): return dict(services={"result":lambda:ctx.service("answer")+1})',dependencies={'z':'0.1.0'})
        rt=self.runtime(allow_third_party=True);self.assertEqual(rt.order,['z','a']);self.assertEqual(rt.call('a','result'),43);self.assertRaises(ModuleUnavailable,rt.call,'z','result')
    def test_missing_version_and_cyclic_dependencies(self):
        self.install('a',dependencies={'b':'0.1.0'});self.install('b',dependencies={'a':'0.1.0'});self.install('c',dependencies={'missing':'0.1.0'});self.install('d');self.install('e',dependencies={'d':'9.0.0'});self.install('f',dependencies={'f':'0.1.0'})
        rt=self.runtime(allow_third_party=True);self.assertEqual(set(rt.loaded),{'d'});self.assertIn('cyclic',rt.status['a']);self.assertIn('cyclic',rt.status['f']);self.assertIn('missing',rt.status['c']);self.assertIn('d',rt.status['e'])
    def test_registration_collision_transaction(self):
        self.install('a','def register(ctx): return dict(services={"same":lambda:1})')
        self.install('b','def register(ctx): return dict(services={"same":lambda:2,"orphan":lambda:9})')
        self.install('c','def register(ctx): return dict(pages={"overview":lambda:None})')
        rt=self.runtime(allow_third_party=True);self.assertEqual(set(rt.loaded),{'a'});self.assertNotIn('orphan',rt.services);self.assertNotIn('overview',rt.pages)
    def test_planned_page_owner(self):
        self.install('garage','def register(ctx): return dict(pages={"Garage":lambda:None})')
        self.install('other','def register(ctx): return dict(pages={"Crew":lambda:None})')
        rt=self.runtime(allow_third_party=True);self.assertEqual(rt.pages['Garage'][0],'garage');self.assertNotIn('Crew',rt.pages)
    def test_callback_fault_cascade(self):
        self.install('a','def register(ctx): return dict(events={"settings_changed":lambda v:1/0})')
        self.install('b',dependencies={'a':'0.1.0'});self.install('c');rt=self.runtime(allow_third_party=True)
        self.events.emit('settings_changed');self.assertFalse(rt.active('a'));self.assertFalse(rt.active('b'));self.assertTrue(rt.active('c'));self.assertIn('MODULE_FAULT',[r['event'] for r in self.log.records()])
    def test_task_failure_and_shutdown(self):
        self.install('a','def register(ctx): return dict(services={"job":lambda:ctx.task("bad",lambda cancel:1/0)})');self.install('b',dependencies={'a':'0.1.0'})
        rt=self.runtime(allow_third_party=True);f=rt.call('a','job');self.assertRaises(RuntimeError,f.result,2);self.assertFalse(rt.active('a'));self.assertFalse(rt.active('b'));rt.begin_shutdown();self.assertTrue(self.tasks.close());self.assertTrue(rt.shutdown())
    def test_start_and_stop_faults(self):
        self.install('a','def register(ctx): return dict(start=lambda:1/0)');self.install('b',dependencies={'a':'0.1.0'});self.install('c','def register(ctx): return dict(stop=lambda:1/0)')
        rt=self.runtime(allow_third_party=True);self.assertFalse(rt.active('a'));self.assertFalse(rt.active('b'));self.assertTrue(rt.active('c'));self.assertFalse(rt.shutdown())
    def test_safe_mode(self):
        self.install('a');rt=self.runtime(allow_third_party=True,safe=True);self.assertEqual(rt.status['a'],'Safe mode');self.assertFalse(rt.loaded)
        self.assertTrue(self.runtime(allow_third_party=True).active('a'))
    def test_corrupt_index_preserved(self):
        self.store.index.write_text('invalid JSON');rt=self.runtime();self.assertTrue(rt.store.error);self.assertFalse(rt.loaded);self.assertEqual(self.store.index.read_text(),'invalid JSON')
        self.assertRaises(ValueError,rt.store.install,EXAMPLE,approved_digest=Package.parse(EXAMPLE).digest)
    def test_component_logging_override_and_version(self):
        self.log.set_component_mode('Module:a','Trace',seconds=.03);self.log.trace('Module:a','T','one',component_version='0.1.0');self.log.trace('Module:b','T','two');time.sleep(.04);self.log.trace('Module:a','T','three')
        entries=[r for r in self.log.records() if r['event']=='T'];self.assertEqual(len(entries),1);self.assertEqual(entries[0]['component_version'],'0.1.0');self.assertEqual(self.log.component_mode('Module:a'),'Debug');self.assertEqual(self.log.mode,'Debug')
    def test_atomic_index_failure(self):
        from unittest.mock import patch
        p=self.install('a');old=self.store.index.read_bytes()
        with patch('src.core.modules.atomic_text',side_effect=OSError('disk full')):
            self.assertRaises(OSError,self.store.enable,'a',False)
        self.assertEqual(self.store.index.read_bytes(),old);self.assertTrue(self.store.entries['a']['enabled'])
    def test_guarded_callback(self):
        self.install('a','def register(ctx): return dict(services={"callback":lambda:ctx.guard(lambda:1/0)})')
        rt=self.runtime(allow_third_party=True);cb=rt.call('a','callback');self.assertIsNone(cb());self.assertFalse(rt.active('a'));self.assertIsNone(cb())
    def test_crlf_exact_package_bytes(self):
        raw=make_package('a','A',SIMPLE).replace(b'\n',b'\r\n');p=self.store.install(raw,approved_digest=hashlib.sha256(raw).hexdigest(),allow_third_party=True);self.assertEqual(self.store.path(p.digest).read_bytes(),raw)
    def test_debug_success_lifecycle(self):
        p=Package.parse(EXAMPLE);self.store.install(EXAMPLE,approved_digest=p.digest);rt=self.runtime();self.events.emit('settings_changed');rt.shutdown();self.assertTrue(self.log.close());records=[json.loads(line) for line in self.log.path.read_text().splitlines()]
        self.assertFalse([r for r in records if r['level']=='Error']);self.assertIn('MODULE_LOADED',[r['event'] for r in records]);self.assertIn('MODULE_STOPPED',[r['event'] for r in records]);self.assertTrue(all(r.get('component_version')=='0.1.0' for r in records if r['component']=='Module:example'))

if __name__=='__main__':unittest.main()
