"""Verify actual A-v0.4.0.1 helper updating to separately compiled A-v0.4.1.
Synthetic catalogue and account; no private data, no game files.
"""
import gzip,json,shutil,sqlite3,subprocess,sys,tempfile,threading,time,zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
old_exe,new_exe,old_source=(Path(a).resolve() for a in sys.argv[1:4])
previous_garage,previous_research,previous_inventory,previous_crew,previous_playstyles,garage_asset,research_asset,inventory_asset,crew_asset,playstyles_asset=(Path(a).resolve() for a in sys.argv[4:14])
sys.path.insert(0,str(old_source))
from src.core import updater as u
from src.core.foundation import Paths,VERSION,Settings
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.backups import Backups
from src.core.qmpack import Catalogue,canonical,digest
from test_database import fixture
assert VERSION=='A-v0.4.0.1'
NEXT='A-v0.4.1'

def main():
    root=Paths(Path(tempfile.mkdtemp(prefix='qm-core-ci-'))/'portable').prepare().root
    shutil.copy2(old_exe,root/u.EXE)
    db=PlayerDB(root);a=db.activate('eu','a'*24,'ci');db.add_battles(a,[('test',{'xp':3})]);db.write(a,db.revision(a),[('finance','credits',123456,'verified'),('crew','roster',{'11':{'skills':['recon']}},'verified'),('depot','stock',{'SHELL':{'201':80}},'verified'),('research','unlocks',{'unlocked_item_ids':[1],'initial_unlocks':[1]},'verified'),('finance','free_xp',750,'verified')])
    cat=Catalogue(root);pack=root.parent/'synthetic.qmpack';fixture(pack)
    name='scripts/item_defs/vehicles/usa/TestTank.xml';old=b'<root><speed>40</speed></root>';new=b'<root><speed>45</speed></root>'
    cols=['id','member','sha256','status'];raw=canonical([[1,'scripts.pkg/'+name,digest(old),'plain_xml']]);h=digest(raw)
    with closing(sqlite3.connect(pack)) as c,c:
        c.execute('INSERT INTO sections VALUES(?,?,?,?,?,?)',(2,'file_sources',json.dumps(cols),'["id"]',1,h))
        c.execute('INSERT INTO blocks VALUES(?,?,?,?,?,?,?,?,?,?,?)',(2,2,0,1,1,1,'rows',len(raw),h,h,gzip.compress(raw)))
        for table in ('qm_reference_rules','qm_reference_manifest'):
            for op in ('INSERT','UPDATE','DELETE'):
                c.execute(f"CREATE TRIGGER protect_{table}_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'reference rules require reviewed versioned replacement'); END")
    cat.install(pack)
    game=root.parent/'game';(game/'res'/'packages').mkdir(parents=True);(game/'WorldOfTanks.exe').write_bytes(b'fixture');(game/'version.xml').write_text('<root><version>2.4.2.1</version></root>')
    with zipfile.ZipFile(game/'res'/'packages'/'scripts.pkg','w') as z:z.writestr(name,new)
    original_digest=cat.sha
    Settings(root).update(safe_modules='no',update_checks='no',game_path=str(game),reference_auto='yes')
    from src.core.modules import ModuleStore,Package
    old=Package.parse(previous_garage.read_bytes());assert old.version=='0.1.5'
    old_crew=Package.parse(previous_crew.read_bytes());assert old_crew.version=='0.1.1'
    ModuleStore(root).install(old.raw,approved_digest=old.digest,allow_third_party=True)
    ModuleStore(root).install(old_crew.raw,approved_digest=old_crew.digest,allow_third_party=True)
    old_inventory=Package.parse(previous_inventory.read_bytes());assert old_inventory.version=='0.1.2'
    ModuleStore(root).install(old_inventory.raw,approved_digest=old_inventory.digest,allow_third_party=True)
    old_research=Package.parse(previous_research.read_bytes());assert old_research.version=='0.1.1'
    ModuleStore(root).install(old_research.raw,approved_digest=old_research.digest,allow_third_party=True)
    old_playstyles=Package.parse(previous_playstyles.read_bytes());assert old_playstyles.version=='0.1.1'
    ModuleStore(root).install(old_playstyles.raw,approved_digest=old_playstyles.digest,allow_third_party=True)
    u.save_json(root/u.TRUST,{'garage':old.digest,'crew':old_crew.digest,'inventory':old_inventory.digest,'research':old_research.digest,'playstyles':old_playstyles.digest})
    log=Diagnostics(root/'logs')
    try:
        from src.core.playstyles import PlaystyleData
        pref=PlaystyleData(root,db,log);assert pref.set(('eu','a'*24),'scout','passive_scout')['battle_capture_ready']
        db.observe_battle(a,'classified',dict(digest='1'*64,quality='complete',observed_at=1,mode='random_unverified',data={'personal':{}}),intent={'primary':'scout','profile_version':1})
        backups=Backups(root,db,log,cat)
        e=dict(version=NEXT,asset=u.EXE,release=NEXT,url=u.RELEASE+NEXT+'/'+u.EXE,**u.fingerprint(new_exe),min_core=VERSION,max_core=NEXT,player_schema=1,notes='Core updater acceptance test')
        pairs={'battle_performance':(Path(sys.argv[14]).resolve(),'0.1.0'),'garage':(garage_asset,'0.1.6'),'research':(research_asset,'0.1.1'),'inventory':(inventory_asset,'0.1.2'),'crew':(crew_asset,'0.1.1'),'playstyles':(playstyles_asset,'0.1.2')}
        entries={mid:dict(version=ver,asset=mid+'.qmodule',release=NEXT,url=u.RELEASE+NEXT+'/'+mid+'.qmodule',**u.fingerprint(path),min_core=NEXT,max_core='A-v0.4.3',player_schema=1,notes='Compatibility and Playstyles') for mid,(path,ver) in pairs.items()}
        manifest=u.parse_manifest(json.dumps(dict(schema=2,components={'desktop':e,**{'module:'+mid:entry for mid,entry in entries.items()}})).encode())
        assets={u.EXE:new_exe,**{mid+'.qmodule':path for mid,(path,ver) in pairs.items()}}
        with patch.object(u,'download',side_effect=lambda entry,dest,c:shutil.copy2(assets[entry['asset']],dest)):
            token=u.prepare(root,backups,manifest,['desktop','module:garage','module:playstyles','module:battle_performance'],threading.Event())
        tx=u.transaction(root,token)
        obsolete=u.transaction(root,'1'*32);shutil.copytree(tx,obsolete);u.set_phase(obsolete,'committed');u.save_json(obsolete/'plan.json',{'old_test_plan':True})
        unfinished=u.transaction(root,'2'*32);shutil.copytree(tx,unfinished)
        u.save_json(root/'updates'/'active.json',{'token':token})
    finally:log.close()
    try:
        p=u.launch(root,tx/'runner.exe','--update-helper',token)
        if p.wait(timeout=210)!=0:raise RuntimeError('Cross-version helper failed: '+str(p.returncode))
        assert u.phase(tx)=='committed'
        assert u.active_token(root) is None
        assert u.read_json(tx/'healthy.json')=={'token':token,'version':NEXT}
        u.verify(root/u.EXE,e)
        restored=PlayerDB(root);assert restored.status()['battles']==2
        a=restored.activate('eu','a'*24,'ci-readback')
        assert PlaystyleData(root,restored,log).snapshot(('eu','a'*24))['choice']['specialisation']=='passive_scout'
        history=dict(restored.battles(a));assert history['classified']['playstyle']=={'primary':'scout','profile_version':1};assert 'playstyle' not in history['test']
        assert restored.read(a,'finance','credits')['value']==123456
        assert restored.read(a,'crew','roster')['value']=={'11':{'skills':['recon']}}
        assert restored.read(a,'depot','stock')['value']=={'SHELL':{'201':80}}
        assert restored.read(a,'research','unlocks')['value']=={'unlocked_item_ids':[1],'initial_unlocks':[1]}
        assert restored.read(a,'finance','free_xp')['value']==750
        # Wait for maintenance only after the helper has committed and released its lock.
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            content=(root/'logs'/'quartermaster.log').read_text(encoding='utf-8',errors='replace')
            if 'RECONCILIATION_PREPARED' in content and 'STAGING_CLEANUP' in content:break
            time.sleep(.2)
        assert 'HEALTH_CONFIRMED' in content and 'RECONCILIATION_PREPARED' in content and 'STAGING_CLEANUP' in content,content[-12000:]
        assert 'GARAGE_PAGE_READY' in content and content.rindex('GARAGE_PAGE_READY')<content.index('HEALTH_CONFIRMED'),content[-12000:]
        assert 'CREW_PAGE_READY' in content and content.index('CREW_PAGE_READY')<content.index('HEALTH_CONFIRMED'),content[-12000:]
        assert 'INVENTORY_PAGE_READY' in content and content.index('INVENTORY_PAGE_READY')<content.index('HEALTH_CONFIRMED'),content[-12000:]
        assert 'RESEARCH_PAGE_READY' in content and content.index('RESEARCH_PAGE_READY')<content.index('HEALTH_CONFIRMED'),content[-12000:]
        assert content.index('HEALTH_CONFIRMED')<content.index('REFERENCE_HASH_START')
        assert 'BATTLE_PERFORMANCE_PAGE_READY' in content and content.index('BATTLE_PERFORMANCE_PAGE_READY')<content.index('HEALTH_CONFIRMED'),content[-12000:]
        assert 'PLAYSTYLES_PAGE_READY' in content and content.index('PLAYSTYLES_PAGE_READY')<content.index('HEALTH_CONFIRMED'),content[-12000:]
        installed=u.read_json(root/'modules'/'installed-alpha.json')['modules']
        for mid,entry in entries.items():
            index=installed[mid];assert index['enabled'] and index['sha256']==entry['sha256']
            u.verify(root/'modules'/'packages'/(entry['sha256']+'.qmodule'),entry)
        # The updater harness deliberately imports the OLD Settings class.
        # Read the upgraded installation with the NEW class in an isolated process.
        subprocess.run([sys.executable,'-I','-c',
                        "import sys; sys.path.insert(0,sys.argv[1]); from src.core.foundation import Settings,VERSION; assert VERSION=='A-v0.4.1'; assert not Settings(sys.argv[2]).flag('include_free_xp')",
                        str(Path(__file__).resolve().parents[1]),str(root)],check=True,timeout=15)
        reopened=Catalogue(root);assert reopened.load()['revision']=='test';assert reopened.sha!=original_digest
        assert reopened.pack.lookup('qm_local_definition',['scripts.pkg/'+name])[0]['sha256']==digest(new)
        assert reopened.pack.rule('rule')['value']=={'example':True}
        with closing(sqlite3.connect(root/'database'/'reference-current.sqlite3')) as current:
            assert current.execute('SELECT count(*) FROM members').fetchone()[0]==1
            assert current.execute('SELECT count(*) FROM entities').fetchone()[0]>=1
            assert current.execute("SELECT count(*) FROM entities WHERE fields!='{}'").fetchone()[0]==0
        assert not obsolete.exists() and unfinished.exists() and tx.exists()
        assert not Settings(root).flag('safe_modules')
        assert not Settings(root).flag('update_checks')
        assert u.read_json(root/'updates'/'previous.json')['token']==token
        u.verify(tx/'old'/u.EXE,u.fingerprint(old_exe))
        print('COMPILED_CORE_UPGRADE_OK')
    except Exception:
        for evidence in (tx/'state.json',tx/'healthy.json',root/'updates'/'history.json',root/'logs'/'quartermaster.log'):
            if evidence.is_file():print(str(evidence),evidence.read_text(encoding='utf-8',errors='replace')[-20000:])
        raise
    finally:
        script="$r = '"+str(root).replace("'","''")+"'; Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($r,[System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        subprocess.run(['powershell','-NoProfile','-Command',script],timeout=30,check=False)
        shutil.rmtree(root.parent,ignore_errors=True)

if __name__=='__main__':main()
