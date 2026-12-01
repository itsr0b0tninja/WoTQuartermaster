"""No private data or actual accounts; synthetic portable fixture only."""
import gzip,json,sqlite3,tempfile,time,unittest,threading
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from src.core.foundation import Paths
from src.core.database import PlayerDB
from src.core.qmpack import Catalogue,Pack,FORMAT,canonical,digest,key


def fixture(path):
    with closing(sqlite3.connect(path)) as c,c:
        c.executescript('''CREATE TABLE manifest(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE retrieval_manifest(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE qm_reference_manifest(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE sections(id INTEGER PRIMARY KEY,name TEXT,columns_json TEXT,sort_json TEXT,row_count INTEGER,sha256 TEXT);
CREATE TABLE retrieval_sections(name TEXT PRIMARY KEY,key_width INTEGER,columns_json TEXT,row_count INTEGER,sha256 TEXT);
CREATE TABLE blocks(id INTEGER PRIMARY KEY,section INTEGER,ordinal INTEGER,first_key,last_key,row_count INTEGER,codec TEXT,raw_bytes INTEGER,raw_sha256 TEXT,row_sha256 TEXT,payload BLOB);
CREATE TABLE retrieval_blocks(name TEXT,ordinal INTEGER,first_key TEXT,last_key TEXT,row_count INTEGER,codec TEXT,raw_bytes INTEGER,raw_sha256 TEXT,row_sha256 TEXT,payload BLOB);
CREATE TABLE qm_reference_rules(rule_key TEXT PRIMARY KEY,category TEXT,status TEXT,scope TEXT,source_json TEXT,raw_bytes INTEGER,sha256 TEXT,payload BLOB);''')
        for table,d in [('manifest',dict(format=FORMAT,source_sha256='1'*64)),('retrieval_manifest',dict(format_version=1,source_sha256='1'*64)),('qm_reference_manifest',dict(format_version=1,reference_revision='test',rule_count=1))]:
            c.executemany('INSERT INTO '+table+' VALUES(?,?)',[(k,json.dumps(v)) for k,v in d.items()])
        rows=[[1,'first'],[2,'second']];raw=canonical(rows);h=digest(raw)
        c.execute('INSERT INTO sections VALUES(1,?,?,?,?,?)',('source','["id","value"]','["id"]',2,h))
        c.execute('INSERT INTO blocks VALUES(1,1,0,1,2,2,?,?,?,?,?)',('rows',len(raw),h,h,gzip.compress(raw)))
        # A repeated key spans two blocks. Exercise c/d/s/r encodings.
        a=[['a',1,'x'],['a',2,'y']];b=[['a',3,'z'],['b',4,'z']]
        c.execute('INSERT INTO retrieval_sections VALUES(?,?,?,?,?)',('lookup',1,'["key","id","value"]',4,digest(canonical(a)+canonical(b))))
        for i,rows,encoded in [(0,a,[['c','a'],['d',[1,1]],['r',['x','y']]]),(1,b,[['s',['a','b'],[0,1]],['d',[3,1]],['c','z']])]:
            raw=canonical(encoded);c.execute('INSERT INTO retrieval_blocks VALUES(?,?,?,?,?,?,?,?,?,?)',('lookup',i,key(rows[0][:1]),key(rows[-1][:1]),2,'columns',len(raw),digest(raw),digest(canonical(rows)),gzip.compress(raw)))
        raw=canonical({'example':True});c.execute('INSERT INTO qm_reference_rules VALUES(?,?,?,?,?,?,?,?)',('rule','test','historical_candidate','test','{}',len(raw),digest(raw),gzip.compress(raw)))

class DBTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Paths(Path(t.name)/'alpha').prepare().root
        self.db=PlayerDB(self.root)
    def test_empty_and_reopen(self):
        self.assertEqual(self.db.status(True),dict(status='Verified',accounts=0,battles=0,schema=1)); self.assertIsNone(self.db.active)
        a=self.db.activate('EU','1','session1');self.db.write(a,0,[('preferences','free_xp',False,'verified')]);d=PlayerDB(self.root);a=d.activate('EU','1','session2');self.assertEqual(d.read(a,'preferences','free_xp')['value'],False)
    def test_account_isolation_and_stale(self):
        a=self.db.activate('EU','1','s');self.db.write(a,0,[('garage','tank',{'owned':True},'verified')]);b=self.db.activate('NA','1','s');self.assertIsNone(self.db.read(b,'garage','tank'));self.assertRaises(ValueError,self.db.write,a,1,[('garage','tank',{},'missing')]);a2=self.db.activate('EU','1','s');self.assertRaises(ValueError,self.db.read,a,'garage','tank');self.assertTrue(self.db.read(a2,'garage','tank')['value']['owned']);self.assertRaises(ValueError,self.db.write,a2,0,[])
    def test_duplicate_and_transaction(self):
        a=self.db.activate('EU','1','s');self.assertEqual(self.db.add_battles(a,[('1',{'xp':4})]),1);self.assertEqual(self.db.add_battles(a,[('1',{'xp':4})]),0)
        self.assertRaises(ValueError,self.db.add_battles,a,[('2',{}),('1',{'xp':5})]);self.assertEqual(self.db.status()['battles'],1)
        self.assertRaises(ValueError,self.db.write,a,1,[('crew','x',{},'verified'),('crew','x',{},'verified')]);self.assertIsNone(self.db.read(a,'crew','x'))
    def test_schema_preserved(self):
        with closing(sqlite3.connect(self.db.path)) as c,c:c.execute('PRAGMA user_version=99')
        before=self.db.path.read_bytes();d=PlayerDB(self.root);self.assertIsNotNone(d.error);self.assertEqual(d.path.read_bytes(),before)
    def test_corrupt_preserved(self):
        self.db.path.write_bytes(b'broken');d=PlayerDB(self.root);self.assertIsNotNone(d.error);self.assertEqual(d.path.read_bytes(),b'broken')
    def test_scale(self):
        start=time.monotonic()
        for i in range(5):
            a=self.db.activate('EU',str(i),'s')
            for j in range(0,10000,1000):self.db.add_battles(a,[(str(k),{'xp':k}) for k in range(j,j+1000)])
            self.assertEqual(len(self.db.battles(a,1000)),1000)
        self.assertEqual(self.db.status(True)['battles'],50000)
        a=self.db.activate('EU','0','s');self.assertEqual(self.db.battles(a,1)[0][1]['xp'],9999)
        print('Synthetic 5 accounts/50,000 battles seconds:',round(time.monotonic()-start,3))
    def test_pack_activation_and_rollback(self):
        p=self.root/'fixture.qmpack';fixture(p);cat=Catalogue(self.root);self.assertEqual(cat.install(p)['index_rows'],4);self.assertEqual([r['id'] for r in cat.pack.lookup('lookup',['a'])],[1,2,3]);self.assertEqual(cat.pack.source_rows('source',2),[{'id':2,'value':'second'}]);self.assertTrue(cat.pack.rule('rule')['value']['example']);old=cat.pointer.read_bytes()
        with closing(sqlite3.connect(p)) as c,c:c.execute("UPDATE retrieval_blocks SET raw_sha256='bad' WHERE ordinal=1")
        self.assertRaises(ValueError,cat.install,p);self.assertEqual(cat.pointer.read_bytes(),old);self.assertEqual(Catalogue(self.root).load()['rows'],2)
    def test_pack_atomic_failure_and_cancel(self):
        p=self.root/'fixture.qmpack';fixture(p);cat=Catalogue(self.root);cat.install(p);old=cat.pointer.read_bytes()
        with patch('src.core.qmpack.atomic_text',side_effect=OSError('disk full')):self.assertRaises(OSError,cat.install,p)
        self.assertEqual(cat.pointer.read_bytes(),old);cancel=threading.Event();cancel.set();self.assertRaises(ValueError,cat.install,p,cancel)
    def test_pack_index_boundaries(self):
        p=self.root/'fixture.qmpack';fixture(p)
        with closing(sqlite3.connect(p)) as c,c:c.execute("UPDATE retrieval_blocks SET first_key='wrong' WHERE ordinal=1")
        self.assertRaises(ValueError,Pack(p).validate)
    def test_protected_reference_metadata(self):
        p=self.root/'fixture.qmpack';fixture(p);cat=Catalogue(self.root);cat.install(p);old=cat.pointer.read_bytes()
        with closing(sqlite3.connect(p)) as c,c:c.execute("UPDATE qm_reference_rules SET status='verified'")
        self.assertRaises(ValueError,cat.install,p);self.assertEqual(cat.pointer.read_bytes(),old)
    def test_section_checksum(self):
        p=self.root/'fixture.qmpack';fixture(p)
        with closing(sqlite3.connect(p)) as c,c:c.execute("UPDATE sections SET sha256='bad'")
        self.assertRaises(ValueError,Pack(p).validate)
    def test_amplification_limit(self):
        from src.core.qmpack import decode
        raw=canonical([['c','x'*10000]])
        self.assertRaises(ValueError,decode,'columns',8192,len(raw),digest(raw),'bad',gzip.compress(raw),1)
    def test_identical_battle_timestamps_and_restart(self):
        a=self.db.activate('EU','1','s')
        with patch('src.core.database.time.time',return_value=100.0):
            self.db.add_battles(a,[('z',{'xp':1}),('a',{'xp':2})])
            self.db.add_battles(a,[('z',{'xp':1}),('b',{'xp':3})])
        reopened=PlayerDB(self.root);a=reopened.activate('EU','1','s2')
        self.assertEqual([r[0] for r in reopened.battles(a)],['b','a','z'])
