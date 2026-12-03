"""Upgrade the real released A-v0.3.0 executable from Garage 0.1.0 to 0.1.1.
Do not rebuild the desktop or use any actual player data.
"""
import hashlib,json,shutil,subprocess,sys,tempfile,threading,time
from pathlib import Path
from unittest.mock import patch
from src.core import updater as u
from src.core.foundation import Paths,VERSION,Settings
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.backups import Backups
from src.core.modules import ModuleStore,Package

def main():
    exe,old,new=(Path(a).resolve() for a in sys.argv[1:4])
    assert VERSION=='A-v0.3.0'
    root=Paths(Path(tempfile.mkdtemp(prefix='qm-garage-update-'))/'portable').prepare().root
    shutil.copy2(exe,root/u.EXE);original=u.fingerprint(exe)
    db=PlayerDB(root);a=db.activate('eu','synthetic','ci');db.add_battles(a,[('test',{'xp':3})]);db.write(a,db.revision(a),[('finance','credits',123456,'verified')])
    Settings(root).update(update_checks='no',safe_modules='no',third_party_modules='no')
    store=ModuleStore(root);before=Package.parse(old.read_bytes());after=Package.parse(new.read_bytes())
    assert before.version=='0.1.0' and after.version=='0.1.1' and before.id==after.id=='garage'
    store.install(before.raw,approved_digest=before.digest,allow_third_party=True)
    u.save_json(root/u.TRUST,{'garage':before.digest})
    log=Diagnostics(root/'logs')
    try:
        backups=Backups(root,db,log)
        tag='module-garage-0.1.1';entry=dict(version='0.1.1',asset='garage.qmodule',release=tag,url=u.RELEASE+tag+'/garage.qmodule',**u.fingerprint(new),min_core=VERSION,max_core='A-v0.3.4',player_schema=1,notes='Garage UI update')
        manifest=u.parse_manifest(json.dumps(dict(schema=2,components={'module:garage':entry})).encode())
        with patch.object(u,'download',side_effect=lambda e,dest,c:shutil.copy2(new,dest)):
            token=u.prepare(root,backups,manifest,['module:garage'],threading.Event())
        tx=u.transaction(root,token);plan=u.plan_read(tx)
        assert plan['old_core']==plan['new_core']==VERSION and u.EXE not in plan['targets']
        u.save_json(root/'updates'/'active.json',{'token':token})
    finally:log.close()
    try:
        p=u.launch(root,tx/'runner.exe','--update-helper',token)
        if p.wait(timeout=210)!=0:raise RuntimeError('Compiled Garage update failed: '+str(p.returncode))
        assert u.phase(tx)=='committed' and u.active_token(root) is None
        assert u.read_json(tx/'healthy.json')=={'token':token,'version':VERSION}
        u.verify(root/u.EXE,original);u.verify_side(tx,plan,'old')
        store=ModuleStore(root);pkg=store.read('garage',store.entries['garage'])
        assert store.official(pkg) and pkg.version=='0.1.1' and pkg.digest==after.digest
        assert PlayerDB(root).status()['battles']==1
        check=PlayerDB(root);a=check.activate('eu','synthetic','check');assert check.read(a,'finance','credits')['value']==123456
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            content=(root/'logs'/'quartermaster.log').read_text(encoding='utf-8',errors='replace')
            if 'HEALTH_CONFIRMED' in content:break
            time.sleep(.2)
        assert 'GARAGE_PAGE_READY' in content and 'HEALTH_CONFIRMED' in content,content[-12000:]
        print('COMPILED_GARAGE_MODULE_UPGRADE_OK')
    except Exception:
        for evidence in (tx/'state.json',tx/'healthy.json',root/'logs'/'quartermaster.log'):
            if evidence.is_file():print(evidence.read_text(encoding='utf-8',errors='replace')[-16000:])
        raise
    finally:
        script="$r = '"+str(root).replace("'","''")+"'; Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($r,[System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        subprocess.run(['powershell','-NoProfile','-Command',script],timeout=30,check=False)
        shutil.rmtree(root.parent,ignore_errors=True)

if __name__=='__main__':main()
