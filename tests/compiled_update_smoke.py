"""Windows CI only: real copied helper, verified module install and relaunch.
No real account, game data, network, or production installation.
"""
import hashlib,json,os,shutil,subprocess,sys,tempfile,threading,time
from pathlib import Path
from unittest.mock import patch
from src.core import updater as u
from src.core.foundation import Paths,VERSION
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.backups import Backups
from src.core.modules import make_package,ModuleStore

def main():
    exe=Path(sys.argv[1]).resolve()
    root=Paths(Path(tempfile.mkdtemp(prefix='qm-update-ci-'))/'portable').prepare().root
    shutil.copy2(exe,root/u.EXE)
    db=PlayerDB(root);a=db.activate('eu','synthetic','ci');db.add_battles(a,[('test',{'xp':3})])
    log=Diagnostics(root/'logs')
    try:
        backups=Backups(root,db,log)
        raw=make_package('testmod','Synthetic CI module','def register(ctx): return {}',release='0.1.1')
        asset='testmod.qmodule';tag='synthetic-ci'
        e=dict(version='0.1.1',asset=asset,release=tag,url=u.RELEASE+tag+'/'+asset,size=len(raw),sha256=hashlib.sha256(raw).hexdigest(),min_core=VERSION,max_core=VERSION,player_schema=1,notes='CI fixture only')
        manifest=u.parse_manifest(json.dumps(dict(schema=2,components={'module:testmod':e})).encode())
        with patch.object(u,'download',side_effect=lambda entry,dest,c:dest.write_bytes(raw)):
            token=u.prepare(root,backups,manifest,['module:testmod'],threading.Event())
        tx=u.transaction(root,token)
        u.save_json(root/'updates'/'active.json',{'token':token})
    finally:log.close()
    p=None
    try:
        p=u.launch(root,tx/'runner.exe','--update-helper',token)
        if p.wait(timeout=210)!=0:raise RuntimeError('Compiled helper failed: '+str(p.returncode))
        assert u.phase(tx)=='committed'
        assert u.active_token(root) is None
        assert u.read_json(tx/'healthy.json')=={'token':token,'version':VERSION}
        assert ModuleStore(root).entries['testmod']['sha256']==e['sha256']
        assert PlayerDB(root).status()['battles']==1
        print('COMPILED_UPDATE_SMOKE_OK')
    except Exception:
        # Synthetic fixture only: retain the diagnostic reason before cleanup.
        for evidence in (root/'updates'/'history.json',tx/'state.json',tx/'healthy.json',root/'logs'/'quartermaster.log'):
            if evidence.is_file():
                print('CI FAILURE EVIDENCE',evidence.name,flush=True)
                print(evidence.read_text(encoding='utf-8',errors='replace')[-16000:],flush=True)
        raise
    finally:
        # CI runner is isolated; stop only processes whose executable lives in this test directory.
        script="$r = "+repr(str(root))+"; Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($r,[System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        subprocess.run(['powershell','-NoProfile','-Command',script],timeout=30,check=False)
        shutil.rmtree(root.parent,ignore_errors=True)

if __name__=='__main__':main()
