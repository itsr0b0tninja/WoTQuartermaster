import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from src.core.foundation import Paths,Settings,Tasks,Events,FOLDERS,game_candidate
from src.core.diagnostics import Diagnostics,clean
from src.core.health import Health

class Foundations(unittest.TestCase):
    def setUp(self): self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.root=Path(self.tmp.name)
    def tearDown(self):pass
    def log(self,**kw):
        l=Diagnostics(self.root/'logs',**kw);self.addCleanup(l.close);return l
    def test_fresh_and_move(self):
        p=Paths(self.root/'alpha').prepare(); self.assertTrue(all((p.root/n).is_dir() for n in FOLDERS));self.assertTrue((p.root/'settings.ini').exists());s=Settings(p.root);self.assertEqual(s.values['log_mode'],'Debug');s.update(always_on_top='yes');q=p.root.rename(self.root/'moved'); Paths(q).prepare();self.assertTrue(Settings(q).flag('always_on_top'))
    def test_legacy_untouched(self):
        (self.root/'settings.ini').write_text('[Desktop]\nplaystyle=Hybrid Scout\n');original=(self.root/'settings.ini').read_bytes();self.assertRaises(ValueError,Paths(self.root).prepare);self.assertEqual((self.root/'settings.ini').read_bytes(),original);self.assertFalse((self.root/'.quartermaster-alpha').exists())
    def test_invalid_settings(self):
        (self.root/'settings.ini').write_text('[Application]\nlog_mode=bad\nalways_on_top=maybe\n');s=Settings(self.root);self.assertEqual(s.values['log_mode'],'Debug');self.assertEqual(len(s.warnings),2);self.assertRaises(ValueError,s.update,log_mode='bad');self.assertEqual(s.values['log_mode'],'Debug')
    def test_game_detection(self):
        self.assertIsNone(game_candidate(self.root));(self.root/'WorldOfTanks.exe').touch();(self.root/'version.xml').touch();self.assertTrue(game_candidate(self.root).samefile(self.root))
    def test_mode_filters(self):
        l=self.log();l.normal('Core','N','normal');l.debug('Core','D','debug');l.trace('Core','T','trace');l.error('Core','E','error');self.assertEqual([x['event'] for x in l.records()],['N','D','E']);l.set_mode('Error');l.normal('Core','N2','normal');l.error('Core','E2','error');self.assertNotIn('N2',[x['event'] for x in l.records()]);l.set_mode('Trace',.02);l.trace('Core','T2','trace');time.sleep(.03);l.expire_trace();self.assertEqual(l.mode,'Error');self.assertIn('T2',[x['event'] for x in l.records()])
    def test_rotation_and_retention(self):
        l=self.log(max_bytes=850,total_bytes=2550);[l.debug('Core','ENTRY',str(i)+' x'*40) for i in range(40)];self.assertTrue(l.close());files=list((l.root/'archive').glob('*.log'))+[l.path];self.assertGreater(len(files),1);self.assertLessEqual(sum(p.stat().st_size for p in files),2550);self.assertTrue(all(p.stat().st_size<=850 for p in files));self.assertTrue(l.read_history())
    def test_sanitise_and_report(self):
        l=self.log();l.error('Core','ERROR',r'password=QM-test-secret-7Z9 C:\Users\Example\secret.txt');l.debug('Core','DEBUG','test',context={'account_alias':'Account A','player_name':'private'});report=l.report();self.assertNotIn('QM-test-secret-7Z9',report);self.assertIn('password=[redacted]',report);self.assertNotIn('Example',report);self.assertNotIn('private',report);p=l.problem('example marker');self.assertIn('PROBLEM_MARKER',p.read_text());self.assertNotIn('token123',clean('Authorization: Bearer token123'))
    def test_exception_and_crash(self):
        l=self.log();
        try:raise RuntimeError('sample crash')
        except RuntimeError as e:l.crash(e)
        self.assertTrue(l.records()[-1]['fatal']);self.assertIn('RuntimeError',l.records()[-1]['exception']);self.assertEqual(len(list((l.root/'crashes').glob('*.txt'))),1)
    def test_concurrent_logging(self):
        l=self.log();ts=[threading.Thread(target=lambda:[l.debug('Tasks','ENTRY','test') for _ in range(100)]) for i in range(4)];[t.start() for t in ts];[t.join() for t in ts];self.assertTrue(l.close());self.assertEqual(len([json.loads(x) for x in l.path.read_text().splitlines()]),400)
    def test_disk_failure(self):
        l=self.log();l.path.mkdir();l.error('Core','FAIL','sample');l.close();self.assertGreater(l.failures,0)
    def test_queue_saturation(self):
        l=self.log(capacity=1);original=l._append;blocked=threading.Event();release=threading.Event()
        def slow(records):blocked.set();release.wait(2);original(records)
        l._append=slow;l.debug('Core','START','start');self.assertTrue(blocked.wait(1));l.debug('Core','QUEUED','queued');l.error('Core','IMPORTANT','error');release.set();l.close();self.assertGreater(l.dropped,0);self.assertIn('IMPORTANT',l.path.read_text())
    def test_task_fault_and_health(self):
        l=self.log();t=Tasks(l);self.addCleanup(t.close);f=t.submit('bad',lambda c:1/0);self.assertRaises(ZeroDivisionError,f.result,2);self.assertEqual(t.submit('ok',lambda c:42).result(2),42);h=Health(l,t);self.assertIsNotNone(h.sample()['ram_mib']);self.assertTrue(t.close());self.assertTrue(any(r['event']=='TASK_FAILED' for r in l.records()))
    def test_cancel_and_dedup(self):
        l=self.log();t=Tasks(l,workers=1);self.addCleanup(t.close);started=threading.Event()
        def job(c):started.set();c.wait(2);return c.is_set()
        f=t.submit('x',job);self.assertTrue(started.wait(1));self.assertIs(f,t.submit('x',job));t.cancel('x');self.assertTrue(f.result(2));self.assertTrue(t.close())
    def test_queued_cancellation_callback(self):
        l=self.log(); t=Tasks(l,workers=1); self.addCleanup(t.close); started=threading.Event(); release=threading.Event()
        def busy(c):started.set();release.wait(2)
        t.submit('busy',busy); self.assertTrue(started.wait(1)); f=t.submit('queued',lambda c:1); called=threading.Event(); f.add_done_callback(lambda _: (t.active(),called.set())); th=threading.Thread(target=lambda:t.cancel('queued'),daemon=True); th.start(); th.join(1); self.assertFalse(th.is_alive()); self.assertTrue(called.is_set()); release.set();self.assertTrue(t.close())
    def test_events(self):
        l=self.log();e=Events(l);seen=[];e.subscribe('x',lambda v:1/0);e.subscribe('x',seen.append);e.emit('x',7);self.assertEqual(seen,[7]);self.assertEqual(l.records()[-1]['event'],'EVENT_CALLBACK_FAILED')

    def test_history_filters_across_sessions(self):
        l=self.log(max_bytes=900,total_bytes=18000); first=l.session
        for i in range(12):l.debug('Core','FIRST',f'first {i}')
        self.assertTrue(l.close()); second=self.log(max_bytes=900,total_bytes=18000);second.error('UI','SECOND','different session');self.assertTrue(second.close())
        self.assertEqual(len(second.read_history(session=first,level='Debug',component='Core',query='first')),12)
        self.assertEqual([r['event'] for r in second.read_history(session=second.session,level='Error')],['SECOND'])
        self.assertEqual(second.read_history(start='9999-01-01'),[])
        self.assertEqual(len(second.read_history(limit=2)),2)
        cancel=threading.Event();cancel.set();self.assertEqual(second.read_history(cancel=cancel),[])
    def test_clear_routine_preserves_reports_and_new_events(self):
        l=self.log(max_bytes=900,total_bytes=18000)
        for i in range(10):l.debug('Core','OLD',f'old {i}')
        report=l.problem('retain report'); crash=l.root/'crashes'/'keep.txt';crash.write_text('keep')
        other=l.root/'archive'/'unrelated.log';other.write_text('keep')
        future=l.clear_routine();l.debug('Core','NEW','after clear');self.assertTrue(future.result(3));self.assertTrue(l.close())
        self.assertEqual([r['event'] for r in l.read_history()],['LOGS_CLEARED','NEW'])
        self.assertTrue(report.exists());self.assertTrue(crash.exists());self.assertTrue(other.exists())
    def test_structured_secret_and_historical_report_redaction(self):
        l=self.log();r={'level':'Debug','message':'{"access_token":"hidden123", "player_name":"NamedPlayer"} contact test@example.org','context':{'player_name':'PrivateName','account_alias':'Account A'},'exception':r'Authorization: Bearer bearerSecret C:\Users\Alice\file.txt'}
        report=l.report([r]);self.assertIn('Account A',report)
        for secret in ('hidden123','NamedPlayer','test@example.org','PrivateName','bearerSecret','Alice'):self.assertNotIn(secret,report)
    def test_malformed_history(self):
        l=self.log();l.close();l.path.write_text('not json\n'+json.dumps({'level':'Debug','message':'valid'})+'\n'+('x'*300000)+'\n');self.assertEqual(len(l.read_history()),1)

if __name__=='__main__':unittest.main()
