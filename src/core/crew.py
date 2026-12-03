"""Read-only Crew service. All vehicle and roster views share this projection."""
import re,threading
from .garage import obj,seq,positive,number,observed,config_row,NATIONS
ROLES={'commander':'Commander','gunner':'Gunner','driver':'Driver','radioman':'Radio operator','loader':'Loader'}
def count(x):return x if type(x) is int and 0<=x<=10000 else None
def level(x):return x if number(x) and 0<=x<=100 else None
def efficiency(x):
    # Native skillsEfficiency is a fraction; -1 explicitly means untrained.
    return 100*x if number(x) and 0<=x<=1 else None
def role(x):return ROLES.get(x,x if isinstance(x,str) else 'Unknown') if isinstance(x,str) else 'Unknown'
def choose(records,key):
    base=obj(records.get(key));partial=obj(records.get(key+'.partial'))
    return partial if partial.get('quality')=='unverified' and partial.get('value') is not None and partial.get('revision',0)>=base.get('revision',0) else base
def skill(s,role_key,kind,index,free=None,progress=None,status=None):
    name=obj(s).get('name');pct=level(obj(s).get('level'))
    if pct is None:pct=level(progress)
    return dict(role=role(role_key),kind=kind,slot=index+1,key=name if isinstance(name,str) else None,level=pct,free=free,
                status=status or ('Trained' if pct==100 else 'Training' if pct is not None else 'Unknown'))
def perk_slots(c):
    primary=c.get('role');selected=c.get('skills');out=[]
    if isinstance(selected,list):
        free_names=c.get('freeSkillsNames');free_count=count(c.get('selectedFreeSkillsCount'))
        for i,s in enumerate(selected):
            key=obj(s).get('name')
            free=(key in free_names) if isinstance(free_names,list) and key else i<free_count if free_count is not None else None
            out.append(skill(s,primary,'Primary',i,free))
        maximum=count(c.get('maxSkillsCount'));new=c.get('newSkillsCount')
        avail=count(new[0]) if isinstance(new,list) and len(new)==2 else None
        partial=level(new[1]) if isinstance(new,list) and len(new)==2 else None
        free=count(c.get('newFreeSkillsCount'))
        # Native maxSkillsCount excludes free slots; newSkillsCount includes
        # the last newly earned partial skill (fullOnly=False).
        maximum=maximum+free_count+free if maximum is not None and free_count is not None and free is not None else None
        for i in range(len(selected),min(maximum,100)) if maximum is not None else []:
            offset=i-len(selected)
            if avail is None or free is None:status='Unknown';pct=None
            elif offset<free:status='Available to select';pct=100
            elif offset<free+avail:
                pct=partial if offset==free+avail-1 else 100
                status='Available to select' if c.get('roleLevel')==100 and (not selected or obj(selected[-1]).get('level')==100) else 'Unselected XP progress'
            else:status='Locked';pct=None
            out.append(skill(None,primary,'Primary',i,offset<free if free is not None else None,pct,status))
        if maximum is None:out.append(skill(None,primary,'Primary',len(selected),status='Further slots unknown'))
    else:out.append(skill(None,primary,'Primary',0,status='Unavailable'))
    bonus=obj(c.get('bonus_skills'));levels=c.get('bonusSlotsLevels')
    secondary=list(dict.fromkeys([r for r in seq(c.get('combinedRoles')) if isinstance(r,str) and r!=primary]+list(bonus)))
    for r in secondary:
        values=bonus.get(r);available=count(obj(c.get('newBonusSkillsCountByRole')).get(r))
        n=max(len(levels) if isinstance(levels,list) else 0,len(values) if isinstance(values,list) else 0)
        if not n:out.append(skill(None,r,'Bonus',0,status='Slots unknown'));continue
        for i in range(min(n,30)):
            s=values[i] if isinstance(values,list) and i<len(values) else None
            reported=isinstance(levels,list) and i<len(levels)
            pct=levels[i] if reported else None
            if isinstance(s,dict) and s.get('name'):
                out.append(skill(s,r,'Bonus',i,False,pct));continue
            if not isinstance(values,list) or i>=len(values):status='Unknown'
            elif reported and pct is None:status='Locked'
            elif available is not None and available>0 and reported and pct is not None:status='Available to select';available-=1
            elif reported and pct is not None:status='Unselected'
            else:status='Unknown'
            out.append(skill(None,r,'Bonus',i,False,pct,status))
    return out

class CrewData:
    def __init__(self,player,catalogue,reconciler,garage):
        self.player,self.catalogue,self.reconciler,self.garage=player,catalogue,reconciler,garage
        self.lock=threading.RLock();self.cache={};self.generation=None
    def snapshot(self,account=None,inventory_id=None):
        if inventory_id is not None and not positive(inventory_id):raise ValueError('Invalid owned vehicle')
        s=self.player.garage_snapshot(account,include_crew=True);records=s.pop('records')
        s.pop('performance_revisions',None)
        roster=choose(records,'crew/roster');inventory=choose(records,'inventory');configuration=choose(records,'configurations');cost=choose(records,'finance/crew_training_costs')
        tanks={v['inventory_id']:v for v in seq(inventory.get('value')) if isinstance(v,dict) and positive(v.get('inventory_id')) and positive(v.get('tank_id'))}
        cfg={}
        for row in seq(configuration.get('value')):
            if not isinstance(row,dict):continue
            inv=row.get('inventory_id');tank=tanks.get(inv) if positive(inv) else None
            if tank:cfg[inv]=config_row(row,inv,tank['tank_id'])
        members={};slots={}
        for key,c in obj(roster.get('value')).items():
            if not isinstance(c,dict) or not positive(c.get('invID')) or str(c['invID'])!=key or c.get('isDismissed') is True:continue
            cid=c['invID'];inv=c.get('vehicleInvID');slot=c.get('vehicleSlotIdx');v=tanks.get(inv) if positive(inv) else None;n=c.get('nationID');native=c.get('native_vehicle_id')
            mounted=bool(v and c.get('isInTank') is True and any(isinstance(x,dict) and x.get('slot')==slot and x.get('crew_id')==cid for x in seq(cfg.get(inv,{}).get('crew_slots'))))
            state='Assigned' if mounted else 'Barracks' if c.get('isInTank') is False and c.get('isDismissed') is False and not positive(inv) else 'Assignment unverified'
            perks=perk_slots(c);trained=sum(p['status']=='Trained' for p in perks) if isinstance(c.get('skills'),list) else None
            spec=next((x.get('name') for x in tanks.values() if positive(native) and x['tank_id']==native),None)
            members[cid]=dict(id=cid,name=c.get('fullUserName') or 'Crew '+str(cid),nation=NATIONS[n] if type(n) is int and 0<=n<len(NATIONS) else 'Unknown',role=role(c.get('role')),roles=[role(x) for x in seq(c.get('combinedRoles'))],vehicle_id=inv if mounted else None,vehicle=v.get('name') if mounted else None,specialisation=spec or ('Vehicle ID '+str(native) if positive(native) else None),assignment=state,qualification=level(c.get('roleLevel')),efficiency=efficiency(c.get('currentVehicleSkillsEfficiency')),xp=c.get('free_crew_xp'),next_xp=c.get('next_skill_xp_cost'),trained=trained,perks=perks,raw=c)
        for inv,v in cfg.items():
            if inventory_id is not None and inv!=inventory_id:continue
            raw=v.get('crew_slots')
            if not isinstance(raw,list):continue
            slots[inv]=[]
            for item in raw:
                if not isinstance(item,dict):continue
                cid=item.get('crew_id');m=members.get(cid) if positive(cid) else None
                verified=bool(m and m['vehicle_id']==inv and m['raw'].get('vehicleSlotIdx')==item.get('slot'))
                state='Assigned' if verified else 'Empty' if 'crew_id' in item and cid is None else 'Unavailable / conflict'
                slots[inv].append(dict(slot=item.get('slot'),crew_id=cid if verified else None,status=state))
        if inventory_id is not None:
            if account is not None and s['account']!=tuple(account):return None
            if inventory_id not in tanks:return None
            members={k:v for k,v in members.items() if v['vehicle_id']==inventory_id}
        return dict(s,roster_quality=roster.get('quality','missing'),roster_observed=roster.get('observed'),configuration_quality=configuration.get('quality','missing'),ownership_quality=inventory.get('quality','missing'),cost_quality=cost.get('quality','missing'),cost_observed=cost.get('observed'),costs=cost.get('value'),members=list(members.values()),slots=slots)
    def reference(self,key=None):
        # Lazy generation-scoped lookup; never load every detailed document
        # just because a user opens their roster.
        if isinstance(key,(tuple,list)):
            if len(key)>30:raise ValueError('Too many requested perks')
            return {'names':{k:self.reference(k)['name'] for k in dict.fromkeys(key) if isinstance(k,str)}}
        if key is not None and (not isinstance(key,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',key)):raise ValueError('Invalid perk identity')
        with self.catalogue.lock,self.lock:
            generation=(self.catalogue.sha,repr(self.reconciler.status()))
            if generation!=self.generation:self.cache.clear();self.generation=generation
            if key in self.cache:
                result=self.cache[key]
                if key is None:return result
                # Return cached document after releasing reference lock below.
                return dict(result,image=self.garage.local_image(['gui/maps/icons/tankmen/skills/big/'+key+'.png'],'crew-images',key))
            if key is None:
                rows=self.reconciler.lookup('native_catalogue',['crew_perks'],1000) or []
                keys=sorted({x['identity'] for x in rows if isinstance(x.get('identity'),str) and x['identity'] not in ROLES and x['identity']!='any'})
                result=dict(keys=keys,quality='catalogue' if keys else 'missing')
            else:
                r=self.reconciler.read('crew_perks',key,limit=20)
                doc=next((x['data'] for x in r.get('records',[]) if isinstance(x.get('data'),dict) and x['data'].get('name')==key and x['data'].get('definition')), {})
                p=obj(doc.get('presentation'));definition=obj(doc.get('definition'))
                result=dict(key=key,name=observed(p.get('display_name')) or key,roles=observed(doc.get('roles')),description=observed(p.get('max_level_description')) or observed(p.get('description')) or observed(definition.get('description')),description_arguments=p.get('description_arguments'),definition=definition,params=doc.get('params'),kpi=doc.get('kpi'),quality=r.get('quality','missing') if doc else 'missing',image=None)
            if len(self.cache)>128:self.cache.clear()
            self.cache[key]=result
        if key is not None:
            # Cache document data, not game paths across asset updates. The image
            # reader owns its build-keyed local cache.
            return dict(result,image=self.garage.local_image(['gui/maps/icons/tankmen/skills/big/'+key+'.png'],'crew-images',key))
        return result
