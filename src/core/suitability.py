"""Module-only suitability and account configuration assessment.

Legacy Progression 0.1.7 attribute extraction/percentile calculation adapted to
approved Alpha profiles. Equal-weight matchmaking tiers, one coherent peer
configuration per vehicle. Historical module combinations are provisional.
"""
from __future__ import annotations
import json, math, statistics, threading, hashlib, time, sqlite3
from bisect import bisect_left,bisect_right
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from .playstyles import PROFILES,GROUPS,ARTILLERY,CATEGORIES
from . import suitability_cache as cache

MATCHMAKING={1:(1,2),2:(1,3),3:(2,4),4:(3,6),5:(4,7),6:(4,8),7:(5,9),8:(6,10),9:(7,11),10:(8,11),11:(9,11)}
MIN_COVERAGE=75
# Increment when extraction, eligibility, peer selection or formula changes.
FORMULA_VERSION=1
FORMULA_KEY=cache.content_key([FORMULA_VERSION, MATCHMAKING, MIN_COVERAGE, GROUPS, ARTILLERY, {k:v['weights'] for k,v in PROFILES.items()}])

def obj(x):return x if isinstance(x,dict) else {}
def seq(x):return x if isinstance(x,list) else []
def number(x):return x if type(x) in (int,float) and math.isfinite(x) else None
def nonneg(x):return x if number(x) is not None and x>=0 else None
def neg(x):return -x if number(x) is not None else None
def one(x):return number(x[0]) if isinstance(x,list) and x else number(x)
def at(x,i):return number(x[i]) if isinstance(x,list) and len(x)>i else None
def observed(x):return x.get('value') if isinstance(x,dict) and x.get('status') in ('observed','file_reconciled') else None
def is_arty(v):return str(v.get('type')).lower()=='spg'
def eligible(v):return type(v.get('level')) is int and 1<=v['level']<=11 and str(v.get('type')).lower() in ('lighttank','mediumtank','heavytank','at-spg','spg') and all(v.get(k) is False for k in ('isPremium','isSecret','isCollectible'))
def signature(m):
    m=obj(m);ts=seq(m.get('turrets')); keys=('chassis','engine','radio','fuelTank')
    if len(ts)!=1 or len(seq(ts[0]))!=2:return None
    a=tuple(m.get(k) for k in keys)+tuple(ts[0]);return a if all(type(i) is int and i>0 for i in a) else None

def reachable(vehicles,edges):
    good={i:v for i,v in vehicles.items() if eligible(v)}; out=defaultdict(set)
    for a,b in edges:
        if a in good and b in good and good[b]['level']>good[a]['level'] and good[b].get('nationID')==good[a].get('nationID'):out[a].add(b)
    seen={i for i,v in good.items() if v['level']==1}; todo=list(seen)
    while todo:
        for b in out[todo.pop()]:
            if b not in seen:seen.add(b);todo.append(b)
    return {i:good[i] for i in sorted(seen)}

def ballistic(speed,gravity,elevation,distance=400):
    if any(number(x) is None or x<=0 for x in (speed,gravity,elevation,distance)):return None,None
    # Flat ground; optimal elevation capped at 45 degrees. Lower trajectory.
    elev=math.radians(min(elevation,45)); r=speed**2*math.sin(2*elev)/gravity
    q=distance*gravity/speed**2
    if q>1 or distance>r+1e-8:return r,None
    angle=0.5*math.asin(q)
    return r,distance/(speed*math.cos(angle))

def attributes(c,stuns=None,params=None):
    p=obj(c.get('parameters')) if params is None else obj(params)
    g=obj(obj(c.get('gun')).get('values')); ch=obj(obj(c.get('chassis')).get('values')); shots=seq(c.get('shots')); shot=obj(shots[0]) if shots else {}
    camo=obj(p.get('invisibilityStillFactor')); moving=obj(p.get('invisibilityMovingFactor'))
    a=dict(view=one(p.get('circularVisionRadius')),still=number(camo.get('current')),moving=number(moving.get('current')),firecamo=number(camo.get('atShot')),power=one(p.get('enginePowerPerTon')),speed=at(p.get('speedLimits'),0),reverse=at(p.get('speedLimits'),1),traverse=one(p.get('chassisRotationSpeed')),dpm=one(p.get('avgDamagePerMinute')),pen=one(p.get('avgPiercingPower')),alpha=one(p.get('avgDamage')),accuracy=neg(one(p.get('shotDispersionAngle'))),aim=neg(one(p.get('aimingTime'))),velocity=number(shot.get('speed')),hp=one(p.get('maxHealth')),hull=at(p.get('hullArmor'),0),turret=at(p.get('turretArmor'),0),side=at(p.get('hullArmor'),1),depression=neg(at(p.get('pitchLimits'),0)),guntraverse=one(p.get('turretRotationSpeed')))
    if a['dpm'] is None:a['dpm']=one(p.get('temperatureAvgDamagePerMinute'))
    tr=ch.get('terrainResistance'); a['terrain']=-(tr[0]+tr[1])/2 if isinstance(tr,list) and len(tr)>=2 and all(number(x) is not None and x>0 for x in tr[:2]) else None
    disp=ch.get('shotDispersionFactors');a.update(bloomm=neg(at(disp,0)),bloomh=neg(at(disp,1)),bloomt=neg(number(obj(g.get('shotDispersionFactors')).get('turretRotation'))))
    arc=p.get('gunYawLimits') if p.get('gunYawLimits') is not None else p.get('turretYawLimits')
    casemate=bool(p.get('gunYawLimits') is not None and not p.get('turretArmor'))
    if isinstance(arc,list) and len(arc)==2 and all(number(x) is not None for x in arc):
        width=sum(arc) if min(arc)>=0 else abs(arc[1]-arc[0]);a['arc']=width if 0<width<=360 else None
    elif arc is None and a['guntraverse'] is not None and a['guntraverse']>0 and p.get('turretArmor') and not casemate:a['arc']=360
    else:a['arc']=None
    alpha=a['alpha'];clip=seq(g.get('clip'));burst=seq(g.get('burst'));times=None
    if not p.get('temperatureAvgDamagePerMinute') and alpha is not None and len(clip)==2 and len(burst)>=2:
        n,dt=clip;b,bi=burst[:2]
        if type(n) is int and 1<=n<=1000 and nonneg(dt) is not None:
            if p.get('autoShootClipFireRate'):times=[j*dt for j in range(n)]
            elif p.get('chargeTime') and nonneg(one(p['chargeTime'])) is not None:times=[one(p['chargeTime'])]*2
            elif p.get('twinGunSwitchFireModeTime'):times=[0,0]
            elif type(b) is int and b>1 and n%b==0 and dt>0 and nonneg(bi) is not None and bi>0:times=[(j//b)*((b-1)*bi+dt)+(j%b)*bi for j in range(n)]
            elif b==1:times=[j*dt for j in range(n)]
    a['burst']=alpha*sum(t<=5+1e-9 for t in times) if times is not None else None
    a['explosion']=nonneg(one(p.get('explosionRadius')))
    has_stun=(stuns or {}).get(shot.get('shell_id'));lo=nonneg(one(p.get('stunMinDuration')));hi=nonneg(one(p.get('stunMaxDuration')))
    a['stun']=0 if has_stun is False else (lo+hi)/2 if has_stun is True and lo is not None and hi is not None and lo<=hi else None
    r,t=ballistic(shot.get('speed'),shot.get('gravity'),at(p.get('pitchLimits'),1));a['range']=r;a['travel']=neg(t)
    return a,casemate

def percentile(values,x):
    if x is None or not values:return None
    l=bisect_left(values,x);r=bisect_right(values,x)
    return 100*(1+l+0.5*(r-l))/(len(values)+2)

def references(vehicles,candidates):
    ref=defaultdict(list)
    for i,c in candidates.items():
        if c is None or i not in vehicles:continue
        v=vehicles[i]
        for f,x in c['attrs'].items():
            if x is not None:ref[(v['level'],is_arty(v),f)].append(x)
    for a in ref.values():a.sort()
    return ref

def score(v,c,ref,primary):
    if primary not in PROFILES or is_arty(v)!=(primary=='artillery_support'):return None
    t=v['level'];domain=is_arty(v);lo,hi=MATCHMAKING[t]
    if t==4 and str(v.get('type')).lower()=='heavytank':lo,hi=3,5
    attrs=c['attrs']
    def component(f):
        x=attrs.get(f)
        peers=[percentile(ref.get((n,domain,f),()),x) for n in range(lo,hi+1)]
        valid=[p for p in peers if p is not None];return statistics.mean(valid) if valid else None
    def group(items):
        observed_weight=0;total=0;den=0
        for f,w in items:
            if f=='turret' and c['casemate']:continue
            if f=='bloom':
                vs=[component(k) for k in ('bloomm','bloomh','bloomt')];x=statistics.mean(vs) if all(p is not None for p in vs) else None
            else:x=component(f)
            total+=w*(50 if x is None else x);den+=w
            if x is not None:observed_weight+=w
        return (total/den,100*observed_weight/den) if den else (50,0)
    if domain:
        mobility,mc=group(GROUPS[2]); metrics={f:group(((f,100),)) for f,w in ARTILLERY if f!='mobility'};metrics['mobility']=(mobility,mc)
        result=sum(w*metrics[f][0] for f,w in ARTILLERY)/100;coverage=sum(w*metrics[f][1] for f,w in ARTILLERY)/100
        cats={f:x[0] for f,x in metrics.items()}
    else:
        groups=[group(g) for g in GROUPS];ws=PROFILES[primary]['weights'];result=sum(w*x[0] for w,x in zip(ws,groups))/100;coverage=sum(w*x[1] for w,x in zip(ws,groups))/100;cats=dict(zip(CATEGORIES,(x[0] for x in groups)))
    return dict(score=result,coverage=coverage,categories=cats,provisional=True,modules=c['modules'])

def best(v,options,ref,primary):
    scored=[(s,c) for c in options if (s:=score(v,c,ref,primary)) is not None and s['coverage']>=MIN_COVERAGE]
    return max(scored,key=lambda p:(p[0]['score'],p[0]['coverage'],signature(p[1]['modules']))) if scored else (None,None)

def rank(vehicles,configurations,primary,cancel=None):
    # A stock-reference seed selects one coherent representative per vehicle.
    # Then all actual candidate configurations are scored on the same upgraded
    # reference. No vehicle gets extra votes for having more module options.
    stock={i:next((c for c in configurations.get(i,()) if c.get('stock')),None) for i in vehicles}
    stock_ref=references(vehicles,stock)
    upgraded={}
    for i,v in vehicles.items():
        cache.check_cancel(cancel)
        if is_arty(v)==(primary=='artillery_support'):upgraded[i]=best(v,configurations.get(i,()),stock_ref,primary)[1]
    ref=references(vehicles,upgraded); results=[]
    for i,v in vehicles.items():
        cache.check_cancel(cancel)
        if is_arty(v)!=(primary=='artillery_support'):continue
        potential,_=best(v,configurations.get(i,()),ref,primary)
        natural=score(v,stock[i],stock_ref,primary) if stock[i] else None
        if potential:results.append(dict(id=i,name=v.get('userName') or v.get('name') or str(i),tier=v['level'],type=v.get('type'),potential=potential,natural=natural))
    results.sort(key=lambda r:(-r['potential']['score'],-r['potential']['coverage'],r['id']))
    return results,ref

# Bulk packed source adapter. Reads the same verified blocks as Research,
# including native fallback documents and split nested values.
def load_baseline(pack,reconciler,cancel=None,rows=None,full=False):
    if rows is None:
        from .research import section_rows
        rows=lambda name:section_rows(pack,name,cancel)
    headers={r['id']:r for r in rows('native_row_headers') if r.get('has_document') and r['category'] in ('vehicles','ammunition','configurations')}
    parts=defaultdict(dict);fallback={};needed=set()
    config_rows=[r for r in rows('data_config_records') if r.get('legality') in ('native_component_checks_passed_load_unverified','native_component_checks_passed') and r.get('native_row') in headers]
    defaults={r['vehicle_id']:r['stock_json'] for r in rows('data_automatic_defaults') if r.get('status')=='stock_default_rule_applied_extra_fake_turrets_not_observed'}
    needed.update(defaults.values())
    for r in rows('native_document_parts'):
        rid=r['row_id'];h=headers.get(rid)
        if h is None:continue
        k=json.loads(r['key_json']);cat=h['category']
        if (cat=='vehicles' and k=='identity') or (cat=='ammunition' and k=='descriptor') or (cat=='configurations' and k in ('modules','parameters','gun','chassis','shots','crew_bonuses','status','legality')):
            parts[rid][k]=r['value_id'];needed.add(r['value_id'])
    for r in rows('native_document_fallback'):
        if r['row_id'] in headers and r['row_id'] not in parts:fallback[r['row_id']]=r['value_id'];needed.add(r['value_id'])
    vals={r['id']:json.loads(r['value']) for r in rows('value_pool') if r['id'] in needed}
    # Resolve nested values in one pass to avoid thousands of random reads.
    nested={r['value_id']:r for r in rows('nested_values') if r['value_id'] in needed-vals.keys()}
    links=defaultdict(list);chunk_ids=set()
    for r in rows('nested_parts'):
        if r['value_id'] in nested:links[r['value_id']].append((r['ordinal'],r['chunk_id']));chunk_ids.add(r['chunk_id'])
    chunks={r['id']:r['chunk'] for r in rows('nested_chunks') if r['id'] in chunk_ids}
    for k,m in nested.items():
        ps=sorted(links[k]);raw=''.join(chunks[i] for _,i in ps).encode('utf-8')
        if [i for i,_ in ps]!=list(range(len(ps))) or len(raw)!=m['raw_bytes'] or hashlib.sha256(raw).hexdigest()!=m['raw_sha256']:raise ValueError('Invalid historical nested value')
        vals[k]=json.loads(raw)
    def document(rid):return obj(vals.get(fallback[rid])) if rid in fallback else {k:vals.get(x) for k,x in parts[rid].items()}
    vehicles={};stuns={}
    for rid,h in headers.items():
        cache.check_cancel(cancel)
        if h['category']=='vehicles':
            d=obj(document(rid).get('identity'));i=observed(d.get('intCD'))
            if type(i) is int and str(i)==h['identity']:vehicles[i]={k:observed(x) for k,x in d.items()}
        elif h['category']=='ammunition':
            i=int(h['identity']) if h['identity'].isdigit() else None;x=observed(obj(document(rid).get('descriptor')).get('hasStun'))
            if i is not None and type(x) is bool:stuns[i]=x
    edges=[(r['vehicle_id'],r['target']) for r in rows('data_research_edges') if r.get('status')=='observed_tuple']
    all_vehicles=vehicles
    vehicles=reachable(vehicles,edges)
    if full:vehicles={i:v for i,v in all_vehicles.items() if type(v.get('level')) is int and 1<=v['level']<=11 and str(v.get('type')).lower() in ('lighttank','mediumtank','heavytank','at-spg','spg')}
    configs=defaultdict(list);seen=defaultdict(set)
    for r in config_rows:
        cache.check_cancel(cancel)
        i=r['vehicle_id']
        if i not in vehicles:continue
        d=document(r['native_row']);m=obj(d.get('modules'));sig=signature(m)
        if not sig or sig in seen[i] or d.get('status')!='calculated' or not obj(d.get('parameters')) or any(number(x)!=0 for x in obj(d.get('crew_bonuses')).values()):continue
        seen[i].add(sig);a,case=attributes(d,stuns);configs[i].append(dict(modules=m,attrs=a,casemate=case,stock=signature(vals.get(defaults.get(i)))==sig,shell_id=obj(seq(d.get('shots'))[0]).get('shell_id') if seq(d.get('shots')) else None))
    return (vehicles,dict(configs),stuns,edges) if full else (vehicles,dict(configs),stuns)

class _Cancellation:
    def __init__(self,service,request):self.service=service;self.request=request;self.was_paused=False
    def is_set(self):
        self.was_paused=self.was_paused or self.service.paused()
        return self.was_paused or (self.request is not None and self.request.is_set())


class SuitabilityData:
    """One shared calculation at a time, detached from live catalogue/player
    locks. All disk/SQLite/ranking work is called from a core worker.
    """
    def __init__(self,catalogue,reconciler,garage):
        self.catalogue=catalogue;self.reconciler=reconciler;self.garage=garage;self.lock=threading.RLock()
        self.root=catalogue.root.parent;self.log=reconciler.log;self.generation=None;self.model=None;self.ranks={};self.base=None;self.base_sha=None;self.update_info={}
        self._probe_hint=None;self._entries=None;self.activity=lambda:None
        self._account_entries={}
    def paused(self):
        # Connector 0.1.12 exposes Outside garage for matchmaking/battle.
        # Do not infer a battle from a disconnected/offline saved account.
        return self.activity() in ('Outside garage','Starting','Waiting for account synchronisation')
    def _timing(self,code,start,message):
        self.log.debug('Suitability',code,message,duration_ms=round((time.monotonic()-start)*1000,2))
    def source_token(self,cancel=None,force=False):
        cache.check_cancel(cancel)
        # Pack generations are immutable, digest-named files. Read both
        # references and fence against a concurrent pointer activation below.
        pack,sha=self.catalogue.pack,self.catalogue.sha
        if pack is None:return None
        if pack.path.name!=str(sha)+'.qmpack':raise ValueError('Reference generation changing; retry')
        path=self.reconciler.path;stamp=cache.overlay_stamp(path)
        prior=self._probe_hint
        if not force and prior and prior[0:2]==(sha,stamp) and prior[3]==cache.game_stamp(prior[2]):
            return (sha,prior[4])
        start=time.monotonic();identity,game=cache.live_overlay(path,sha,cancel)
        if self.catalogue.pack is not pack or self.catalogue.sha!=sha:raise ValueError('Reference generation changed; retry')
        # The stamp belongs to the pre-read generation. If a writer changed
        # it during the query, the next probe repeats the cheap comparison.
        self._probe_hint=(sha,stamp,game,cache.game_stamp(game),identity)
        if force or not prior or prior[4]!=identity:self._timing('SUITABILITY_SOURCE',start,'Reference input fingerprint')
        return (sha,identity)
    def _garage_snapshot(self,account):
        snap=self.garage.snapshot(account)
        # The original current assessment used a second selected-inventory
        # snapshot to obtain performance. Keep that exact quality/identity
        # check, but use one coherent result for the account key and scoring.
        inv=snap.get('selected')
        if inv is not None:
            detail=self.garage.snapshot(account,inv)
            if detail.get('account')==snap.get('account') and detail.get('selected')==inv:snap=detail
            else:return detail
        return snap
    def _account_key(self,snap):
        inv=snap.get('selected');rows=snap.get('vehicles',[])
        row=next((r for r in rows if r['inventory_id']==inv),None);current=None
        if row:
            perf=obj(row.get('performance'));v=obj(row.get('configuration'))
            current=[row['tank_id'],obj(v.get('modules')),perf.get('parameters'),obj(perf.get('physics')).get('terrainResistance'),row.get('performance_quality')]
        # Exclude account revision, finance, XP, heartbeat, sampled_at, and
        # unrelated battle history. Quality changes can affect current labels.
        return cache.content_key([snap.get('account'),inv,[(r['inventory_id'],r['tank_id'],r['name']) for r in rows],current])
    def probe(self,account=None,cancel=None,force=False):
        if self.paused():return dict(paused=True)
        source=self.source_token(cancel,force)
        snap=self._garage_snapshot(account)
        return dict(reference=source,account_key=self._account_key(snap),account=snap.get('account'),paused=False)
    def _write_cache(self,name,identity,payload,cancel):
        cache.check_cancel(cancel);start=time.monotonic()
        try:cache.save_cache(self.root,name,identity,payload)
        except (OSError,ValueError,TypeError) as exc:
            self.log.debug('Suitability','SUITABILITY_CACHE_WRITE_FAILED',type(exc).__name__)
        else:self._timing('SUITABILITY_CACHE_WRITE',start,name+' cache saved')
    def _acquire(self,cancel):
        start=time.monotonic()
        while not self.lock.acquire(timeout=.05):cache.check_cancel(cancel)
        try:cache.check_cancel(cancel)
        except BaseException:self.lock.release();raise
        elapsed=time.monotonic()-start
        if elapsed>.001:self._timing('SUITABILITY_LOCK_WAIT',start,'Suitability worker serialization')
    def reference(self,primary,cancel=None):
        if primary not in PROFILES:raise ValueError('Unknown primary playstyle')
        cancel=_Cancellation(self,cancel)
        self._acquire(cancel)
        try:return self._reference(primary,cancel)
        finally:self.lock.release()
    def _reference(self,primary,cancel):
        from .qmpack import Pack
        token=self.source_token(cancel,force=True)
        if token is None:return None
        sha,identity=token;pack=self.catalogue.pack
        if pack is None or pack.path.name!=sha+'.qmpack':raise ValueError('Reference generation changed; retry')
        if self.generation!=token or self.model is None:
            # No shared lock is held while decoding the immutable pack, taking
            # an overlay snapshot, ranking, or writing derived cache files.
            detached=Pack(pack.path)
            if self.base_sha!=sha or self.base is None:
                start=time.monotonic();base_identity=[FORMULA_KEY,sha]
                base=cache.load_cache(self.root,'baseline',base_identity,cache.unpack_model)
                if base is None:
                    base=load_baseline(detached,self.reconciler,cancel,full=True)
                    self._timing('SUITABILITY_BASELINE',start,'Decoded reference scoring inputs')
                    self._write_cache('baseline',base_identity,cache.pack_model(base),cancel)
                else:self._timing('SUITABILITY_CACHE_HIT',start,'Derived baseline cache reused')
                self.base=base;self.base_sha=sha
            start=time.monotonic()
            proxy,captured=cache.detached_overlay(self.reconciler,detached,sha,cancel)
            if captured[0]!=identity:
                if proxy is not None:proxy.connect().close()
                raise ValueError('Reference input changed during snapshot; retry')
            if proxy is None:model,info=self.base,{'stale':True}
            else:
                try:model,info=effective_model(self.base,detached,proxy,cancel)
                finally:proxy.connect().close()
            self._timing('SUITABILITY_OVERLAY',start,'Detached effective scoring model')
            vehicles,configs,stuns,edges=model;tree=reachable(vehicles,edges)
            keys={domain:cache.rank_identity(tree,configs,domain,FORMULA_KEY) for domain in (False,True)}
            if self._entries is None:
                start=time.monotonic();self._entries=cache.load_cache(self.root,'rankings',FORMULA_KEY,cache.unpack_ranks) or {}
                if self._entries:self._timing('SUITABILITY_CACHE_HIT',start,'Persistent rankings loaded')
            entries={};changed=False
            for p in (primary,*(p for p in PROFILES if p!=primary)):
                cache.check_cancel(cancel);key=keys[p=='artillery_support'];old=self._entries.get(p)
                if old and old[0]==key and self._valid_rank(old,tree,configs,p):
                    rows,refs=old[1:];rows=[dict(r,name=tree[r['id']].get('userName') or tree[r['id']].get('name') or str(r['id'])) for r in rows]
                    if rows!=old[1]:changed=True
                else:
                    start=time.monotonic();rows,refs=rank(tree,configs,p,cancel)
                    self._timing('SUITABILITY_RANK',start,'Calculated '+p);changed=True
                entries[p]=(key,rows,refs)
            cache.check_cancel(cancel)
            if self.source_token(cancel,force=True)!=token:raise ValueError('Reference input changed during calculation; retry')
            if changed:self._write_cache('rankings',FORMULA_KEY,cache.pack_ranks(entries),cancel)
            cache.check_cancel(cancel)
            if self.source_token(cancel,force=True)!=token:raise ValueError('Reference input changed before publication; retry')
            self._entries=entries;self.ranks={p:(r,refs) for p,(_,r,refs) in entries.items()}
            self.model=model;self.generation=token;self.update_info=info;self._account_entries={}
        vehicles,configs,stuns,edges=self.model;tree=reachable(vehicles,edges)
        # Queue only the existing bounded targeted requests for the requested
        # role; do not expand the acquisition scope when warming other roles.
        if self.update_info.get('requests') and not self.update_info.get('main_pending'):
            requested=[t for t in self.update_info['requests'] if int(t['identity']) in tree and is_arty(tree[int(t['identity'])])==(primary=='artillery_support')]
            if requested:
                start=time.monotonic();self.reconciler.queue_suitability(requested,cancel,expected=token)
                self._timing('SUITABILITY_QUEUE_REFERENCE',start,'Bounded exact configuration requests')
        cache.check_cancel(cancel)
        return (vehicles,configs,stuns),self.ranks[primary]
    @staticmethod
    def _valid_rank(entry,tree,configs,primary):
        for r in entry[1]:
            i=r['id'];v=tree.get(i)
            if v is None or is_arty(v)!=(primary=='artillery_support') or r['tier']!=v['level'] or r['type']!=v['type']:return False
            opts=configs.get(i,[])
            if not any(c['modules']==r['potential']['modules'] for c in opts):return False
            stock=next((c for c in opts if c.get('stock')),None)
            if (r['natural'] is None)!=(stock is None) or stock is not None and stock['modules']!=r['natural']['modules']:return False
        return True
    def snapshot(self,primary,account=None,cancel=None):
        if primary not in PROFILES:raise ValueError('Unknown primary playstyle')
        if self.paused():return dict(paused=True)
        wrapped=_Cancellation(self,cancel)
        try:
            self._acquire(wrapped)
            try:return self._snapshot(primary,account,wrapped)
            finally:self.lock.release()
        except ValueError:
            if wrapped.was_paused:return dict(paused=True)
            raise
    def _snapshot(self,primary,account=None,cancel=None):
        value=self._reference(primary,cancel)
        if value is None:return dict(status='Reference catalogue unavailable',vehicles=[],destination=None,reference=None)
        model,(ranking,ref)=value;vehicles,configs,stuns=model
        tree=reachable(vehicles,self.model[3]);info=self.update_info;token=self.generation
        pending=sum(is_arty(tree[int(t['identity'])])==(primary=='artillery_support') for t in info.get('requests',[]) if int(t['identity']) in tree)
        unavailable=sum(is_arty(tree[i])==(primary=='artillery_support') for i in info.get('incomplete',set()) if i in tree)
        status='Provisional module-only estimates; load limits unverified'
        if info.get('stale'):status+='; historical reference / update not reconciled'
        if pending or unavailable:status+=f'; {pending} exact configurations awaiting refresh; {unavailable} affected vehicles incomplete'
        result=dict(status=status,vehicles=ranking,destination=ranking[0] if ranking else None,eligible=len(tree),configurations=sum(len(configs.get(i,[])) for i in tree),pending=pending,incomplete=unavailable,reference=token)
        try:
            start=time.monotonic();snap=self._garage_snapshot(account);account_key=self._account_key(snap)
            result['account_key']=account_key
            if snap.get('account') and (account is None or snap.get('account')==tuple(account)):
                inv=snap.get('selected');row=next((r for r in snap.get('vehicles',[]) if r['inventory_id']==inv),None)
                result['owned']=[dict(inventory_id=r['inventory_id'],tank_id=r['tank_id'],name=r['name']) for r in snap.get('vehicles',[])]
                result['selected']=inv;result['account']=snap.get('account')
                key=(token,primary,account_key)
                if row:
                    if key not in self._account_entries:
                        if len(self._account_entries)>=20:self._account_entries.clear()
                        self._account_entries[key]=self._current(primary,row['tank_id'],inv,snap['account'],value,snap=snap)
                        self._timing('SUITABILITY_CURRENT',start,'Selected vehicle assessment')
                    result['current']=self._account_entries[key]
        except (ValueError,OSError,sqlite3.Error):pass
        cache.check_cancel(cancel)
        if self.source_token(cancel,force=True)!=token:raise ValueError('Reference input changed before assessment publication; retry')
        return result
    def progression(self,primary,vehicle_id,required,available=(),cancel=None):
        if not isinstance(required,(list,tuple)) or not isinstance(available,(list,tuple)) or not all(type(i) is int and i>0 for i in (*required,*available)):raise ValueError('Invalid progression module IDs')
        value=self.reference(primary,cancel)
        if value is None:return None
        (vehicles,configs,stuns),(_,ref)=value;v=vehicles.get(vehicle_id)
        if v is None:return None
        options=configs.get(vehicle_id,[]);stock=next((c for c in options if c.get('stock')),None)
        if not stock:return None
        need=set(required);allowed=need|set(available)|set(signature(stock['modules']))
        choices=[c for c in options if need<=set(signature(c['modules']))<=allowed]
        result,_=best(v,choices,ref,primary)
        if result:result['configuration']='progression-required and available modules'
        return result
    def assess(self,primary,vehicle_id,modules=None,inventory_id=None,account=None,cancel=None):
        value=self.reference(primary,cancel)
        if value is None:return None
        (vehicles,configs,stuns),(_,ref)=value;v=vehicles.get(vehicle_id)
        if v is None:return None
        if inventory_id is not None:return self._current(primary,vehicle_id,inventory_id,account,value)
        sig=signature(modules)
        c=next((r for r in configs.get(vehicle_id,[]) if sig is not None and signature(r['modules'])==sig),None)
        return score(v,c,ref,primary) if c else None
    def _current(self,primary,vehicle_id,inventory_id,account,value,snap=None):
        (vehicles,configs,stuns),(_,ref)=value;v=vehicles.get(vehicle_id)
        if v is None:return None
        if snap is None:snap=self.garage.snapshot(account,inventory_id)
        if account is None or snap.get('account')!=tuple(account):return None
        row=next((r for r in snap.get('vehicles',[]) if r['inventory_id']==inventory_id and r['tank_id']==vehicle_id),None)
        if row is None:return None
        mounted=obj(row['configuration'].get('modules'));modules={k:obj(mounted.get(k)).get('intCD') for k in ('chassis','engine','radio','fuelTank')};modules['turrets']=[[obj(mounted.get('turret')).get('intCD'),obj(mounted.get('gun')).get('intCD')]]
        sig=signature(modules);c=next((r for r in configs.get(vehicle_id,[]) if sig is not None and signature(r['modules'])==sig),None)
        perf=obj(row.get('performance'));p=obj(perf.get('parameters'))
        if not p and c is None:return None
        if not p:
            result=score(v,c,ref,primary)
            if result:result.update(configuration='mounted modules only',quality='Actual performance unavailable')
            return result
        a=dict(c['attrs']) if c else {};current,case=attributes({'parameters':p},stuns)
        for f in ('view','still','moving','firecamo','power','speed','reverse','traverse','dpm','pen','alpha','accuracy','aim','hp','hull','turret','side','depression','guntraverse','arc','explosion'):
            if current.get(f) is not None:a[f]=current[f]
        tr=obj(perf.get('physics')).get('terrainResistance')
        if isinstance(tr,list) and len(tr)>=2 and all(number(x) is not None and x>0 for x in tr[:2]):a['terrain']=-(tr[0]+tr[1])/2
        result=score(v,dict(attrs=a,modules=modules,casemate=case if c is None else c['casemate']),ref,primary)
        if result:result.update(configuration='current observed parameters + module estimates',quality=row.get('performance_quality','missing'))
        return result


def context_candidates(ctx):
    """Exact native context, single turret group only. Never invent fit rules."""
    from itertools import product
    modules=obj(ctx.get('modules'));groups=seq(ctx.get('turret_groups'))
    if len(groups)!=1 or not isinstance(groups[0],list):return None
    pools=[]
    for cat in ('chassis','engines','radios','fuelTanks'):
        ids={observed(obj(x).get('compactDescr')) for x in seq(modules.get(cat))}
        ids={x for x in ids if type(x) is int and x>0}
        if not ids:return None
        pools.append(sorted(ids))
    tg=set()
    for t in groups[0]:
        t=obj(t);tid=observed(obj(t.get('turret')).get('compactDescr'))
        if type(tid) is not int or tid<=0:continue
        for g in seq(t.get('guns')):
            gid=observed(obj(g).get('compactDescr'))
            if type(gid) is int and gid>0:tg.add((tid,gid))
    if not tg or math.prod(map(len,pools))*len(tg)>1000:return None
    return [dict(chassis=a,engine=b,radio=c,fuelTank=d,turrets=[list(t)]) for a,b,c,d,t in product(*pools,sorted(tg))]


def effective_model(base,pack,reconciler,cancel=None):
    """Use the existing reconciled graph and exact config results. On a patch
    refresh only affected candidates via bounded, explicit suitability tasks.
    Until those are available do not call older attributes current.
    """
    from . import reference_apply
    vehicles,configs,stuns,edges=base
    if not reconciler.path.exists():return base,{'stale':True}
    vehicles=dict(vehicles);configs=dict(configs);stuns=dict(stuns);edges=list(edges)
    changed=set();components=set();shells=set();contexts={};removed=set();results={};requests=[];incomplete=set();blocked=set();main_pending=False
    with closing(reconciler.connect()) as db:
        meta=reconciler.active(db)
        if not meta or not reconciler.active(db,Path(meta['game'])):return base,{'stale':True}
        # Reuse the exact same effective records already used by Research.
        for cat,ident in db.execute("SELECT category,identity FROM effective_documents WHERE category IN ('vehicles','vehicle_context','research','ammunition')"):
            if cancel is not None and cancel.is_set():raise ValueError('Suitability read cancelled')
            if not ident.isdigit():continue
            mid=int(ident)
            d=reference_apply.read_document(db,pack,cat,ident,reconciler.baseline_document,reconciler.historical_value)
            if not d:continue
            doc,quality=d
            if cat=='vehicles':
                values={k:observed(v) for k,v in obj(doc.get('identity')).items()}
                if values.get('intCD')==mid:
                    if mid not in vehicles:changed.add(mid)
                    vehicles[mid]=values
            elif cat=='vehicle_context' and doc.get('vehicle_id')==mid:contexts[mid]=doc
            elif cat=='research':
                edges=[e for e in edges if e[0]!=mid]
                edges.extend((mid,r['target']) for r in seq(doc.get('edges')) if isinstance(r,dict) and r.get('status')=='observed_tuple' and type(r.get('target')) is int)
            elif cat=='ammunition':
                v=observed(obj(doc.get('descriptor')).get('hasStun'))
                if type(v) is bool:stuns[mid]=v
        for raw, in db.execute("SELECT row_key FROM effective_rows WHERE section='native_row_headers' AND row_json IS NULL"):
            h=pack.source_rows('native_row_headers',json.loads(raw),1)
            if h and h[0].get('category')=='vehicles' and str(h[0].get('identity')).isdigit():removed.add(int(h[0]['identity']))
        presentation={'name','userName','description','shortDescription','fullDescription','price','base_price','buyPrices','sellPrices','level','icon','image','userString'}
        for key,raw,status,data in db.execute('SELECT key,request,status,result FROM tasks'):
            task=json.loads(raw);cat=task.get('category');ident=task.get('identity')
            if cat=='configurations':
                sig=signature(task.get('modules'))
                if isinstance(ident,str) and ident.isdigit() and sig:results[(int(ident),sig)]=(status,json.loads(data) if data is not None else None)
                continue
            if status=='pending':main_pending=True
            if not isinstance(ident,str) or not ident.isdigit():continue
            fields=[r[0] for r in db.execute('SELECT field FROM task_needs WHERE task=?',(key,))]
            # Price, level and text updates do not trigger a hypothetical fit.
            if fields and all(f in presentation for f in fields):continue
            mid=int(ident)
            if cat=='vehicle_context':
                changed.add(mid)
                if status!='observed':blocked.add(mid)
            elif cat in ('guns','turrets','chassis','engines','radios','fuelTanks','fuel_tanks'):components.add(mid)
            elif cat=='ammunition':shells.add(mid)
        for i in removed:vehicles.pop(i,None);configs.pop(i,None)
        edges=[e for e in edges if not removed.intersection(e)]
        for i,cs in configs.items():
            if any(components.intersection(signature(c['modules']) or ()) or c.get('shell_id') in shells for c in cs):changed.add(i)
        tree=reachable(vehicles,edges)
        # Some current context records contain new vehicles not present in the
        # historical config list. Include only genuinely reachable identities.
        for i in tree:
            if i not in configs and i in contexts:changed.add(i)
        for i in sorted(changed):
            if cancel is not None and cancel.is_set():raise ValueError('Suitability read cancelled')
            if i not in vehicles:continue
            old=configs.get(i,[]);ctx=contexts.get(i);stock_sig=signature(ctx.get('stock_modules')) if ctx else next((signature(c['modules']) for c in old if c.get('stock')),None)
            choices=context_candidates(ctx) if ctx else [c['modules'] for c in old]
            configs[i]=[]
            if i in blocked or not choices or not stock_sig:
                incomplete.add(i);continue
            choices.sort(key=lambda m:(signature(m)!=stock_sig,signature(m)))
            for m in choices:
                sig=signature(m)
                status,data=results.get((i,sig),(None,None))
                if status=='observed' and isinstance(data,dict) and signature(data.get('modules'))==sig and data.get('status')=='calculated' and obj(data.get('parameters')) and not any(number(x)!=0 for x in obj(data.get('crew_bonuses')).values()):
                    a,case=attributes(data,stuns);shots=seq(data.get('shots'))
                    configs[i].append(dict(modules=m,attrs=a,casemate=case,stock=sig==stock_sig,shell_id=obj(shots[0]).get('shell_id') if shots else None))
                elif status in (None,'pending'):
                    requests.append(dict(category='configurations',identity=str(i),modules=m));incomplete.add(i)
                elif status!='rejected':incomplete.add(i)
        # Preserve existing ordinary reconciliation priority. Config requests
        # are only queued when all ordinary native updates have completed.
        info=dict(requests=requests,incomplete=incomplete,main_pending=main_pending)
    return (vehicles,configs,stuns,edges),info
