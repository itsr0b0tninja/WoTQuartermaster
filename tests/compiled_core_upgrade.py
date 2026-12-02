"""Verify actual A-v0.2.2.1 helper updating to separately compiled A-v0.2.2.2.
Synthetic catalogue and account; no private data, no game files.
"""
import json,shutil,subprocess,sys,tempfile,threading
from pathlib import Path
from unittest.mock import patch
old_exe,new_exe,old_source=(Path(a).resolve() for a in sys.argv[1:4])
sys.path.insert(0,str(old_source))
from src.core import updater as u
from src.core.foundation import Paths,VERSION,Settings
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.backups import Backups
from src.core.qmpack import Catalogue
from test_database import fixture
assert VERSION=='A-v0.2.2.1'
NEXT='A-v0.2.2.2'

def main():
    root=Paths(Path(tempfile.mkdtemp(prefix='qm-core-ci-'))/'portable').prepare().root
    shutil.copy2(old_exe,root/u.EXE)
    db=PlayerDB(root);a=db.activate('eu','synthetic','ci');db.add_battles(a,[('test',{'xp':3})]);db.write(a,db.revision(a),[('finance','credits',123456,'verified'),('crew','roster',{'11':{'skills':['recon']}},'verified')])
    cat=Catalogue(root);pack=root.parent/'synthetic.qmpack';fixture(pack);cat.install(pack)
    original_digest=cat.sha
    Settings(root).update(safe_modules='yes',update_checks='no',game_path='')
    log=Diagnostics(root/'logs')
    try:
        backups=Backups(root,db,log,cat)
        e=dict(version=NEXT,asset=u.EXE,release=NEXT,url=u.RELEASE+NEXT+'/'+u.EXE,**u.fingerprint(new_exe),min_core=VERSION,max_core=NEXT,player_schema=1,notes='Core updater acceptance test')
        manifest=u.parse_manifest(json.dumps(dict(schema=2,components={'desktop':e})).encode())
        with patch.object(u,'download',side_effect=lambda entry,dest,c:shutil.copy2(new_exe,dest)):
            token=u.prepare(root,backups,manifest,['desktop'],threading.Event())
        tx=u.transaction(root,token)
        u.save_json(root/'updates'/'active.json',{'token':token})
    finally:log.close()
    try:
        p=u.launch(root,tx/'runner.exe','--update-helper',token)
        if p.wait(timeout=210)!=0:raise RuntimeError('Cross-version helper failed: '+str(p.returncode))
        assert u.phase(tx)=='committed'
        assert u.active_token(root) is None
        assert u.read_json(tx/'healthy.json')=={'token':token,'version':NEXT}
        u.verify(root/u.EXE,e)
        restored=PlayerDB(root);assert restored.status()['battles']==1
        a=restored.activate('eu','synthetic','ci-readback')
        assert restored.read(a,'finance','credits')['value']==123456
        assert restored.read(a,'crew','roster')['value']=={'11':{'skills':['recon']}}
        reopened=Catalogue(root);assert reopened.load()['revision']=='test';assert reopened.sha==original_digest
        assert Settings(root).flag('safe_modules')
        assert not Settings(root).flag('update_checks')
        assert u.read_json(root/'updates'/'previous.json')['token']==token
        u.verify(tx/'old'/u.EXE,u.fingerprint(old_exe))
        print('COMPILED_CORE_UPGRADE_OK')
    finally:
        script="$r = '"+str(root).replace("'","''")+"'; Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($r,[System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        subprocess.run(['powershell','-NoProfile','-Command',script],timeout=30,check=False)
        shutil.rmtree(root.parent,ignore_errors=True)

if __name__=='__main__':main()
