"""Account-scoped read-only research graph and cost calculation.

The private catalogue supplies definitions; the player database supplies actual
unlocks and quotes. Never spend XP, infer a missing prerequisite, or write game
state. Historical prices/edges are labelled, not advertised as live quotes.
"""
from __future__ import annotations
import json, threading, time
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from .foundation import Settings
from .garage import obj, seq, observed, NATIONS, CLASSES
from .inventory import identity, count, money
from .qmpack import open_pack, decode
from . import reference_apply

CATEGORIES=('vehicles','chassis','turrets','guns','engines','radios','fuelTanks','fuel_tanks')
STOCK={'chassis':'CHASSIS','turrets':'TURRET','guns':'GUN','engines':'ENGINE','radios':'RADIO','fuelTanks':'FUEL_TANK','fuel_tanks':'FUEL_TANK'}
LIMIT=16

def section_rows(pack,name,cancel=None):
    if name not in pack.sections:return
    sid,cols,_,_,_=pack.sections[name]
    with closing(open_pack(pack.path)) as db:
        for n,codec,size,rh,dh,blob in db.execute('SELECT row_count,codec,raw_bytes,raw_sha256,row_sha256,payload FROM blocks WHERE section=? ORDER BY ordinal',(sid,)):
            if cancel is not None and cancel.is_set():raise ValueError('Research read cancelled')
            for row in decode(codec,n,size,rh,dh,blob,len(cols)):yield dict(zip(cols,row))

def ids(v):
    return {i for x in seq(v) if (i:=identity(x)) is not None}

def item(cat,mid,doc,quality):
    d=obj(doc);a=obj(d.get('identity'))
    def val(k):return observed(a.get(k))
    n=val('nationID');name=val('userName') or val('name')
    return dict(id=mid,category=cat,name=name if isinstance(name,str) and name else 'ID '+str(mid),
                internal=val('name'),tier=count(val('level')),nation=NATIONS[n] if type(n) is int and 0<=n<len(NATIONS) else 'Unknown',
                vehicle_class=CLASSES.get(val('type'),'Unknown'),premium=val('isPremium'),collectible=val('isCollectible'),reward=val('isSpecial') if val('isSpecial') is not None else val('isReward'),
                price=money(d.get('base_buy')),quality=quality)

def edge(source,target,xp,requirements,quality,quote=None):
    a,b=identity(source),identity(target);xp=count(xp)
    if a is None or b is None or a==b or xp is None or not isinstance(requirements,list):return None
    req=[identity(x) for x in requirements]
    if any(x is None for x in req):return None
    return dict(source=a,target=b,xp=xp,requires=sorted(set(req)-{a}),quality=quality,quote=obj(quote))

def baseline_graph(pack,reconciler,cancel=None):
    """Decode relevant packed sections once, without N+1 catalogue queries."""
    headers={};edges=[];compat=defaultdict(set);parts={};needed=set()
    for r in section_rows(pack,'native_row_headers',cancel):
        cat=r.get('category');mid=identity(r.get('identity'))
        if cat in CATEGORIES and mid is not None and r.get('has_document'):
            headers[r['id']]=(cat,mid)
    for r in section_rows(pack,'native_document_parts',cancel):
        if r['row_id'] in headers:
            key=json.loads(r['key_json'])
            if key in ('identity','base_buy'):
                parts.setdefault(r['row_id'],{})[key]=r['value_id'];needed.add(r['value_id'])
    raw_edges=[]
    for r in section_rows(pack,'data_research_edges',cancel):
        if r.get('status')=='observed_tuple':
            raw_edges.append(r)
            if type(r.get('prerequisites_json')) is int:needed.add(r['prerequisites_json'])
    defaults={}
    for r in section_rows(pack,'data_automatic_defaults',cancel) if pack.rule('master.rule.research') else ():
        if r.get('status')=='stock_default_rule_applied_extra_fake_turrets_not_observed' and type(r.get('ids_json')) is int:
            defaults[r['vehicle_id']]=r['ids_json'];needed.add(r['ids_json'])
    vals={}
    for r in section_rows(pack,'value_pool',cancel):
        if r['id'] in needed:vals[r['id']]=json.loads(r['value'])
    for k in needed-vals.keys():
        try:vals[k]=reconciler.historical_value(pack,k)
        except (ValueError,KeyError,TypeError):pass
    items={}
    for rid,(cat,mid) in headers.items():
        d={k:vals.get(v) for k,v in parts.get(rid,{}).items()}
        items[mid]=item(cat,mid,d,'historical')
    for mid,k in defaults.items():
        if mid in items:items[mid]['automatic_defaults']=sorted(ids(vals.get(k)))
    for r in raw_edges:
        req=r.get('prerequisites_json')
        if type(req) is int:req=vals.get(req)
        elif isinstance(req,str):
            try:req=json.loads(req)
            except ValueError:req=None
        e=edge(r.get('vehicle_id'),r.get('target'),r.get('xp'),req,'historical')
        if e is not None:edges.append(e)
    for r in section_rows(pack,'module_links',cancel):
        a,b=identity(r.get('vehicle_id')),identity(r.get('module_id'))
        if a and b:compat[a].add(b)
    return items,edges,compat

def merge_graph(pack,reconciler,base,cancel=None):
    """Current reconciled documents replace corresponding historical sources."""
    items,edges,compat=base
    items=dict(items);edges=list(edges);compat={k:set(v) for k,v in compat.items()}
    if not reconciler.path.exists():return items,edges,compat
    with reconciler.lock,closing(reconciler.connect()) as db:
        meta=reconciler.active(db)
        if not meta or not reconciler.active(db,Path(meta['game'])):return items,edges,compat
        updates=list(db.execute("SELECT category,identity FROM effective_documents WHERE category IN ('vehicles','chassis','turrets','guns','engines','radios','fuelTanks','fuel_tanks','research')"))
        for cat,raw in updates:
            if cancel is not None and cancel.is_set():raise ValueError('Research read cancelled')
            mid=identity(raw)
            if mid is None:continue
            doc=reference_apply.read_document(db,pack,cat,raw,reconciler.baseline_document,reconciler.historical_value)
            if not doc:continue
            data,quality=doc
            if cat=='research':
                # An unresolved updated graph is not a licence to keep old edges
                # and call them current.
                edges=[e for e in edges if e['source']!=mid]
                if mid in items:items[mid]=dict(items[mid],automatic_defaults=[])
                for r in seq(obj(data).get('edges')):
                    if isinstance(r,dict) and r.get('status')=='observed_tuple':
                        e=edge(mid,r.get('target'),r.get('xp'),r.get('prerequisites'),quality)
                        if e:edges.append(e)
            else:items[mid]=item(cat,mid,data,quality)
        # A removed reference identity must not be silently resurrected.
        for encoded, in db.execute("SELECT row_key FROM effective_rows WHERE section='native_row_headers' AND row_json IS NULL"):
            # Header tombstones are keyed by historical row ID. Resolve only
            # the affected row, not the entire catalogue.
            rid=json.loads(encoded)
            old=pack.source_rows('native_row_headers',rid,1)
            if old and old[0].get('category') in CATEGORIES:
                mid=identity(old[0].get('identity'))
                if mid:items.pop(mid,None);edges=[e for e in edges if mid not in (e['source'],e['target'])]
    return items,edges,compat

def select_record(records,key):
    b=obj(records.get(key));p=obj(records.get(key+'.partial'))
    return p if p.get('quality')=='unverified' and p.get('value') is not None and p.get('revision',0)>=b.get('revision',0) else b

def projection(snap,graph,include_free=False):
    items0,edges0,compat=graph
    items={k:dict(v) for k,v in items0.items()};edges=[dict(e) for e in edges0]
    records=snap.get('records',{})
    unlock=select_record(records,'research/unlocks');u=obj(unlock.get('value'))
    known=unlock.get('quality')=='verified' and isinstance(u.get('unlocked_item_ids'),list) and isinstance(u.get('initial_unlocks'),list)
    unlocked=ids(u.get('unlocked_item_ids'))|ids(u.get('initial_unlocks'))|ids(u.get('unlocked_vehicle_ids'))|ids(u.get('unlocked_module_ids'))
    inventory=select_record(records,'inventory');configs=select_record(records,'configurations')
    owned={};xp={};mounted=defaultdict(set)
    for r in seq(inventory.get('value')):
        if not isinstance(r,dict):continue
        mid,inv=identity(r.get('tank_id')),identity(r.get('inventory_id'))
        if mid and inv:
            owned[mid]=inv
            if inventory.get('quality')=='verified':xp[mid]=count(r.get('combat_xp'))
            items.setdefault(mid,dict(id=mid,category='vehicles',name=r.get('name') or 'ID '+str(mid),tier=r.get('tier'),quality='account'))
    for k,v in obj(u.get('vehicle_xp')).items():
        mid=identity(k)
        if mid and count(v) is not None and unlock.get('quality')=='verified':xp.setdefault(mid,v)
    for r in seq(configs.get('value')):
        if not isinstance(r,dict):continue
        mid=identity(r.get('intCD') or r.get('tank_id'))
        if mid in owned and identity(r.get('invID') or r.get('inventory_id'))==owned[mid]:
            for v in obj(r.get('modules')).values():
                m=identity(obj(v).get('intCD'))
                if m:mounted[mid].add(m)
    # Native owned path observations bind exact source and prerequisite set.
    # Replace the entire source only when the section is verified.
    paths=select_record(records,'research/owned_paths');p=obj(paths.get('value'))
    if paths.get('quality')=='verified':
        for raw,path in obj(p.get('owned_vehicle_paths')).items():
            inv=identity(raw);source=identity(obj(path).get('vehicle_id'))
            if source not in owned or owned[source]!=inv or not isinstance(path.get('edges'),list):continue
            local=[]
            for r in path['edges']:
                if not isinstance(r,dict):continue
                e=edge(source,r.get('target_id'),r.get('xp_raw'),r.get('prerequisite_ids'),'account observed',r.get('target'))
                if e:local.append(e)
            if len(local)==len(path['edges']):
                edges=[e for e in edges if e['source']!=source]+local
            if count(path.get('combat_xp')) is not None:xp[source]=path['combat_xp']
    stock=select_record(records,'depot/stock');stock_data=obj(stock.get('value'))
    f=select_record(records,'finance/free_xp');free=count(f.get('value')) if f.get('quality')=='verified' else None
    unlocked|=set(owned)
    for v in mounted.values():unlocked|=v
    for e in edges:
        a,b=e['source'],e['target'];q=e['quote']
        if b not in items:
            items[b]=dict(id=b,category='vehicles' if q.get('item_type_name')=='vehicle' else 'unknown',name=q.get('userName') or 'ID '+str(b),quality='unresolved')
        if isinstance(q.get('userName'),str) and q['userName']:items[b]['name']=q['userName']
        cost=count(q.get('blueprint_adjusted_xp'))
        e['adjusted_xp']=cost if cost is not None and cost<=e['xp'] else None
        e['effective_xp']=e['adjusted_xp'] if e['adjusted_xp'] is not None else e['xp']
        e['purchase_price']=money(q.get('personal_discount_price')) or money(q.get('buy')) or items[b].get('price')
        e['price_quality']='account observed' if money(q.get('personal_discount_price')) or money(q.get('buy')) else items[b].get('quality','unknown')
        e['available']=known and a in unlocked and all(x in unlocked for x in e['requires'])
        e['combat_xp']=xp.get(a)
        e['remaining_xp']=max(0,e['effective_xp']-xp[a]) if xp.get(a) is not None else None
        e['free_xp_used']=min(free,e['remaining_xp']) if include_free and free is not None and e['remaining_xp'] is not None else 0 if not include_free else None
        e['outstanding_xp']=max(0,e['remaining_xp']-e['free_xp_used']) if e['remaining_xp'] is not None and e['free_xp_used'] is not None else None
        if b in unlocked:e['remaining_xp']=0;e['free_xp_used']=0;e['outstanding_xp']=0
    incoming=defaultdict(list);outgoing=defaultdict(list)
    for e in edges:incoming[e['target']].append(e);outgoing[e['source']].append(e)
    mounted_all=set().union(*mounted.values()) if mounted else set()
    for mid,r in items.items():
        cat=r['category'];r['owned']=mid in owned if cat=='vehicles' else None
        r['depot']=None
        if cat in STOCK and stock.get('quality')=='verified' and isinstance(stock_data.get(STOCK[cat]),dict):
            r['depot']=count(stock_data[STOCK[cat]].get(str(mid),stock_data[STOCK[cat]].get(mid,0)))
            r['owned']=mid in mounted_all or (r['depot'] or 0)>0
        r['mounted']=mid in mounted_all
        r['researched']=True if mid in unlocked else False if known else None
        r['status']='Owned' if cat=='vehicles' and mid in owned else 'Mounted' if r['mounted'] else 'Researched' if mid in unlocked else 'Unknown' if not known else 'Available' if any(e['available'] for e in incoming[mid]) else 'Locked prerequisites' if incoming[mid] else 'No recorded research route'
        r['incoming']=len(incoming[mid]);r['combat_xp']=xp.get(mid)
        prices=[e['purchase_price'] for e in incoming[mid] if e['price_quality']=='account observed' and e['purchase_price']]
        if prices and all(p==prices[0] for p in prices):r['price']=prices[0];r['price_quality']='account observed'
    return dict(account=snap.get('account'),accounts=snap.get('accounts',[]),live=snap.get('live'),revision=snap.get('revision'),
                quality=unlock.get('quality','missing'),known=known,items=items,edges=edges,owned=owned,unlocked=sorted(unlocked),
                xp=xp,free_xp=free,include_free=bool(include_free),mounted={k:sorted(v) for k,v in mounted.items()},
                compatibility={k:sorted(v) for k,v in compat.items()})

def plans_for(data,target):
    """Bounded topological alternatives; global unlocks charged at most once.

    The search enumerates routes using exact recorded edges, not a fabricated
    unlock for a missing prerequisite. A bounded result is explicitly labelled.
    """
    target=identity(target)
    if target is None:raise ValueError('Invalid research target')
    if not data.get('known'):return dict(routes=[],reason='Verified unlock snapshot required',limited=False)
    unlocked=set(data['unlocked']);items=data['items'];by=defaultdict(list)
    for e in data['edges']:by[e['target']].append(e)
    limited=False;work=0
    def granted(p):
        done={x['target'] for x in p}
        for v in list(done):done.update(items.get(v,{}).get('automatic_defaults',[]))
        return done
    def solve(t,done,trail):
        nonlocal limited,work
        work+=1
        if work>20000 or len(trail)>80:limited=True;return []
        if t in done:return [()]
        if t in trail:return []
        options=[]
        for e in sorted(by[t],key=lambda r:(r['effective_xp'],r['source'])):
            current=[()]
            for req in [e['source']]+e['requires']:
                next_rows=[]
                for partial in current:
                    have=done|granted(partial)
                    for extra in solve(req,have,trail|{t}):
                        next_rows.append(partial+extra)
                current=trim(next_rows)
                if not current:break
            for partial in current:options.append(partial+(e,))
        return trim(options)
    def trim(options):
        nonlocal limited
        unique={}
        for p in options:
            k=tuple((e['source'],e['target'],e['xp'],tuple(e['requires'])) for e in p)
            unique.setdefault(k,p)
        rows=sorted(unique.values(),key=lambda p:(sum(e['effective_xp'] for e in p),len(p)))
        if len(rows)>LIMIT:limited=True
        return rows[:LIMIT]
    options=solve(target,unlocked,set());out=[]
    for option in options:
        by_source=defaultdict(int);raw=0;adjusted=0;unknown_quotes=0
        for e in option:
            by_source[e['source']]+=e['effective_xp'];raw+=e['xp'];adjusted+=e['effective_xp']
            if items.get(e['target'],{}).get('category')=='vehicles' and e['adjusted_xp'] is None:unknown_quotes+=1
        remaining={};missing=[]
        for source,total in by_source.items():
            balance=data['xp'].get(source)
            if balance is None and source not in unlocked:balance=0 # not yet researched; future source
            if balance is None:missing.append(source)
            remaining[source]=None if balance is None else max(0,total-balance)
        free=data['free_xp'] if data['include_free'] else 0
        deficit=None if missing else sum(remaining.values())
        used=min(deficit,free) if deficit is not None and free is not None else None
        purchases={e['source'] for e in option if e['source'] not in data['owned']}
        if items.get(target,{}).get('category')=='vehicles' and target not in data['owned']:purchases.add(target)
        # Research does not require buying every researched module. Vehicle
        # purchases are listed separately; not an equipment/preparation budget.
        price={};missing_prices=[]
        for mid in sorted(purchases):
            p=items.get(mid,{}).get('price')
            if not p:missing_prices.append(mid);continue
            for currency,v in p.items():price[currency]=price.get(currency,0)+v
        out.append(dict(steps=list(option),raw_xp=raw,scenario_xp=adjusted,unknown_discount_count=unknown_quotes,
                        source_costs=dict(by_source),source_remaining=remaining,missing_xp_sources=missing,
                        remaining_xp=deficit,free_xp_used=used,outstanding_xp=None if used is None else deficit-used,
                        purchases=sorted(purchases),purchase_prices=price,missing_prices=missing_prices,
                        quality='account quotes with historical/undiscounted fallback' if any(e['quality']!='account observed' or e['adjusted_xp'] is None for e in option) else 'account observed'))
    return dict(routes=out,reason=None if out else 'No complete recorded route; unresolved prerequisite or source',limited=limited)

class ResearchData:
    def __init__(self,root,player,catalogue,reconciler,garage):
        self.root=Path(root);self.player=player;self.catalogue=catalogue;self.reconciler=reconciler;self.garage=garage
        self.lock=threading.RLock();self.base_key=None;self.base=None;self.graph_key=None;self.graph=None
    def reference(self,cancel=None):
        pack=self.catalogue.pack
        if pack is None:return {},[],{}
        key=self.catalogue.sha
        with self.lock:
            if key!=self.base_key:
                self.base=baseline_graph(pack,self.reconciler,cancel);self.base_key=key;self.graph_key=None
            game=Settings(self.root).values['game_path']
            def stamp(p):
                try:return p.stat().st_mtime_ns
                except OSError:return None
            token=(key,repr(self.reconciler.status()),stamp(self.reconciler.path),game,stamp(Path(game)/'version.xml') if game else None)
            if token!=self.graph_key:
                self.graph=merge_graph(pack,self.reconciler,self.base,cancel)
                if self.catalogue.sha!=key:raise ValueError('Research reference changed')
                self.graph_key=token
            return self.graph
    def snapshot(self,account=None,inventory_id=None,cancel=None):
        # The same account transaction includes research, ownership and balances.
        snap=self.player.garage_snapshot(account,inventory_id,include_depot=True,include_research=True)
        graph=self.reference(cancel)
        data=projection(snap,graph,Settings(self.root).flag('include_free_xp'))
        if self.catalogue.sha!=self.base_key and self.catalogue.pack is not None:raise ValueError('Reference changed')
        if data.get('account')!=self.player.garage_snapshot(account).get('account'):raise ValueError('Account changed')
        data['reference_quality']=self.reconciler.status()
        data['catalogue']=self.catalogue.sha
        data['input_token']=repr((data['account'],data['known'],data['unlocked'],sorted(data['xp'].items()),data['free_xp'],data['include_free'],self.graph_key,[(e['source'],e['target'],e['xp'],e['requires'],e['adjusted_xp'],e['purchase_price']) for e in data['edges'] if e['quality']=='account observed']))
        if inventory_id is not None:
            tank=next((k for k,v in data['owned'].items() if v==inventory_id),None)
            data['vehicle']=tank
        return data
    def path(self,account,target,cancel=None):
        s=self.snapshot(account,cancel=cancel)
        if account is not None and tuple(account)!=s.get('account'):raise ValueError('Account changed')
        result=plans_for(s,target)
        result.update(account=s['account'],revision=s['revision'],target=target,items=s['items'],include_free=s['include_free'],catalogue=s['catalogue'],input_token=s['input_token'])
        return result
    def image(self,tank):
        graph=self.reference();r=graph[0].get(identity(tank),{})
        if r.get('category')!='vehicles':return None
        return self.garage.image(r.get('internal'))
