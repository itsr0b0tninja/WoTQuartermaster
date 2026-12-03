"""Read-only Garage projection of the active catalogue and account snapshot.
No recommendation, purchase, sale, fitting or player-state writes.
"""
from __future__ import annotations
import hashlib
import math
import re
import time
import zipfile
import sqlite3
from pathlib import Path

NATIONS = ('USSR','Germany','USA','China','France','UK','Japan','Czechoslovakia','Sweden','Poland','Italy')
CLASSES = {'lightTank':'Light tank','mediumTank':'Medium tank','heavyTank':'Heavy tank','AT-SPG':'Tank destroyer','SPG':'SPG'}
ROLES = (('chassis','Suspension','chassis'),('turret','Turret','turrets'),('gun','Gun','guns'),('engine','Engine','engines'),('radio','Radio','radios'),('fuelTank','Fuel tank','fuelTanks'))
SETUP = ('modules','optDevices','shells','shells_layout','consumables','battleBoosters','crew_slots')
PARAMS = (
 ('Firepower','Average damage','avgDamage','HP'),('Firepower','Average penetration','avgPiercingPower','mm'),
 ('Firepower','Damage per minute','avgDamagePerMinute','HP/min'),('Firepower','Reload time','reloadTimeSecs','s'),
 ('Firepower','Aim time','aimingTime','s'),('Firepower','Dispersion at 100 m','shotDispersionAngle','m'),
 ('Firepower','Gun pitch limits','pitchLimits','°'),('Firepower','Gun yaw limits','yaw_limits','°'),('Firepower','Turret traverse','turretRotationSpeed','°/s'),
 ('Survivability','Hit points','maxHealth','HP'),('Survivability','Hull armour (F/S/R)','hullArmor','mm'),('Survivability','Turret armour (F/S/R)','turretArmor','mm'),
 ('Mobility','Vehicle weight','vehicleWeight','t'),('Mobility','Engine power','enginePower','hp'),('Mobility','Power / weight','enginePowerPerTon','hp/t'),
 ('Mobility','Forward speed','forward_speed','km/h'),('Mobility','Reverse speed','reverse_speed','km/h'),('Mobility','Hull traverse','chassisRotationSpeed','°/s'),('Mobility','Terrain resistance (H/M/S)','terrainResistance',''),
 ('Reconnaissance','View range','circularVisionRadius','m'),('Reconnaissance','Radio range','radioDistance','m'),
 ('Concealment','Stationary','still','%'),('Concealment','Moving','moving','%'),('Concealment','Stationary after firing','still_shot','%'),('Concealment','Moving after firing','moving_shot','%'),
 ('Firepower','Ammunition capacity','ammo_capacity','shells'),('Firepower','Magazine capacity','magazine_capacity','shells'))

def obj(x):return x if isinstance(x,dict) else {}
def seq(x):return x if isinstance(x,list) else []
def positive(x):return type(x) is int and x>0
def number(x):return type(x) in (int,float) and math.isfinite(x)
def observed(x):
    if isinstance(x,dict) and 'status' in x and 'value' in x:
        return x['value'] if x['status'] in ('observed','file_reconciled','calculated','verified') else None
    return x

def same_setup(a,b):
    return all(k in a and k in b and a[k] is not None and a[k]==b[k] for k in SETUP)

def config_row(row,inv,tank):
    v=obj(obj(row).get('vehicle'))
    if row.get('inventory_id')==inv and v.get('invID')==inv and v.get('intCD')==tank:return v
    return {}

def normalized_params(parameters,physics=None,ammo=None,clip=None,yaw=None):
    out={k:observed(v) for k,v in obj(parameters).items()}
    speeds=seq(out.get('speedLimits'))
    if len(speeds)==2:out['forward_speed'],out['reverse_speed']=speeds
    else:
        out['forward_speed']=out.get('speedLimit');out['reverse_speed']=out.get('rearSpeedLimit')
    for short,key in (('still','invisibilityStillFactor'),('moving','invisibilityMovingFactor')):
        v=obj(out.get(key));out[short]=v.get('current');out[short+'_shot']=v.get('atShot')
    out['terrainResistance']=observed(obj(physics).get('terrainResistance'))
    # Native descriptor yaw limits are radians. None is full traverse only if explicitly observed.
    if isinstance(yaw,dict) and yaw.get('status')=='observed' and yaw.get('value') is None:out['yaw_limits']=[-180,180]
    else:
        y=observed(yaw)
        if isinstance(y,list) and len(y)==2 and all(number(n) for n in y):out['yaw_limits']=[math.degrees(n) for n in y]
    out['ammo_capacity']=ammo
    clip=observed(clip)
    out['magazine_capacity']=clip[0] if isinstance(clip,list) and clip and positive(clip[0]) else None
    return out

def scalar(x):
    if isinstance(x,list) and len(x)==1:x=x[0]
    return x if number(x) else None

def comparisons(stock,current):
    result=[]
    for group,label,key,unit in PARAMS:
        a,b=stock.get(key),current.get(key)
        a=scalar(a) if scalar(a) is not None else a
        b=scalar(b) if scalar(b) is not None else b
        def clean(x):
            if number(x):return x
            if isinstance(x,list) and x and all(number(v) for v in x):return x
            return None
        a,b=clean(a),clean(b)
        result.append(dict(group=group,label=label,key=key,unit=unit,stock=a,current=b,delta=b-a if number(a) and number(b) else None))
    return result

def module_id(x):return obj(x).get('intCD')

def context_module(context,role,mid,turret=None):
    if not positive(mid):return {}
    if role in ('turret','gun'):
        for group in seq(context.get('turret_groups')):
            for entry in seq(group):
                t=obj(obj(entry).get('turret'));tid=observed(t.get('compactDescr'))
                if role=='turret' and tid==mid:return t
                if role=='gun' and tid==turret:
                    for g in seq(entry.get('guns'))+seq(entry.get('secondary_guns')):
                        if observed(obj(g).get('compactDescr'))==mid:return obj(g)
    else:
        for m in seq(obj(context.get('modules')).get({'chassis':'chassis','engine':'engines','radio':'radios','fuelTank':'fuelTanks'}[role])):
            if observed(obj(m).get('compactDescr'))==mid:return obj(m)
    return {}

class GarageData:
    def __init__(self,root,player,catalogue,reconciler):
        self.root=Path(root);self.player=player;self.catalogue=catalogue;self.reconciler=reconciler
        self._cache={};self._generation=None
    def snapshot(self,account=None,inventory_id=None):
        snap=self.player.garage_snapshot(account,inventory_id)
        rows=[];records=snap.pop('records',{})
        # Prefer current partial observations only when they really contain data.
        def choose(key):
            base=obj(records.get(key));part=obj(records.get(key+'.partial'))
            return part if part.get('quality')=='unverified' and part.get('value') is not None and part.get('revision',0)>=base.get('revision',0) else base
        inventory=choose('inventory');configs=choose('configurations');selection=choose('selected')
        cfg={r['inventory_id']:r for r in seq(configs.get('value')) if isinstance(r,dict) and positive(r.get('inventory_id'))}
        for row in seq(inventory.get('value')):
            if not isinstance(row,dict):continue
            inv,tank=row.get('inventory_id'),row.get('tank_id')
            if not positive(inv) or not positive(tank):continue
            v=config_row(cfg.get(inv,{}),inv,tank)
            perf=choose('performance.'+str(inv))
            data=obj(perf.get('value'))
            # A performance sample is usable only for the exact owned vehicle/setup.
            # An observation from a different setup is not current performance.
            sample=obj(data.get('setup'))
            matching=data.get('vehicle_id')==tank and data.get('inventory_id')==inv and bool(v) and same_setup(v,sample)
            if not matching:data={}
            stamp=data.get('sampled_at')
            stale=not snap.get('live') or configs.get('quality')!='verified' or perf.get('quality')=='stale' or not number(stamp) or time.time()-stamp>120
            nation=row.get('nation_id');nation_label=NATIONS[nation] if type(nation) is int and 0<=nation<len(NATIONS) else 'Unknown'
            rows.append(dict(inventory_id=inv,tank_id=tank,name=row.get('name') or v.get('userName') or 'Vehicle '+str(tank),tier=row.get('tier'),nation=nation_label,nation_id=nation,vehicle_class=CLASSES.get(v.get('type'),'Unknown'),configuration=v,configuration_quality=configs.get('quality','missing') if v else 'missing',ownership_quality=inventory.get('quality','missing'),combat_xp=row.get('combat_xp'),performance=data,performance_revision=snap.get('performance_revisions',{}).get(str(inv),0),performance_quality=('saved / stale' if stale else perf.get('quality','unverified')) if data else 'missing'))
        selected=obj(selection.get('value'))
        chosen=selected.get('inventory_id')
        if chosen is None:
            ids=[v['inventory_id'] for v in rows if v['tank_id']==selected.get('tank_id')]
            chosen=ids[0] if len(ids)==1 else None
        elif not any(v['inventory_id']==chosen and v['tank_id']==selected.get('tank_id') for v in rows):chosen=None
        snap.update(vehicles=rows,selected=chosen if snap.get('live') and selection.get('quality')=='verified' else None,inventory_quality=inventory.get('quality','missing'),catalogue=self.catalogue.sha,reference_state=self.reconciler.status())
        return snap
    def native(self,category,identity):
        if not positive(identity):return {},'missing'
        try:
            from .foundation import Settings
            game=Settings(self.root).values['game_path'];version=Path(game)/'version.xml' if game else None
            marker=version.stat().st_mtime_ns if version and version.is_file() else None
            generation=(self.catalogue.sha,repr(self.reconciler.status()),game,marker)
            if generation!=self._generation:self._cache.clear();self._generation=generation
            key=(category,identity)
            if key in self._cache:return self._cache[key]
            result=self.reconciler.read(category,str(identity),limit=1)
            records=seq(result.get('records'))
            value=(obj(obj(records[0]).get('data')) if records else {},result.get('quality','unknown'))
            if value[0] and value[1] not in ('stale','unavailable','not_reconciled'):
                if len(self._cache)>=32:self._cache.pop(next(iter(self._cache)))
                self._cache[key]=value
            return value
        except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):return {},'unavailable'
    def detail(self,inventory_id,account):
        snap=self.snapshot(account,inventory_id)
        if snap.get('account')!=account:return None
        row=next((v for v in snap['vehicles'] if v['inventory_id']==inventory_id),None)
        if row is None:return None
        with self.catalogue.lock:
            result=self._detail(snap,row,account)
        # Local asset decoding must not hold the catalogue maintenance lock.
        v=row['configuration']
        result['image']=self.image(v.get('name') or observed(result['identity'].get('name')),v.get('image_resource'))
        return result
    def _detail(self,snap,row,account):
        v=row['configuration'];perf=row['performance'];tank=row['tank_id']
        base,bq=self.native('vehicles',tank);ctx,cq=self.native('vehicle_context',tank)
        identity=obj(base.get('identity'))
        if observed(identity.get('intCD'))!=tank:identity={}
        if ctx.get('vehicle_id')!=tank:ctx={};cq='missing'
        sm=obj(ctx.get('stock_modules'));turrets=seq(sm.get('turrets'));first=seq(turrets[0]) if turrets else []
        st=first[0] if len(first)>=2 else None;sg=first[1] if len(first)>=2 else None
        stockgun=context_module(ctx,'gun',sg,st)
        stock_physics=obj(ctx.get('stock_physics'))
        if observed(stock_physics.get('terrainResistance')) is None:stock_physics=obj(observed(obj(ctx.get('descriptor')).get('physics')))
        stock=normalized_params(ctx.get('stock_parameters'),stock_physics,observed(stockgun.get('maxAmmo')),stockgun.get('clip'),stockgun.get('turretYawLimits'))
        current=normalized_params(perf.get('parameters'),perf.get('physics'),v.get('ammo_capacity') if perf else None,perf.get('clip'),perf.get('yaw_limits'))
        modules=[];mounted=obj(v.get('modules'));ct=module_id(mounted.get('turret'))
        for role,label,cat in ROLES:
            m=obj(mounted.get(role));mid=m.get('intCD');sid=st if role=='turret' else sg if role=='gun' else sm.get(role)
            # Installed names come from the account; contextual characteristics from the exact vehicle/turret.
            cm=context_module(ctx,role,mid,ct);sc=context_module(ctx,role,sid,st)
            fields={}
            for f in ('level','weight','maxHealth','power','maxAmmo','clip','reloadTime','aimingTime','rotationSpeed','distance','terrainResistance','loadLimit','maxLoad','maxWeight'):
                a,b=observed(sc.get(f)),observed(cm.get(f))
                if a is not None or b is not None:fields[f]={'stock':a,'mounted':b}
            stock_item,_=self.native(cat,sid)
            stock_name=observed(obj(stock_item.get('identity')).get('userName')) or observed(sc.get('name'))
            modules.append(dict(role=role,label=label,stock_id=sid,stock_name=stock_name,mounted_id=mid,mounted_name=m.get('userName') or observed(cm.get('name')),characteristics=fields,quality=cq if cm else 'missing'))
        # Offline display is explicitly labelled even when saved values were verified at capture.
        return dict(account=account,revision=snap.get('revision'),vehicle=row,identity=identity,reference_quality=cq,identity_quality=bq,statistics=comparisons(stock,current),modules=modules,stock_modules=sm,description=observed(identity.get('fullDescription')))
    def image(self,internal,resource=None):
        # Exact local native names only. No internet requests or game-file writes.
        if not isinstance(internal,str) or not re.fullmatch(r'[A-Za-z0-9_:-]{1,160}',internal):return None
        stem=internal.replace(':','_').replace('-','_')
        paths=[]
        if isinstance(resource,str) and re.fullmatch(r'gui/maps/icons/vehicle/(?:unique/)?[A-Za-z0-9_-]+\.png',resource):paths.append(resource)
        # Native getItemIconName preserves internal hyphens and changes
        # the nation separator to a hyphen; resource identifiers sanitize both.
        exact=internal.replace(':','-')
        paths.extend(('gui/maps/icons/vehicle/unique/normal_'+exact+'.png','gui/maps/icons/vehicle/'+stem+'.png','gui/maps/icons/vehicle/'+exact+'.png'))
        return self.local_image(paths,'vehicle-images',internal+'\0'+str(resource))
    def local_image(self,paths,namespace,identity):
        if namespace not in ('vehicle-images','crew-images','inventory-images') or not paths or any(not re.fullmatch(r'gui/maps/(?:icons/(?:vehicle|tankmen|artefact|shell|optionalDevice|equipment|battleBooster|boosters|booster|crewBooks|recertification|demountKit|mentoring_license|customization|quests|library|crewSkins)|shop/(?:boosters|artefacts))/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.png',p) for p in paths):return None
        from .foundation import Settings,game_candidate
        path=Settings(self.root).values['game_path']
        game=game_candidate(path) if path else None
        if game is None:return None
        try:
            if (game/'version.xml').stat().st_size>262144:return None
            build=hashlib.sha256((game/'version.xml').read_bytes()).hexdigest()
            base=self.root/'cache'
            if base.is_symlink() or base.resolve().parent!=self.root.resolve():return None
            cache=base/namespace;cache.mkdir(parents=True,exist_ok=True)
            if cache.is_symlink() or cache.resolve().parent!=base.resolve():return None
            key=hashlib.sha256((str(game)+'\0'+build+'\0'+identity).encode()).hexdigest()
            target=cache/(key+'.png')
            def valid(data):return len(data)>=24 and len(data)<=4*1024*1024 and data.startswith(b'\x89PNG\r\n\x1a\n') and data[12:16]==b'IHDR' and all(0<int.from_bytes(data[i:i+4],'big')<=4096 for i in (16,20))
            if target.is_file() and not target.is_symlink() and target.stat().st_size<=4*1024*1024 and valid(target.read_bytes()):return str(target)
            if target.is_symlink():return None
            def save(data):
                if not valid(data):return None
                import tempfile,os
                fd,tmp=tempfile.mkstemp(prefix='.image-',dir=cache)
                try:
                    with os.fdopen(fd,'wb') as f:f.write(data)
                    os.replace(tmp,target)
                finally:Path(tmp).unlink(missing_ok=True)
                return str(target)
            for path in paths:
                p=game/'res'/path
                if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(game.resolve()) and p.stat().st_size<=4*1024*1024:
                    result=save(p.read_bytes())
                    if result:return result
            packages=game/'res'/'packages'
            if not packages.is_dir() or not packages.resolve().is_relative_to(game.resolve()):return None
            # UI resources live in GUI packages; exact member matches, never extract directories.
            for p in sorted(packages.glob('gui*.pkg')):
                if p.is_symlink():continue
                try:
                    with zipfile.ZipFile(p) as z:
                        for path in paths:
                            for member in (path,'res/'+path):
                                try:info=z.getinfo(member)
                                except KeyError:continue
                                if info.file_size<=4*1024*1024:
                                    with z.open(info) as f:data=f.read(4*1024*1024+1)
                                    result=save(data)
                                    if result:return result
                except (OSError,ValueError,zipfile.BadZipFile,RuntimeError):continue
        except (OSError,ValueError):pass
        return None
