"""Incremental maintenance uses synthetic game archives and packs only."""
import gzip,json,sqlite3,tempfile,threading,unittest,zipfile,struct
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from src.core.foundation import Paths
from src.core.qmpack import Catalogue,canonical,digest,file_hash
from src.core.reference_maintenance import ReferenceMaintenance,SECTION,INDEX
from src.core.definition_xml import decode
from test_database import fixture

A='scripts/item_defs/vehicles/usa/TestTank.xml'
B='scripts/arena_defs/test_map.xml'
C='scripts/item_defs/vehicles/usa/NewTank.xml'
OLD=b'<root><speed>40</speed></root>'
NEW=b'<root><speed>45</speed></root>'
MAP=b'<root><map>test</map></root>'

class Log:
    def normal(self,*a,**k):pass
    def error(self,*a,**k):pass

class ReferenceTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        self.root=Paths(Path(td.name)/'portable').prepare().root
        self.game=Path(td.name)/'game';self.game.mkdir()
        (self.game/'WorldOfTanks.exe').write_bytes(b'fixture')
        (self.game/'version.xml').write_text('<root><version>2.4.2.1</version></root>')
        self.packages=self.game/'res'/'packages';self.packages.mkdir(parents=True)
        self.put('scripts.pkg',{A:OLD});self.put('maps.pkg',{B:MAP})
        p=self.root/'base.qmpack';fixture(p)
        cols=['id','member','sha256','status'];rows=[[1,'scripts.pkg/'+A,digest(OLD),'plain_xml'],[2,'maps.pkg/'+B,digest(MAP),'plain_xml']]
        raw=canonical(rows);h=digest(raw)
        with closing(sqlite3.connect(p)) as c,c:
            c.execute('INSERT INTO sections VALUES(?,?,?,?,?,?)',(2,'file_sources',json.dumps(cols),'["id"]',len(rows),h))
            c.execute('INSERT INTO blocks VALUES(?,?,?,?,?,?,?,?,?,?,?)',(2,2,0,1,2,2,'rows',len(raw),h,h,gzip.compress(raw)))
        # Match the actual catalogue's six protection triggers and uniqueness constraints.
        with closing(sqlite3.connect(p)) as c,c:
            c.execute('CREATE UNIQUE INDEX fixture_section_name ON sections(name)')
            c.execute('CREATE UNIQUE INDEX fixture_source_ordinal ON blocks(section,ordinal)')
            c.execute('CREATE UNIQUE INDEX fixture_retrieval_ordinal ON retrieval_blocks(name,ordinal)')
            for table in ('qm_reference_rules','qm_reference_manifest'):
                for operation in ('INSERT','UPDATE','DELETE'):
                    c.execute(f"CREATE TRIGGER protect_{table}_{operation.lower()} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'reference rules require reviewed versioned replacement'); END")
        self.cat=Catalogue(self.root);self.cat.install(p);self.original=self.cat.sha;self.original_path=self.cat.pack.path
        self.m=ReferenceMaintenance(self.cat,Log());self.cancel=threading.Event()
    def put(self,name,members):
        p=self.packages/name
        # Atomic replace changes file identity even on a fast fixture.
        with zipfile.ZipFile(p.with_suffix('.tmp'),'w') as z:
            for n,raw in members.items():z.writestr(n,raw)
        p.with_suffix('.tmp').replace(p)
    def check(self,closed=lambda:True):
        return self.m.check(str(self.game),self.cancel,closed=closed)
    def test_initial_match_and_no_rescan(self):
        first=self.check();self.assertEqual(first['pending'],0);self.assertEqual(first['hashed'],2)
        self.assertEqual(self.cat.sha,self.original)
        second=self.check();self.assertEqual(second['status'],'No source changes')
        self.assertEqual((second['hashed'],second['decoded'],second['changed']),(0,0,0))
        self.assertEqual(len(second['history']),1)
    def test_changed_only_and_preserves_previous(self):
        self.check();self.put('scripts.pkg',{A:NEW,C:OLD})
        r=self.check();self.assertEqual((r['hashed'],r['decoded'],r['changed'],r['pending']),(2,2,2,2))
        self.assertNotEqual(self.cat.sha,self.original);self.assertEqual(file_hash(self.original_path),self.original)
        self.assertEqual(self.cat.pack.rule('rule')['value'],{'example':True})
        records=self.cat.pack.lookup(INDEX,['scripts.pkg/'+A])
        self.assertEqual(records[0]['sha256'],digest(NEW))
        self.assertEqual(records[0]['status'],'changed')
        self.assertEqual(json.loads(''.join(x['definition_json_part'] for x in records))['children'][0]['value'],'45')
        self.assertEqual(self.cat.pack.source_rows(SECTION,'scripts.pkg/'+A),records)
        self.assertEqual(self.cat.pack.lookup(INDEX,['scripts.pkg/'+C])[0]['status'],'added')
        self.assertEqual(self.cat.pack.source_rows('source',1),[{'id':1,'value':'first'}])
        self.assertIn('pending reconciliation',self.cat.status()['quality'])
        self.assertEqual(self.check()['hashed'],0)
        # Revert to the historic source. No fabricated deletion of prior facts.
        self.put('scripts.pkg',{A:OLD});r=self.check();self.assertEqual(r['pending'],0)
        self.assertEqual(self.cat.pack.lookup(INDEX,['scripts.pkg/'+A]),[])
        self.assertEqual(self.cat.pack.lookup(INDEX,['scripts.pkg/'+C]),[])
        self.cat.pack.validate()
    def test_removal_and_patch_detection(self):
        self.check();(self.packages/'maps.pkg').unlink()
        (self.game/'version.xml').write_text('<root><version>2.4.2.2</version></root>')
        r=self.check();self.assertEqual(r['game_patch'],'2.4.2.2')
        self.assertEqual(r['pending'],1);self.assertEqual(r['affected'],['maps'])
        x=self.cat.pack.lookup(INDEX,['maps.pkg/'+B])[0]
        self.assertEqual(x['status'],'removed');self.assertEqual(x['sha256'],'')
    def test_failure_and_defer_preserve_pointer(self):
        self.check();old=self.cat.pointer.read_bytes();state=self.m.path.read_bytes()
        self.put('scripts.pkg',{A:b'<root>'})
        self.assertIn('incomplete',self.check()['status'])
        self.assertEqual(self.cat.pointer.read_bytes(),old);self.assertEqual(self.m.path.read_bytes(),state)
        self.put('scripts.pkg',{A:NEW})
        self.assertIn('Deferred',self.check(closed=lambda:False)['status'])
        self.assertEqual(self.cat.pointer.read_bytes(),old)
        self.cancel.set();self.assertIn('Deferred',self.check()['status']);self.cancel.clear()
        with patch('src.core.reference_maintenance.write_overlay',side_effect=OSError('disk full')):
            self.assertIn('incomplete',self.check()['status'])
        self.assertEqual(self.cat.pointer.read_bytes(),old);self.assertEqual(self.m.path.read_bytes(),state)
        self.assertEqual(self.check()['pending'],1)
    def test_activation_fence(self):
        self.check();self.put('scripts.pkg',{A:NEW});old=self.cat.pointer.read_bytes()
        install=self.cat.install
        def race(path,cancel,before_activate=None):
            self.put('scripts.pkg',{A:OLD})
            return install(path,cancel,before_activate=before_activate)
        with patch.object(self.cat,'install',side_effect=race):
            self.assertIn('Deferred',self.check()['status'])
        self.assertEqual(self.cat.pointer.read_bytes(),old)
    def test_large_valid_overlay_above_original_cap(self):
        # 70 MiB expanded definition data, beyond the exact live failure.
        members={A:NEW}
        payload=b'<root><value>'+b'x'*(1024*1024)+b'</value></root>'
        members.update({f'scripts/item_defs/vehicles/usa/Large{i:03d}.xml':payload for i in range(70)})
        p=self.packages/'scripts.pkg'
        with zipfile.ZipFile(p,'w',compression=zipfile.ZIP_DEFLATED) as z:
            for n,raw in members.items():z.writestr(n,raw)
        r=self.check()
        self.assertEqual(r['pending'],71);self.assertEqual(r['decoded'],71)
        self.assertEqual(self.check()['hashed'],0)
        with closing(sqlite3.connect(self.cat.pack.path)) as c:
            self.assertGreater(c.execute('SELECT sum(raw_bytes) FROM blocks WHERE section=(SELECT id FROM sections WHERE name=?)',(SECTION,)).fetchone()[0],64*1024*1024)
        self.assertEqual(file_hash(self.original_path),self.original)
        self.assertFalse(self.m.stage.exists())
    def test_resume_decoded_files(self):
        self.put('scripts.pkg',{A:NEW,C:OLD})
        from src.core import reference_maintenance as rm
        original=rm.xml_decode;calls=[]
        def stop(raw):
            calls.append(raw)
            if len(calls)==2:raise rm.Deferred('Test interruption')
            return original(raw)
        with patch.object(rm,'xml_decode',side_effect=stop):
            self.assertIn('Deferred',self.check()['status'])
        self.assertEqual(self.cat.sha,self.original)
        with closing(sqlite3.connect(self.m.stage)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM done').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM sources').fetchone()[0],2)
        with patch.object(rm,'xml_decode',wraps=original) as dec,patch.object(rm,'fingerprint',side_effect=AssertionError('Repeated hash')):
            r=self.check();self.assertEqual(r['pending'],2);self.assertEqual(dec.call_count,1)
        self.assertFalse(self.m.stage.exists())
    def test_resume_invalidated_on_source_change(self):
        self.put('scripts.pkg',{A:NEW,C:OLD})
        from src.core import reference_maintenance as rm
        with patch.object(rm,'xml_decode',side_effect=rm.Deferred('Test interruption')):
            self.assertIn('Deferred',self.check()['status'])
        self.put('scripts.pkg',{A:OLD})
        r=self.check();self.assertEqual(r['pending'],0);self.assertEqual(self.cat.sha,self.original)
    def test_disk_space_failure_retains_catalogue(self):
        self.put('scripts.pkg',{A:NEW})
        with patch('src.core.reference_maintenance.disk_room',side_effect=OSError('disk full')):
            self.assertIn('incomplete',self.check()['status'])
        self.assertEqual(self.cat.sha,self.original)
    def test_real_protection_rules_preserved_and_enforced(self):
        self.put('scripts.pkg',{A:NEW})
        with closing(sqlite3.connect(self.original_path)) as c:
            before=c.execute("SELECT name,tbl_name,sql FROM sqlite_schema WHERE type='trigger' ORDER BY name").fetchall()
        self.assertEqual(len(before),6);self.assertEqual(self.check()['pending'],1)
        with closing(sqlite3.connect(self.cat.pack.path)) as c:
            self.assertEqual(c.execute("SELECT name,tbl_name,sql FROM sqlite_schema WHERE type='trigger' ORDER BY name").fetchall(),before)
            for table in ('qm_reference_rules','qm_reference_manifest'):
                with self.assertRaises(sqlite3.IntegrityError):c.execute('DELETE FROM '+table)
        self.assertEqual(self.cat.pack.rule('rule')['value'],{'example':True})
    def test_unexpected_trigger_blocks_activation(self):
        from src.core.reference_maintenance import write_overlay,Gate
        import shutil
        candidate=self.root/'unexpected.qmpack';shutil.copy2(self.original_path,candidate)
        with closing(sqlite3.connect(candidate)) as c,c:
            c.execute('CREATE TRIGGER unrelated AFTER INSERT ON blocks BEGIN SELECT 1; END')
        with self.assertRaises(ValueError):write_overlay(candidate,[],{},Gate(self.cancel,lambda:True,lambda:True))
        self.assertEqual(self.cat.sha,self.original)
    def test_packed_decoder(self):
        # One string own value, no child names or children.
        raw=b'\x45\x4e\xa1\x62\x00\x00'+struct.pack('<HI',0,(1<<28)|3)+b'abc'
        fmt,node=decode(raw);self.assertEqual(fmt,'packed_xml');self.assertEqual(node['value'],'abc')
        with self.assertRaises(ValueError):decode(b'<!DOCTYPE root [<!ENTITY a "x">]><root>&a;</root>')
