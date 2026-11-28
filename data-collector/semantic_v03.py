"""Collector 0.3: conservative, source-aware comparison of previously stored definitions.
Reader semantics: IzeBerg/wot-src commit 0f3bf6e224034217faf93c445ddbe9586ee885be,
sources/res/scripts/common/items/vehicles.py (vehicle lists, components, prices, unlocks);
items/__init__.py (compact IDs); nations.py; items/_xml.py (price).
No game mutation, runtime injection, network requests or publication of evidence.
"""
import collections
import math
import re
from pathlib import PurePosixPath

NATIONS=("ussr","germany","usa","china","france","uk","japan","czech","sweden","poland","italy")
COMPONENTS={"chassis":"chassis","engines":"engines","radios":"radios","guns":"guns","turrets":"turrets","shells":"ammunition","fueltanks":"fuelTanks"}
# Native reader fields with like-for-like semantics. Avoid contextual overrides,
# derived UI values, radians/degree ambiguity and engine power conversion guesses.
FIELDS={"chassis":("level","weight","maxLoad"),"engines":("level","weight","fireStartingChance"),
        "radios":("level","weight","distance"),"guns":("level","weight","reloadTime","aimingTime"),
        "turrets":("level","weight","maxHealth","circularVisionRadius"),
        "ammunition":("caliber",)}
CURRENCIES=("credits","gold","crystal","xp","freeXP","equipCoin")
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
def name_safe(s):return isinstance(s,str) and bool(re.fullmatch(r"[A-Za-z0-9_:. -]{1,128}",s))
def parts(member):
    return PurePosixPath(member.replace("\\","/")).parts
def price(n):
    p=get(n,"price")
    if p is None:return None
    currencies=[k for k in CURRENCIES if k!="credits" and get(p,k) is not None]
    v=integer(value(p))
    if len(currencies)>1 or v is None:return None
    return {currencies[0] if currencies else "credits":v}
def native_price(p):
    if not isinstance(p,dict):return None
    r={}
    for k,v in p.items():
        n=integer(v)
        if n is None:
            if v is not None:return None
        elif n:r[k]=n
    return r
def id_parts(cd):
    cd=integer(cd)
    if cd is None:return None
    return ((cd&15) or ((cd>>24)&255),(cd>>4)&15,(cd>>8)&65535)
def compare(a,b):
    if a is None or b is None:return "unavailable"
    if isinstance(a,dict) and isinstance(b,dict):
        return "equal" if {k:v for k,v in a.items() if v}=={k:v for k,v in b.items() if v} else "different"
    if isinstance(a,list) and isinstance(b,list):
        if len(a)!=len(b):return "different"
        return "equal" if all(compare(x,y)=="equal" for x,y in zip(a,b)) else "different"
    if isinstance(a,(int,float)) and isinstance(b,(int,float)):
        return "equal" if math.isclose(a,b,rel_tol=1e-5,abs_tol=1e-5) else "different"
    return "equal" if a==b else "different"

class Evidence:
    def __init__(self):
        self.lists=collections.defaultdict(dict); self.files=collections.defaultdict(dict)
        self.modules=collections.defaultdict(dict); self.module_ids=collections.defaultdict(dict)
        self.other=collections.Counter();self.version_candidates=set()
        self.inventory=collections.Counter();self.samples={}
    def add(self,member,h,node):
        p=parts(member);low=[x.lower() for x in p]
        if low[-1]=="version.xml":
            # Only a bounded, exact build token, not filesystem paths or arbitrary text.
            for n in [node]+kids(node):
                v=value(n)
                if isinstance(v,str):
                    for token in re.findall(r"v?\.\d+\.\d+\.\d+\.\d+\s*#\d+|\b\d+\.\d+\.\d+\.\d+\s*#\d+",v):
                        self.version_candidates.add(token.removeprefix("v.").lstrip(".").replace(" ",""))
        for i,k in enumerate(low[:-1]):
            if k!="vehicles" or low[i+1] not in NATIONS:continue
            nation=low[i+1]; tail=low[i+2:]; stem=PurePosixPath(low[-1]).stem
            if tail==["list.xml"]:
                for entry in kids(node):
                    ident=integer(value(get(entry,"id")))
                    if ident is not None and name_safe(entry.get("name")):
                        self.lists[(nation,ident)][h+":"+entry["name"]]=entry
                self.inventory["national_vehicle_lists"]+=1;return
            if len(tail)==2 and tail[0]=="components" and stem in COMPONENTS:
                cat=COMPONENTS[stem]
                ids=get(node,"ids")
                if cat=="ammunition":
                    for entry in kids(node):
                        ident=integer(value(get(entry,"id")))
                        if ident is not None and name_safe(entry.get("name")):
                            self.modules[(cat,nation,ident)][h+":"+entry["name"]]=entry
                            self.module_ids[(cat,nation,entry["name"].lower())][h]=ident
                else:
                    for entry in kids(ids):
                        ident=integer(value(entry)); name=entry.get("name")
                        if ident is None or not name_safe(name):continue
                        self.module_ids[(cat,nation,name.lower())][h]=ident
                        definition=get(node,"shared/"+name)
                        if definition is not None:self.modules[(cat,nation,ident)][h+":"+name]=definition
                self.inventory["component_tables_"+cat]+=1;return
            if len(tail)==1 and tail[0].endswith(".xml"):
                self.files[(nation,stem)][h]=node;self.inventory["vehicle_files"]+=1;return
        # Identify candidate sources, not equivalent item definitions.
        tag=low[-1]
        for cat,terms in {"equipment":("optional_devices","optionaldevices","optionaldevice"),"consumables":("equipments","consumables"),"crew_perks":("tankmen","skills","perks"),"maps":("arenas","arena_types","maps")}.items():
            if any(t in tag or t in low for t in terms):
                self.other[cat]+=1
                if cat not in self.samples:self.samples[cat]={"file":tag,"root_fields":[x.get("name") for x in kids(node)[:30] if name_safe(x.get("name"))]}
    def unique(self,d):
        return next(iter(d.values())) if len(d)==1 else None
    def module_id(self,cat,nation,name):
        if not name_safe(name):return None
        if ":" in name:
            nation,name=name.split(":",1)
        ids=set(self.module_ids.get((cat,nation.lower(),name.lower()),{}).values())
        return next(iter(ids)) if len(ids)==1 else None

def summarize(e,c,catrows,linked,version):
    counts=collections.defaultdict(collections.Counter); examples=collections.defaultdict(list)
    samples={}; unmatched=[]; module_links=collections.Counter(); research=collections.Counter()
    audited=collections.defaultdict(collections.Counter); raw_special=collections.Counter()
    normalized=str(version).removeprefix("v.").lstrip(".").replace(" ","")
    build="matching_saved_version_marker" if e.version_candidates=={normalized} else ("different_or_multiple_markers" if e.version_candidates else "unknown")
    # One matching version marker is not per-file proof if mixed packages were imported.
    def record(label,a,b,ident):
        state=compare(a,b);counts[label][state]+=1
        if state=="different" and len(examples[label])<5:examples[label].append({"id":str(ident),"game":a,"catalogue":b})
        return state
    # Map catalogue compact IDs to category/nation/native ID; no name-only module joins.
    byid={}
    for cat,rows in catrows.items():
        for k,row in rows.items():
            if not isinstance(row,dict):continue
            p=id_parts(row.get("intCD"))
            if p and p[1]<len(NATIONS):byid[(cat,NATIONS[p[1]],p[2])]=str(k)
    for ident,row in catrows.get("vehicles",{}).items():
        c.check()
        if not isinstance(row,dict):continue
        p=id_parts(row.get("intCD"))
        if not p or p[0]!=1 or p[1]>=len(NATIONS):counts["vehicle_identity"]["invalid_id"]+=1;continue
        nation=NATIONS[p[1]]
        entries=e.lists.get((nation,p[2]),{})
        entry=e.unique(entries)
        if entry is None:
            counts["vehicle_identity"]["ambiguous" if entries else "missing"]+=1
            if len(unmatched)<80:unmatched.append(str(ident))
            continue
        tag=entry.get("name")
        full=nation+":"+tag.lower()
        vt=row.get("vehicle_type") or {}
        if not isinstance(vt,dict):vt={}
        n=vt.get("name") or row.get("name")
        if isinstance(n,str) and n.lower()==full:counts["vehicle_identity"]["id_and_name_agree"]+=1
        else:
            counts["vehicle_identity"]["name_disagrees_or_unavailable"]+=1
            if len(unmatched)<80:unmatched.append(str(ident))
            continue
        record("vehicle.tier",scalar(entry,"level"),number(row.get("level")),ident)
        record("vehicle.base_buy",price(entry),native_price(row.get("default_buy")),ident)
        node=e.unique(e.files.get((nation,tag.lower()),{}))
        if node is None:counts["vehicle_definition"]["ambiguous_or_missing"]+=1;continue
        counts["vehicle_definition"]["matched"]+=1
        forward=scalar(node,"speedLimits/forward");backward=scalar(node,"speedLimits/backward")
        speeds=vector(vt.get("speedLimits"))
        record("vehicle.speed_m_s",[forward/3.6,backward/3.6] if forward is not None and backward is not None else None,speeds,ident)
        moving=scalar(node,"invisibility/moving");still=scalar(node,"invisibility/still")
        record("vehicle.concealment",[moving,still] if moving is not None and still is not None else None,vector(vt.get("invisibility")),ident)
        cm=row.get("compatible_modules") or {}
        if not isinstance(cm,dict):cm={}
        for cat,section in (("chassis","chassis"),("engines","engines"),("radios","radios")):
            items=kids(get(node,section)); mapped=[]
            for item in items:
                mid=e.module_id(cat,nation,item.get("name"))
                k=byid.get((cat,nation,mid))
                if k is not None:mapped.append(k)
            native=cm.get(cat)
            if items and len(mapped)==len(items) and isinstance(native,list):
                record("vehicle.compatible_"+cat,sorted(set(mapped)),sorted(set(str(x) for x in native)),ident)
            else:counts["vehicle.compatible_"+cat]["unavailable"]+=1
            module_links[cat+"_resolved"]+=len(mapped);module_links[cat+"_listed"]+=len(items)
        # Keep local raw research costs as evidence. Native requirements include transitive
        # and automatic unlocks, so matching a target/cost alone is not route validation.
        def walk(cur,depth=0):
            if depth>90:return
            if cur.get("name")=="unlocks":
                for u in kids(cur):
                    cost=scalar(u,"cost")
                    if cost is not None:research["explicit_cost_entries"]+=1
                    else:research["unreadable_cost_entries"]+=1
            if cur.get("name")=="xphysics":raw_special["xphysics_sections"]+=1
            for ch in kids(cur):walk(ch,depth+1)
        walk(node)
        if get(node,"xphysics") is not None:raw_special["vehicles_with_xphysics"]+=1
        edges=row.get("research_edges")
        if isinstance(edges,list):research["native_edges"]+=len(edges)
        if "vehicle" not in samples:
            samples["vehicle"]={"id":str(ident),"list_fields":[n.get("name") for n in kids(entry) if name_safe(n.get("name"))],
            "definition_fields":[n.get("name") for n in kids(node) if name_safe(n.get("name"))],
            "tier_game":scalar(entry,"level"),"tier_catalogue":number(row.get("level"))}
    for cat,fields in FIELDS.items():
        for ident,row in catrows.get(cat,{}).items():
            c.check()
            if not isinstance(row,dict):continue
            p=id_parts(row.get("intCD"))
            if not p or p[1]>=len(NATIONS):counts[cat+".identity"]["invalid_id"]+=1;continue
            m=e.unique(e.modules.get((cat,NATIONS[p[1]],p[2]),{}))
            if m is None:counts[cat+".identity"]["shared_definition_unavailable"]+=1;continue
            counts[cat+".identity"]["id_matched"]+=1
            d=row.get("descriptor_fields") or {}
            if not isinstance(d,dict):d={}
            for f in fields:
                record(cat+"."+f,scalar(m,f),number(d.get(f) if f!="level" else row.get("level")),ident)
            record(cat+".base_buy",price(m),native_price(row.get("default_buy")),ident)
            if cat not in samples:samples[cat]={"id":str(ident),"fields":[n.get("name") for n in kids(m)[:60] if name_safe(n.get("name"))]}
    # Explicit native evidence from matched audits. Presence is not proof of applicability,
    # and a failed probe in one dataset does not invalidate a successful different probe.
    for _,manifest,records,is_audit in linked:
        if not is_audit:continue
        for key,record0 in records.items():
            c.check()
            d=record0.get("data")
            if not isinstance(d,dict):continue
            cat,_,ident=key.partition(":")
            bucket=audited[cat];bucket["records"]+=1
            for field,x in d.items():
                if field in ("field_errors","status","vehicle_id"):continue
                if x is not None and x!=[] and x!={}:bucket["present:"+field]+=1
            if cat=="vehicle":
                for section in ("type","descriptor","chassis","stock_gun"):
                    entries=d.get(section)
                    if not isinstance(entries,dict):continue
                    for fld,x in entries.items():
                        if isinstance(x,dict) and x.get("status") in ("observed","unavailable"):
                            bucket[section+"."+fld+":"+x["status"]]+=1
    gap={
      "identity_and_tiers":"Compare ID, name and explicit tier from national lists; missing entries and differences require review.",
      "research":"Explicit raw costs and native edges counted; automatic/transitive unlock membership, six artillery cases and target mapping still need interpretation.",
      "modules":"Shared definitions compared; local overrides and turret/gun combinations need mapping and load validation.",
      "equipment_consumables_perks":"Native effect and compatibility coverage counted; candidate game files identified, full effect equivalence and stacking not verified.",
      "special_mechanics":"Native observed/unavailable statuses separated; raw xphysics presence counted, detailed finite wheel values and applicability still need mapping.",
      "economy":"Base price comparison distinct from discounts, purchase packages, demount entitlements and crew transfer costs.",
      "live_only":"Current account, discounts, inventory, entitlements and actual battle income/XP remain live sources.",
      "maps":"Map definitions are not validated tactical positions; minimap assets not processed here.",
      "matchmaking":"Previously agreed tier brackets retained; exact individual matchmaking not an active blocker."}
    return {"game_version_evidence":build,"saved_version_markers":sorted(e.version_candidates),
      "definition_inventory":dict(e.inventory),"candidate_effect_sources":dict(e.other),
      "comparisons":{k:dict(v) for k,v in counts.items()},"difference_examples":dict(examples),
      "unmatched_vehicle_id_examples":unmatched,"module_name_resolution":dict(module_links),
      "research_evidence":dict(research),"raw_special_mechanics":dict(raw_special),
      "native_audit_coverage":{k:dict(v) for k,v in audited.items()},
      "representative_field_names":samples,"candidate_source_shapes":e.samples,"remaining_work":gap,
      "limitations":["Matching values are candidate agreement, not independent proof of game behavior.",
      "Shared module definitions may differ from vehicle-local overrides. No production corrections are applied.",
      "Not all categories have semantic mappings; field inventory is not complete effect validation.",
      "Version marker is source evidence, not proof that every saved package is from that version."]}

def self_test(decode):
    e=Evidence()
    _,listnode=decode(b"<root><Example><id>5</id><level>3</level><price>100</price></Example></root>")
    _,veh=decode(b"<root><speedLimits><forward>36</forward><backward>18</backward></speedLimits><invisibility><moving>0.1</moving><still>0.2</still></invisibility><engines><Motor>shared</Motor></engines><unlocks><vehicle><cost>100</cost></vehicle></unlocks></root>")
    _,eng=decode(b"<root><ids><Motor>7</Motor></ids><shared><Motor><level>3</level><weight>500</weight><fireStartingChance>0.1</fireStartingChance><price>100</price></Motor></shared></root>")
    _,ver=decode(b"<root><version>v.2.4.2.0 #1007</version></root>")
    e.add("res/scripts/item_defs/vehicles/ussr/list.xml","a",listnode)
    e.add("res/scripts/item_defs/vehicles/ussr/example.xml","b",veh)
    e.add("res/scripts/item_defs/vehicles/ussr/components/engines.xml","c",eng)
    e.add("version.xml","d",ver)
    class C:
        def check(self):pass
    result=summarize(e,C(),{"vehicles":{"1281":{"intCD":1281,"level":3,"default_buy":{"credits":100},"vehicle_type":{"name":"ussr:Example","speedLimits":[10,5],"invisibility":[.1,.2]},"compatible_modules":{"engines":[1796]},"research_edges":[[100,999]]}},"engines":{"1796":{"intCD":1796,"level":3,"default_buy":{"credits":100},"descriptor_fields":{"weight":500,"fireStartingChance":.1}}}},[],"v.2.4.2.0 #1007")
    assert result["game_version_evidence"]=="matching_saved_version_marker"
    assert result["comparisons"]["vehicle.tier"]["equal"]==1
    assert result["comparisons"]["vehicle.speed_m_s"]["equal"]==1
    assert result["comparisons"]["vehicle.compatible_engines"]["equal"]==1
    assert result["comparisons"]["engines.weight"]["equal"]==1
    assert result["research_evidence"]["explicit_cost_entries"]==1
    assert compare(None,0)=="unavailable"
    assert price(get(listnode,"Example"))=={"credits":100}
    e.add("different/list/vehicles/ussr/list.xml","z",listnode)
    assert e.unique(e.lists[("ussr",5)]) is None
