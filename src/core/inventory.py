"""Shared, read-only depot and installed loadout projection.

Account quantities, quotes and configuration come from one PlayerDB transaction.
Reference definitions are resolved lazily, and never replace account observations.
"""
import re, threading, time, copy
from .garage import obj, seq, positive, number, observed, config_row, context_module
from .crew import choose

CATEGORIES = {
    'OPTIONALDEVICE':('Equipment','equipment'),
    'SHELL':('Ammunition','ammunition'),
    'EQUIPMENT':('Consumables','consumables'),
    'BATTLE_BOOSTER':('Directives','boosters'),
    'PERSONAL_RESERVE':('Personal reserves',None),
    'CHASSIS':('Vehicle modules','chassis'),'TURRET':('Vehicle modules','turrets'),
    'GUN':('Vehicle modules','guns'),'ENGINE':('Vehicle modules','engines'),
    'FUEL_TANK':('Vehicle modules',None),'RADIO':('Vehicle modules','radios'),
    'CREW_BOOKS':('Crew items','crew_books'),'CREW_SKINS':('Crew items',None),
    'CUSTOMIZATION':('Customisation',None),'DEMOUNT_KIT':('Other',None),
    'RECERTIFICATION_FORM':('Crew items',None),'MENTORING_LICENSE':('Crew items',None),
    'LOOT_BOX':('Other',None),
}
GROUPS = ('Equipment','Ammunition','Consumables','Directives','Personal reserves','Vehicle modules','Crew items','Customisation','Other')
LOADOUTS = {'optDevices':'OPTIONALDEVICE','shells':'SHELL','consumables':'EQUIPMENT','battleBoosters':'BATTLE_BOOSTER'}
MODULES = {'gun':'GUN','turret':'TURRET','engine':'ENGINE','chassis':'CHASSIS','radio':'RADIO','fuelTank':'FUEL_TANK'}
# These are consumed/activated, not mounted on vehicle loadouts.
NON_MOUNTABLE = frozenset(('PERSONAL_RESERVE','CREW_BOOKS','DEMOUNT_KIT','RECERTIFICATION_FORM','MENTORING_LICENSE','LOOT_BOX'))
ITEM_ICON = re.compile(r'gui/maps/(?:icons/(?:artefact|shell|optionalDevice|equipment|battleBooster|boosters|booster|crewBooks|recertification|demountKit|mentoring_license|customization|quests|library|crewSkins)|shop/(?:boosters|artefacts))/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.png')

def count(v):
    return v if type(v) is int and v>=0 else None

def identity(k):
    if type(k) is int and 0<k<=0xffffffff:return k
    if isinstance(k,str) and re.fullmatch(r'[1-9][0-9]{0,9}',k) and int(k)<=0xffffffff:return int(k)
    return None

def money(v):
    if not isinstance(v,dict):return None
    # Null/unknown currencies are not silently translated to credits.
    clean={k:x for k,x in v.items() if isinstance(k,str) and number(x) and x>=0}
    return clean or None

def quote_sum(rows,quantity,quote,quality):
    totals={};unknown=0;valued=0
    for row in rows:
        n=row.get(quantity);p=row.get(quote)
        if n==0:continue
        if n is None or not p or not any(x>0 for x in p.values()) or row.get(quality) not in ('verified','saved'):
            unknown+=1;continue
        valued+=1
        for k,v in p.items():
            if v>0:totals[k]=totals.get(k,0)+v*n
    return dict(currencies=totals,unvalued_rows=unknown,valued_rows=valued)

def stock_rows(raw,cat):
    """Keep local customization type/id separate from compact descriptor ids."""
    if not isinstance(raw,dict):return {},False
    result={};valid=True
    if cat=='CUSTOMIZATION':
        for group,items in raw.items():
            if isinstance(items,dict):
                for key,n in items.items():
                    # Native ITEMS[type][item][bound vehicle] = count.
                    # Older captures may already contain a flattened count.
                    if isinstance(n,dict):
                        if any(count(x) is None for x in n.values()):valid=False;continue
                        n=sum(n.values())
                    if count(n) is None:valid=False;continue
                    if n:result[str(group)+':'+str(key)]=n
            elif count(items) is not None:
                if items:result[str(group)]=items
            else:valid=False
        return result,valid
    for k,n in raw.items():
        mid=identity(k)
        if mid is None or count(n) is None:valid=False;continue
        if n:result[mid]=n
    return result,valid

def item_name(item,default):
    value=obj(item).get('userName')
    return value if isinstance(value,str) and value.strip() else default

def slot_rows(v,field,cat):
    raw=v.get(field)
    if not isinstance(raw,list):return [],False
    result=[];valid=True
    for index,item in enumerate(raw):
        if item is None:
            result.append(dict(slot=index,category=cat,id=None,count=0,status='Empty'));continue
        mid=identity(obj(item).get('intCD'))
        n=count(obj(item).get('count')) if field=='shells' else 1
        slot=obj(item).get('slot_index')
        if mid is None or n is None or type(slot) is not int or slot!=index:
            valid=False;result.append(dict(slot=index,category=cat,id=None,count=None,status='Unavailable'));continue
        result.append(dict(slot=index,category=cat,id=mid,count=n,name=item_name(item,'Item '+str(mid)),status='Reported',image_resource=obj(item).get('image_resource')))
    return result,valid

class InventoryData:
    def __init__(self,player,catalogue,reconciler,garage):
        self.player,self.catalogue,self.reconciler,self.garage=player,catalogue,reconciler,garage
        self.lock=threading.RLock();self.cache={};self.generation=None
        self.shell_cache={};self.shell_generation=None

    def snapshot(self,account=None,inventory_id=None):
        if inventory_id is not None and not positive(inventory_id):raise ValueError('Invalid vehicle identity')
        s=self.player.garage_snapshot(account,include_depot=True)
        records=s.pop('records');s.pop('performance_revisions',None)
        if inventory_id is not None and account is not None and s['account']!=tuple(account):return None
        stock=choose(records,'depot/stock');details=choose(records,'depot/details')
        inventory=choose(records,'inventory');configuration=choose(records,'configurations')
        raw=obj(stock.get('value'));old=obj(obj(records.get('depot/stock')).get('value'))
        reserve_record=choose(records,'depot/personal_reserves');reserve_data=obj(reserve_record.get('value'))
        prices=obj(details.get('value'));quality={};counts={}
        for cat in CATEGORIES:
            source=raw.get(cat);q=stock.get('quality','missing')
            if cat=='LOOT_BOX':
                box=choose(records,'depot/loot_boxes');source=box.get('value');q=box.get('quality','missing')
                if raw.get('LOOT_BOX_status')!='ok' and q=='verified':q='stale'
            elif cat=='PERSONAL_RESERVE' and reserve_record:
                source=reserve_data.get('stock');q=reserve_record.get('quality','missing')
            elif source is None and isinstance(old.get(cat),dict):
                source=old[cat];q='stale'
            values,valid=stock_rows(source,cat)
            if not isinstance(source,dict):q='unavailable' if s.get('account') else 'missing'
            elif not valid:q='unverified'
            counts[cat]=values;quality[cat]=q
        # The native EQUIPMENT cache also includes the BATTLE_BOOSTER subset.
        # Never add the same units twice, even if a partial snapshot conflicts.
        for mid,n in counts['BATTLE_BOOSTER'].items():
            if mid in counts['EQUIPMENT']:
                if counts['EQUIPMENT'][mid]!=n:
                    quality['BATTLE_BOOSTER']='unverified';quality['EQUIPMENT']='unverified'
                counts['EQUIPMENT'].pop(mid)
        if quality['BATTLE_BOOSTER']!='verified' and quality['EQUIPMENT']=='verified':
            quality['EQUIPMENT']='unverified'
        tanks={v['inventory_id']:v for v in seq(inventory.get('value')) if isinstance(v,dict) and positive(v.get('inventory_id')) and positive(v.get('tank_id'))}
        cfg={}
        for v in seq(configuration.get('value')):
            inv=obj(v).get('inventory_id')
            if positive(inv) and inv in tanks:cfg[inv]=config_row(v,inv,tanks[inv]['tank_id'])
        vehicles={};mounted={};complete={c:inventory.get('quality')=='verified' and configuration.get('quality')=='verified' for c in CATEGORIES}
        tracked=set(LOADOUTS.values())|set(MODULES.values())
        for cat in CATEGORIES:
            if cat not in tracked:complete[cat]=False
        for inv,tank in tanks.items():
            v=cfg.get(inv,{});slots={}
            for field,cat in LOADOUTS.items():
                rows,ok=slot_rows(v,field,cat);slots[cat]=rows
                if not ok:complete[cat]=False
            for role,cat in MODULES.items():
                item=obj(v.get('modules')).get(role);mid=identity(obj(item).get('intCD'))
                if mid is None:complete[cat]=False;continue
                slots[cat]=[dict(slot=role,category=cat,id=mid,count=1,name=item_name(item,'Item '+str(mid)),status='Reported')]
            for cat,rows in slots.items():
                for r in rows:
                    mid=r.get('id')
                    if mid is None:continue
                    mounted.setdefault((cat,mid),[]).append(dict(vehicle_id=inv,vehicle=tank.get('name') or str(tank['tank_id']),slot=r['slot'],count=r['count'],name=r['name'],image_resource=r.get('image_resource')))
            vehicles[inv]=dict(id=inv,tank_id=tank['tank_id'],name=tank.get('name'),ammo_capacity=count(v.get('ammo_capacity')),slots=slots,setup_available=bool(v),
                               gun=obj(obj(v.get('modules')).get('gun')).get('intCD'),turret=obj(obj(v.get('modules')).get('turret')).get('intCD'))
        # If the directive subset was unavailable, a mounted directive's exact
        # identity can still disambiguate the shared stock entry (quality retained).
        for cat,mid in mounted:
            if cat=='BATTLE_BOOSTER' and mid in counts['EQUIPMENT']:
                counts[cat].setdefault(mid,counts['EQUIPMENT'].pop(mid))
                quality[cat]='unverified';quality['EQUIPMENT']='unverified'
        if inventory_id is not None and inventory_id not in vehicles:return None
        rows=[]
        for cat,(group,reference) in CATEGORIES.items():
            ids=set(counts[cat])|{mid for c,mid in mounted if c==cat}
            for mid in sorted(ids,key=str):
                linked=mounted.get((cat,mid),[])
                applicable=cat not in NON_MOUNTABLE
                installed=sum(x['count'] for x in linked) if linked or complete[cat] else (0 if not applicable else None)
                quantity=counts[cat].get(mid)
                if quantity is None and quality[cat]=='verified':quantity=0
                d=obj(obj(prices.get(cat)).get(str(mid)));item=obj(d.get('item'))
                if identity(item.get('intCD'))!=mid:item={}
                price_quality=details.get('quality','missing')
                if not item or count(d.get('count'))!=quantity or quality[cat]!='verified' or d.get('quote_status')=='unverified':price_quality='unverified'
                if not s.get('live') and price_quality=='verified':price_quality='saved'
                default=cat.replace('_',' ').title()+' '+str(mid)
                name=item_name(item,linked[0]['name'] if linked else default)
                reserve=obj(obj(reserve_data.get('details') if reserve_record else raw.get('personal_reserve_details')).get(str(mid))) if cat=='PERSONAL_RESERVE' else {}
                presentation=obj(obj(obj(raw.get('item_presentation')).get(cat)).get(str(mid)))
                if reserve:presentation=reserve
                if presentation:name=item_name(presentation,name)
                if not isinstance(name,str) or not name.strip():name=default
                icon=item.get('image_resource') or presentation.get('image_resource') or (linked[0].get('image_resource') if linked else None)
                rows.append(dict(category=cat,group=group,reference=reference,id=mid,name=name,depot=quantity,mounted=installed,
                                 mounted_applicable=applicable,mounted_complete=complete[cat] or not applicable,total=quantity+installed if quantity is not None and installed is not None and (complete[cat] or not applicable) and quality[cat]=='verified' else None,
                                 stock_quality=quality[cat],price_quality=price_quality,buy=money(item.get('buy')),default_buy=money(item.get('default_buy')),sell=money(item.get('sell')),vehicles=linked,reserve=reserve,presentation=presentation or {k:item[k] for k in ('description',) if k in item},image_resource=icon))
        rows.sort(key=lambda r:(r['group'],r['name'].casefold(),str(r['id'])))
        totals=quote_sum(rows,'depot','sell','price_quality')
        totals['complete']=not totals['unvalued_rows'] and all(q=='verified' for q in quality.values())
        totals['saved']=not s.get('live')
        # Installed value is a reported-price subtotal, not a liquidation estimate.
        mounted_totals=quote_sum(rows,'mounted','sell','price_quality')
        mounted_totals['complete']=False
        mounted_totals['saved']=not s.get('live')
        by_key={(r['category'],r['id']):r for r in rows}
        for v in vehicles.values():
            v['replacement']={}
            for cat,slots in v['slots'].items():
                priced=[]
                for slot in slots:
                    if slot.get('id') is None:
                        if slot['count'] is None:priced.append({'quantity':None})
                        continue
                    row=by_key.get((cat,slot['id']),{})
                    priced.append(dict(quantity=slot['count'],buy=row.get('buy'),price_quality=row.get('price_quality')))
                total=quote_sum(priced,'quantity','buy','price_quality')
                total['complete']=not total['unvalued_rows'] and v['setup_available'] and configuration.get('quality')=='verified'
                total['saved']=not s.get('live')
                v['replacement'][cat]=total
        return dict(s,rows=rows,vehicles=vehicles if inventory_id is None else {inventory_id:vehicles[inventory_id]},stock_quality=quality,
                    configuration_quality=configuration.get('quality','missing'),observed=stock.get('observed'),
                    depot_value=totals,mounted_value=mounted_totals,reference_token=(self.catalogue.sha,repr(self.reconciler.status())))

    def reference(self,category,mid,tank=None,gun=None,turret=None,image_resource=None):
        if category not in CATEGORIES:return {'quality':'unavailable'}
        cat=CATEGORIES[category][1]
        if not cat or not positive(mid):return {'quality':'missing','image':self.item_image(mid,image_resource)}
        with self.catalogue.lock,self.lock:
            generation=(self.catalogue.sha,repr(self.reconciler.status()))
            if generation!=self.generation:self.cache.clear();self.generation=generation
            key=(category,mid)
            if key in self.cache:result=dict(self.cache[key])
            else:
                data,q=self.garage.native(cat,mid)
                ident=obj(data.get('identity'))
                if observed(ident.get('intCD'))!=mid:return {'quality':'missing','id':mid,'image':self.item_image(mid,image_resource)}
                desc=obj(data.get('descriptor'));rules=obj(data.get('rules'))
                fields={k:observed(v) for k,v in desc.items() if observed(v) is not None}
                rules={k:observed(v) for k,v in rules.items() if observed(v) is not None}
                result=dict(id=mid,name=observed(ident.get('userName')) or observed(ident.get('name')),
                            description=observed(ident.get('fullDescription')) or observed(ident.get('shortDescription')),
                            quality=q,fields=fields,rules=rules,kpi=data.get('kpi'),level_range=data.get('vehicle_level_range'),
                            base_buy=money(data.get('base_buy')),base_sell=money(data.get('base_sell')))
                if len(self.cache)>=128:self.cache.pop(next(iter(self.cache)))
                self.cache[key]=dict(result)
            if category=='SHELL' and positive(tank) and positive(gun) and positive(turret):
                shots,cq=self.shell_context(tank,gun,turret)
                matches=[x for x in shots if obj(x).get('shell_id')==mid]
                if len(matches)==1:
                    result['shot']={k:observed(v) for k,v in obj(matches[0].get('shot')).items() if observed(v) is not None}
                    result['context_shell']={k:observed(v) for k,v in obj(matches[0].get('shell')).items() if observed(v) is not None}
                    result['context_quality']=cq
        result['image']=self.item_image(mid,image_resource)
        return result

    def item_image(self,mid,resource):
        return self.garage.local_image([resource],'inventory-images',str(mid)+'\0'+resource) if isinstance(resource,str) and ITEM_ICON.fullmatch(resource) else None

    def shell_context(self,tank,gun,turret):
        # Cache only the small exact gun/turret projection, not entire vehicle records.
        # Bound age and size, and fence by reference generation and game version.
        from .foundation import Settings
        from pathlib import Path
        with self.catalogue.lock,self.lock:
            game=Settings(self.garage.root).values['game_path'];version=Path(game)/'version.xml' if game else None
            try:marker=version.stat().st_mtime_ns if version else None
            except OSError:marker=None
            generation=(self.catalogue.sha,repr(self.reconciler.status()),game,marker)
            if generation!=self.shell_generation:self.shell_cache.clear();self.shell_generation=generation
            key=(tank,gun,turret);now=time.monotonic();cached=self.shell_cache.get(key)
            if cached and now-cached[0]<120:return copy.deepcopy(cached[1])
            ctx,q=self.garage.native('vehicle_context',tank)
            if ctx.get('vehicle_id')!=tank:return [],'unavailable'
            shots=seq(context_module(ctx,'gun',gun,turret).get('shots'))
            value=(shots,q)
            if shots and q not in ('stale','unavailable','not_reconciled'):
                if len(self.shell_cache)>=32:self.shell_cache.pop(next(iter(self.shell_cache)))
                self.shell_cache[key]=(now,copy.deepcopy(value))
            return value

    def fit(self,tank,category,gun=None,turret=None):
        if not positive(tank) or category not in ('OPTIONALDEVICE','EQUIPMENT','SHELL'):raise ValueError('Invalid fitting request')
        if category=='SHELL':
            if not positive(gun) or not positive(turret):return {'quality':'unavailable','items':{}}
            shots,q=self.shell_context(tank,gun,turret)
            return dict(quality=q,items={x['shell_id']:[dict(slot=i,allowed=True)] for i,x in enumerate(shots) if isinstance(x,dict) and positive(x.get('shell_id'))})
        # Existing compact fit profiles are historical native stock-vehicle
        # observations. Never describe them as verified current configuration.
        with self.catalogue.lock:
            profiles=self.reconciler.source('fit_vehicle_profiles',tank,2) or []
            if len(profiles)!=1:return {'quality':'unavailable','items':{}}
            pid=profiles[0].get('profile_id')
            if not positive(pid):return {'quality':'unavailable','items':{}}
            rows=self.reconciler.source('fit_profile_entries',pid,1000) or []
            if len(rows)>=1000:return {'quality':'unavailable','items':{}}
            items={}
            for r in rows:
                if r.get('category')==CATEGORIES[category][1] and positive(r.get('item_id')) and type(r.get('slot')) is int and r.get('allowed') in (0,1):
                    items.setdefault(r['item_id'],[]).append(dict(slot=r['slot'],allowed=bool(r['allowed']),reason=r.get('reason')))
            return dict(quality='historical_stock_observation',items=items)
