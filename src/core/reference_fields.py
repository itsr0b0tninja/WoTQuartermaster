"""Source-specific field readers reused from Master Collector 0.7.0.
All values retain their file context; only native observations are effective
game-calculated parameters. No private catalogue or game assets are embedded.
"""
import math, re
from pathlib import PurePosixPath

NATIONS=("ussr","germany","usa","china","france","uk","japan","czech","sweden","poland","italy")
COMPONENTS={"chassis":"chassis","engines":"engines","radios":"radios","guns":"guns","turrets":"turrets","shells":"ammunition","fueltanks":"fuelTanks"}
def kids(n):return n.get("children",[]) if isinstance(n,dict) else []
def get(n,path):
    for key in path.split("/"):
        candidates=[v for v in kids(n) if v.get("name")==key]
        if len(candidates)!=1:return None
        n=candidates[0]
    return n
def value(n):
    if n is None:return None
    return n.get("value")
def number(v):
    if isinstance(v,bool):return None
    if isinstance(v,list):
        if len(v)!=1:return None
        v=v[0]
    if isinstance(v,str):
        if len(v)>80:return None
        try:v=float(v.strip())
        except ValueError:return None
    if isinstance(v,(int,float)) and math.isfinite(v):return v
    return None
def integer(v):
    n=number(v)
    return int(n) if n is not None and n==int(n) and 0<=n<=0xffffffff else None
def vector(v):
    if isinstance(v,str):v=v.split()
    if not isinstance(v,(tuple,list)):return None
    out=[number(x) for x in v]
    return out if all(x is not None for x in out) else None
def scalar(n,p):return number(value(get(n,p)))

FIELDS={
"vehicles":{"speedLimits":None,"crew":None,"invisibility":None,"hull":None,"hulls":None,"tags":None,"level":"tier","price":None,"unlocks":None,"xphysics":None,"siegeMode":None,"hydraulicChassis":None,"hullAimingParams":None,"equipmentSlots":None,"fieldModification":None},
"chassis":{"level":"tier","weight":"kg","maxLoad":"kg_candidate","rotationSpeed":"deg/s","rotationSpeedLimit":"deg/s","terrainResistance":"resistance_factor_vector","maxClimbAngle":"deg","shotDispersionFactors":None,"armor":None,"healthParams":None,"maxHealth":"HP","wheels":None,"wheelsHealth":None,"unlocks":None},
"engines":{"level":"tier","weight":"kg","power":None,"fireStartingChance":"fraction","maxHealth":"HP","unlocks":None},
"radios":{"level":"tier","weight":"kg","distance":"m","maxHealth":"HP","unlocks":None},
"fuelTanks":{"weight":"kg","maxHealth":"HP","unlocks":None,"healthParams":None},
"turrets":{"level":"tier","weight":"kg","maxHealth":"HP","circularVisionRadius":"m","rotationSpeed":"deg/s","armor":None,"unlocks":None,"turretYawLimits":None,"multiGun":None},
"guns":{"level":"tier","weight":"kg","reloadTime":"s","aimingTime":"s","forcedReloadTime":"s","maxAmmo":"rounds","shotDispersionRadius":"m_at_100m","shotDispersionFactors":None,"invisibilityFactorAtShot":"fraction","rotationSpeed":"deg/s","pitchLimits":None,"turretYawLimits":None,"clip":None,"burst":None,"autoreload":None,"autoShoot":None,"twinGun":None,"dualGun":None,"dualAccuracy":None,"multiGun":None,"controllableReload":None,"unlocks":None},
"ammunition":{"caliber":"mm","kind":None,"damage/armor":"HP","damage/devices":"HP","mechanics":None,"price":None,"normalizationAngle":"deg","ricochetAngle":"deg","explosionRadius":"m","hasStun":None,"stunRadius":"m"},
"shot":{"piercingPower":"mm_pair","speed":"raw_speed_before_factor","gravity":"raw_gravity_before_factor","maxDistance":"m_before_reader_adjustment","defaultPortion":"fraction","maxHeight":"m","damage/armor":"HP","damage/devices":"HP"},
"equipment":{"id":None,"price":None,"tags":None,"script":None,"kpi":None,"vehicleFilter":None,"incompatibleTags":None,"categories":None},
"consumables":{"id":None,"price":None,"tags":None,"script":None,"kpi":None,"vehicleFilter":None,"duration":None,"cooldown":None,"reuseTime":None},
"crew_perks":{"id":None,"name":None,"role":None,"description":None,"skill":None,"effect":None,"script":None},
"maps":{"geometryName":None,"gameplayTypes":None,"boundingBox":None,"name":None,"teamBasePositions":None,"teamSpawnPoints":None}}

def pathpart(n,i):return str(n.get("name",""))+"["+str(i)+"]"
def pairs(n,p):
    return [(x,p+"/"+pathpart(x,i)) for i,x in enumerate(kids(n))]
def locate(n,p,field):
    for key in field.split("/"):
        hit=[(x,q) for x,q in pairs(n,p) if x.get("name")==key]
        if len(hit)!=1:return None,None
        n,p=hit[0]
    return n,p
def typed(n):
    # Preserve ordered duplicate children, text, binary and attributes rather than guessing.
    if n is None:return None
    if kids(n):return {"value":n.get("value"),"children":[{"name":x.get("name"),"data":typed(x)} for x in kids(n)],**({"attributes":n["attributes"]} if n.get("attributes") else {})}
    if n.get("type")=="binary" or n.get("nonfinite"):return {"raw":n.get("raw_hex"),"value":n.get("value"),"type":n.get("type"),"nonfinite":n.get("nonfinite",0)}
    v=n.get("value")
    if isinstance(v,bool):return v
    if n.get("attributes"):return {"value":v,"attributes":n["attributes"]}
    if n.get("type") in ("integer","float32"):return v[0] if isinstance(v,list) and len(v)==1 else v
    # Text numeric and vector conversion only for explicitly typed fields below.
    return v
def parsed(n,unit):
    if n is None:return None
    if unit and not kids(n):
        v=number(value(n))
        if v is not None:return v
        vec=vector(value(n))
        if vec:return vec
    return typed(n)

def children(n):
    return n.get("children",[]) if isinstance(n,dict) else []

def walk(n,path=()):
    yield path,n
    for i,ch in enumerate(children(n)):
        yield from walk(ch,path+((str(ch.get("name","")),i),))

def child_path(path,n,i):
    return path+((str(n.get("name","")),i),)

def entity_nodes(cat,nation,member,root):
    """Keep all source documents; identify usable records without guessing effective overrides."""
    leaf=PurePosixPath(member).stem
    if cat=="vehicles":
        yield cat,leaf,None,(),root,"vehicle_definition"
        def modules(parent,path,owner):
            for i,sec in enumerate(children(parent)):
                tag=str(sec.get("name",""))
                kind={"chassis":"chassis","engines":"engines","radios":"radios","fuelTanks":"fuelTanks","guns":"guns","secondaryGuns":"guns"}.get(tag)
                if re.fullmatch(r"turrets[0-9]+",tag):kind="turrets"
                if not kind:continue
                sp=child_path(path,sec,i)
                for k,item in enumerate(children(sec)):
                    ip=child_path(sp,item,k);name=str(item.get("name",""))
                    own=owner+"/"+tag
                    yield kind,name,own,ip,item,"vehicle_local_or_override"
                    if kind=="turrets":yield from modules(item,ip,own+"/"+name)
        yield from modules(root,(),leaf)
    elif cat=="vehicle_list":
        for i,n in enumerate(children(root)):
            yield cat,str(n.get("name","")),None,child_path((),n,i),n,"national_list_entry"
    elif cat in COMPONENTS.values():
        for i,n in enumerate(children(root)):
            p=child_path((),n,i)
            if n.get("name") in ("shared","ids"):
                for k,x in enumerate(children(n)):
                    yield cat,str(x.get("name","")),None,child_path(p,x,k),x,"shared_definition" if n.get("name")=="shared" else "component_id_entry"
            elif cat=="ammunition" or children(n):
                yield cat,str(n.get("name","")),None,p,n,"component_entry"
    else:
        # Record every top-level entry, plus nested item/perk definitions with explicit IDs.
        yield cat,leaf,None,(),root,"document"
        if cat!="localization":
            for path,n in walk(root):
                if not path:continue
                if len(path)==1 or (children(n) and any(x.get("name") in ("id","userString","name") for x in children(n))):
                    yield cat,str(n.get("name","")),leaf,path,n,"definition_entry"


def native_entity_candidate(member,category,name,path,local_id,role):
    """Native identities are defined by source readers, not arbitrary XML tags."""
    leaf=PurePosixPath(member).stem
    low=name.lower()
    if low.startswith('xmlns:') or low in ('icons','shared','ids'):return False
    if category=='maps':
        # ArenaType reads geometry by XML filename; nested fields and _list_ entries
        # are not arena identities. A list entry is retained as source evidence.
        return path=='/root' and name==leaf and not leaf.startswith('_')
    if category=='crew_perks':
        parts=PurePosixPath(member.lower()).parts
        if 'tankmen' in parts and (leaf.lower() in NATIONS or leaf.lower()=='lore'):return False
        return role=='definition_entry' and ('skill' in leaf.lower() or 'perk' in leaf.lower()) and local_id is not None
    if category in COMPONENTS.values() or category=='vehicle_list':
        return local_id is not None and role in ('national_list_entry','shared_definition','component_entry','component_id_entry')
    if category=='vehicles':return role=='vehicle_definition'
    if category in ('equipment','consumables'):return role=='definition_entry' and local_id is not None
    return False

def classify(member):
    p=PurePosixPath(member.lower());parts=p.parts
    for i,k in enumerate(parts[:-1]):
        if k=='vehicles' and parts[i+1] in NATIONS:
            tail=parts[i+2:];nation=parts[i+1]
            if tail==('list.xml',):return 'vehicle_list',nation
            if len(tail)==2 and tail[0]=='components':return COMPONENTS.get(p.stem,'configuration'),nation
            if len(tail)==1:return 'vehicles',nation
    if 'arena_defs' in parts:return 'maps',None
    if p.name in ('optional_devices.xml','optionaldevices.xml'):return 'equipment',None
    if p.name in ('equipments.xml','consumables.xml'):return 'consumables',None
    if 'tankmen' in parts or 'perk' in p.name or 'skill' in p.name:return 'crew_perks',None
    return 'rules',None

def path_string(path):
    return '/root'+''.join('/'+name+'['+str(i)+']' for name,i in path)

def records(member,category,nation,root):
    for cat,name,owner,path,node,role in entity_nodes(category,nation,member,root):
        local_id=integer(value(get(node,'id')))
        if role=='component_id_entry':local_id=integer(value(node))
        fields={}
        # Retain all direct values and ordered duplicate fields, even when
        # a source does not yet have a reader-confirmed unit or interpretation.
        for i,child in enumerate(children(node)):
            tag=str(child.get('name',''));where=path_string(path)+'/'+pathpart(child,i)
            fields[where]={'field':tag,'value':typed(child),'unit':None,'path':where,'quality':'file_observed_semantics_unverified'}
        for field,unit in FIELDS.get(cat,{}).items():
            child,where=locate(node,path_string(path),field)
            if child is not None:
                fields[field]={'value':parsed(child,unit),'unit':unit,'path':where,'quality':'file_observed'}
        yield (path_string(path),cat,nation,name,owner,local_id,role,fields)
