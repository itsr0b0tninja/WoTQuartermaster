"""Collector 0.4: local definitions, relationship and unresolved evidence analysis.
Uses the saved evidence only. Retains 0.3 comparisons separately.
Native reader basis: vehicles.py _readInstallableComponents, _readTurretLocals,
_readUnlocks, __convertAndValidateUnlocksDescrs, __collectDefaultUnlocks (build #1007).
No inference of load legality, automatic unlock closure, or effect equivalence.
"""
from collections import Counter, defaultdict
import json
import re
from pathlib import PurePosixPath
import semantic_v03 as v

SECTIONS={"chassis":"chassis","engines":"engines","radios":"radios","fuelTanks":"fuelTanks"}
TARGETS={"vehicle":"vehicles","chassis":"chassis","turret":"turrets","gun":"guns",
         "engine":"engines","fuelTank":"fuelTanks","radio":"radios"}
MECHANICS={"xphysics","siegeMode","siegeModeParams","hydraulicChassis","hullAimingParams",
           "autoreload","autoReload","clip","burst","dualGun","dualAccuracy","twinGun",
           "multiGun","autoShoot","controllableReload","wheelSpeed","wheels","axleSteeringLockAngles",
           "axleSteeringAngles","speedLimits","rotationSpeed"}
EFFECT_FILES={"equipment":{"optional_devices.xml","optionaldevices.xml"},
              "consumables":{"equipments.xml","consumables.xml"},
              "crew_perks":{"perks.xml","skills.xml"}}

def fingerprint(n):
    return json.dumps(n,sort_keys=True,separators=(",",":"),ensure_ascii=True)

def distinct(nodes):
    return {fingerprint(n):n for n in nodes}

class Evidence(v.Evidence):
    def __init__(self):
        super().__init__()
        self.effect_nodes=defaultdict(dict)
    def add(self,member,h,node):
        super().add(member,h,node)
        name=PurePosixPath(member.replace(chr(92),"/")).name.lower()
        for category,names in EFFECT_FILES.items():
            if name in names:
                self.effect_nodes[category][h]=node

def expanded(e,c,rows,linked):
    byid=defaultdict(list)
    for cat,items in rows.items():
        for key,row in items.items():
            if not isinstance(row,dict):continue
            p=v.id_parts(row.get("intCD"))
            if p and p[1]<len(v.NATIONS):
                byid[(cat,v.NATIONS[p[1]],p[2])].append(str(key))
    def catalogue_id(cat,nation,mid):
        a=byid.get((cat,nation,mid),[])
        return a[0] if len(a)==1 else None
    vehicle_names=defaultdict(set)
    for (nation,mid),entries in e.lists.items():
        for entry in entries.values():
            vehicle_names[(nation,str(entry.get("name","")).lower())].add(mid)
    def raw_id(cat,nation,name):
        if not v.name_safe(name):return None
        if cat=="vehicles":
            ids=vehicle_names.get((nation,name.lower()),set())
            return next(iter(ids)) if len(ids)==1 else None
        return e.module_id(cat,nation,name)
    local=defaultdict(dict)
    override=Counter()
    identity=defaultdict(Counter)
    comparisons=defaultdict(Counter)
    examples=defaultdict(list)
    missing=defaultdict(list)
    research=Counter()
    relationships=Counter()
    mechanics=Counter()
    unknown=Counter()
    def compare(label,a,b,key):
        result=v.compare(a,b)
        comparisons[label][result]+=1
        if result=="different" and len(examples[label])<10:
            examples[label].append({"id":str(key),"game":a,"catalogue":b})
    def node_for(cat,nation,mid):
        a=distinct(e.modules.get((cat,nation,mid),{}).values())
        return next(iter(a.values())) if len(a)==1 else None
    def remember(cat,nation,item):
        name=item.get("name")
        mid=raw_id(cat,nation,name)
        if mid is None:return None
        if str(v.value(item)).strip().lower()=="shared":
            if v.kids(item):override[cat]+=1
        elif v.kids(item):
            local[(cat,nation,mid)][fingerprint(item)]=item
        return mid
    def mechanics_walk(node,depth=0):
        if depth>90:return
        name=node.get("name","")
        if name in MECHANICS:
            mechanics[name+":present"]+=1
            if v.number(v.value(node)) is not None or (v.vector(v.value(node)) is not None and v.vector(v.value(node))):
                mechanics[name+":finite_value"]+=1
        for child in v.kids(node):mechanics_walk(child,depth+1)
    def unlocks(node,nation,owner,source_category,source_id):
        for item in v.kids(v.get(node,"unlocks")):
            research["raw_entries"]+=1
            cat=TARGETS.get(item.get("name"))
            name=v.value(item)
            mid=raw_id(cat,nation,name) if cat else None
            target=catalogue_id(cat,nation,mid) if mid is not None else None
            cost=v.integer(v.value(v.get(item,"cost")))
            if target is None or cost is None:
                research["unresolved_target_or_cost"]+=1
                if len(missing["research"])<30:
                    missing["research"].append({"vehicle":owner,"source_category":source_category,"source_id":source_id,"target_category":cat,"target_name":name if v.name_safe(name) else None,"cost":cost})
                continue
            research["resolved_target_and_cost"]+=1
            edges=rows.get("vehicles",{}).get(owner,{}).get("research_edges")
            if not isinstance(edges,list):
                research["native_edges_unavailable"]+=1
                continue
            # Native tuple format: [cost, target compact ID, prerequisite IDs...].
            pairs=[]
            for edge in edges:
                if isinstance(edge,(list,tuple)) and len(edge)>=2:
                    a,b=v.integer(edge[0]),v.integer(edge[1])
                    if a is not None and b is not None:pairs.append((a,str(b)))
            if not pairs:
                research["native_tuple_format_unavailable"]+=1
            elif (cost,target) in pairs:
                research["native_cost_target_agree"]+=1
            else:
                research["native_cost_target_not_found"]+=1
                if len(missing["research"])<30:missing["research"].append({"vehicle":owner,"source_category":source_category,"source_id":source_id,"target_id":target,"cost":cost})
    for key,row in rows.get("vehicles",{}).items():
        c.check()
        if not isinstance(row,dict):continue
        key=str(key)
        p=v.id_parts(row.get("intCD"))
        if not p or p[1]>=len(v.NATIONS) or p[0]!=1:
            identity["vehicles"]["invalid_id"]+=1;continue
        nation=v.NATIONS[p[1]]
        vt=row.get("vehicle_type") or {}
        name=vt.get("name") if isinstance(vt,dict) else None
        name=name or row.get("name")
        entries=distinct(e.lists.get((nation,p[2]),{}).values())
        if len(entries)!=1:
            leaf=name.split(":",1)[-1].lower() if isinstance(name,str) else ""
            hint=e.files.get((nation,leaf),{})
            same_name=vehicle_names.get((nation,leaf),set())
            status="ambiguous_list_id" if entries else ("name_file_only" if hint else ("different_list_id" if same_name else "no_list_or_name_file"))
            identity["vehicles"][status]+=1
            if len(missing["vehicles"])<100:missing["vehicles"].append({"id":key,"name":name if v.name_safe(name) else None,"reason":status,"candidate_list_ids":sorted(same_name)})
            continue
        entry=next(iter(entries.values()))
        tag=entry.get("name","")
        if not isinstance(name,str) or name.lower()!=nation+":"+tag.lower():
            identity["vehicles"]["name_conflict"]+=1;continue
        identity["vehicles"]["id_name_matched"]+=1
        defs=distinct(e.files.get((nation,tag.lower()),{}).values())
        if len(defs)!=1:
            identity["vehicles"]["missing_or_ambiguous_definition"]+=1;continue
        node=next(iter(defs.values()))
        cm=row.get("compatible_modules") or {}
        if not isinstance(cm,dict):cm={}
        found=defaultdict(set)
        complete=defaultdict(lambda:True)
        def add_component(cat,item):
            mid=remember(cat,nation,item)
            cid=catalogue_id(cat,nation,mid) if mid is not None else None
            if cid is None:
                complete[cat]=False
                relationships[cat+"_unresolved"]+=1
            else:
                found[cat].add(cid)
                relationships[cat+"_resolved"]+=1
            unlocks(item,nation,key,cat,cid)
            return mid,cid
        unlocks(node,nation,key,"vehicles",key)
        for section,cat in SECTIONS.items():
            for item in v.kids(v.get(node,section)):add_component(cat,item)
        turret_sections=[x for x in v.kids(node) if re.fullmatch(r"turrets[0-9]+",str(x.get("name","")))]
        if not turret_sections:complete["turrets"]=False;complete["guns"]=False
        for section in turret_sections:
            for turret in v.kids(section):
                mid,tid=add_component("turrets",turret)
                shared=node_for("turrets",nation,mid)
                guns=v.get(turret,"guns")
                if guns is None and str(v.value(turret)).strip().lower()=="shared":
                    guns=v.get(shared,"guns")
                if guns is None:complete["guns"]=False
                for gun in v.kids(guns):
                    _,gid=add_component("guns",gun)
                    if tid is not None and gid is not None:relationships["primary_turret_gun_pairs"]+=1
                secondary=v.get(turret,"secondaryGuns")
                if secondary is None and str(v.value(turret)).strip().lower()=="shared":secondary=v.get(shared,"secondaryGuns")
                for gun in v.kids(secondary):
                    _,gid=add_component("guns",gun)
                    if tid is not None and gid is not None:relationships["secondary_turret_gun_pairs"]+=1
        for cat in ("chassis","engines","radios","turrets","guns"):
            native=cm.get(cat)
            if complete[cat] and found[cat] and isinstance(native,list):
                compare("vehicle.compatible_"+cat,sorted(found[cat]),sorted(set(str(x) for x in native)),key)
            else:comparisons["vehicle.compatible_"+cat]["unavailable"]+=1
        mechanics_walk(node)
    for cat,fields in v.FIELDS.items():
        for key,row in rows.get(cat,{}).items():
            c.check()
            if not isinstance(row,dict):continue
            p=v.id_parts(row.get("intCD"))
            if not p or p[1]>=len(v.NATIONS):
                identity[cat]["invalid_id"]+=1;continue
            k=(cat,v.NATIONS[p[1]],p[2])
            shared=distinct(e.modules.get(k,{}).values())
            loc=local.get(k,{})
            if len(shared)==1 and not loc:
                node=next(iter(shared.values()));source="shared"
            elif len(loc)==1 and not shared:
                node=next(iter(loc.values()));source="vehicle_local"
            else:
                reason="ambiguous_definition" if shared or loc else "not_found"
                identity[cat][reason]+=1
                if len(missing[cat])<100:missing[cat].append({"id":str(key),"reason":reason,"shared_candidates":len(shared),"local_candidates":len(loc)})
                continue
            identity[cat][source]+=1
            d=row.get("descriptor_fields") or {}
            if not isinstance(d,dict):d={}
            for field in fields:
                compare(cat+"."+field,v.scalar(node,field),v.number(row.get("level") if field=="level" else d.get(field)),key)
            compare(cat+".base_buy",v.price(node),v.native_price(row.get("default_buy")),key)
    # Candidate effect field/name inventory; exact name agreement is not an effect comparison.
    effect_summary={}
    for cat,docs in e.effect_nodes.items():
        candidates=defaultdict(list)
        for doc in docs.values():
            for n in v.kids(doc):
                name=n.get("name")
                if name=="perk":
                    name=v.value(v.get(n,"name")) or v.value(v.get(n,"id")) or v.value(n)
                if v.name_safe(name):candidates[name.lower()].append(n)
        tally=Counter()
        field_names=Counter()
        for key,row in rows.get(cat,{}).items():
            c.check()
            if not isinstance(row,dict):continue
            name=row.get("name")
            hits=distinct(candidates.get(name.lower(),[]) if isinstance(name,str) else [])
            if len(hits)==1:
                tally["exact_name_candidate"]+=1
                for n in v.kids(next(iter(hits.values()))):
                    if v.name_safe(n.get("name")):field_names[n["name"]]+=1
            else:tally["ambiguous" if hits else "unmatched"]+=1
        effect_summary[cat]={"candidate_files":len(docs),"candidate_names":len(candidates),"name_coverage":dict(tally),"matched_root_field_counts":dict(field_names),"effect_equivalence":"not_verified"}
    # Probe errors are not automatically actual missing fields; retain precise observed statuses.
    audit_status=Counter()
    for _,_,records,is_audit in linked:
        if not is_audit:continue
        for key,record in records.items():
            c.check()
            data=record.get("data")
            if not isinstance(data,dict):continue
            for section in ("type","descriptor","chassis","stock_gun"):
                values=data.get(section)
                if isinstance(values,dict):
                    for fld,x in values.items():
                        if isinstance(x,dict) and x.get("status") in ("observed","unavailable"):
                            audit_status[section+"."+fld+":"+x["status"]]+=1
    return {"identity_coverage":{k:dict(x) for k,x in identity.items()},
            "field_comparisons":{k:dict(x) for k,x in comparisons.items()},
            "difference_examples":dict(examples),"unresolved_examples":dict(missing),
            "local_override_occurrences":dict(override),"relationship_resolution":dict(relationships),
            "research_target_cost_evidence":dict(research),"special_mechanic_field_presence":dict(mechanics),
            "effect_source_analysis":effect_summary,"native_probe_status":dict(audit_status),
            "limitations":["Candidate comparisons only; local mode variants and conflicting definitions remain unresolved.",
                           "Research cost/target matching is not transitive or automatic prerequisite validation.",
                           "Turret/gun relationships are definition membership, not weight or equipment fit legality.",
                           "Effect source names and field presence are not normalized effects or stacking equivalence.",
                           "Native unavailable is not proof of inapplicability. Live discounts and account entitlements remain separate."]}

def summarize(e,c,rows,linked,version):
    result=v.summarize(e,c,rows,linked,version)
    result["expanded_reconciliation"]=expanded(e,c,rows,linked)
    return result

def self_test(decode):
    v.self_test(decode)
    e=Evidence()
    def add(path,xml):
        _,node=decode(xml.encode())
        e.add(path,path,node)
    prefix="res/scripts/item_defs/vehicles/ussr/"
    add(prefix+"list.xml","<root><Tank><id>5</id><level>3</level><price>100</price></Tank><Next><id>6</id><level>4</level><price>200</price></Next></root>")
    add(prefix+"components/chassis.xml","<root><ids><Track>7</Track></ids><shared/></root>")
    add(prefix+"components/turrets.xml","<root><ids><Turret>8</Turret></ids><shared/></root>")
    add(prefix+"components/guns.xml","<root><ids><Gun>9</Gun></ids><shared><Gun><level>3</level><weight>20</weight><price>30</price></Gun></shared></root>")
    add(prefix+"tank.xml","<root><chassis><Track><level>3</level><weight>10</weight><price>40</price><unlocks><vehicle>Next<cost>50</cost></vehicle></unlocks></Track></chassis><turrets0><Turret><level>3</level><weight>12</weight><price>60</price><guns><Gun>shared</Gun></guns></Turret></turrets0></root>")
    class C:
        def check(self):pass
    rows={"vehicles":{"1281":{"intCD":1281,"name":"ussr:Tank","level":3,"compatible_modules":{"chassis":[1794],"turrets":[2051],"guns":[2305]},"research_edges":[[50,1537,1794]]},"1537":{"intCD":1537,"name":"ussr:Next","level":4}},
          "chassis":{"1794":{"intCD":1794,"level":3,"descriptor_fields":{"weight":10},"default_buy":{"credits":40}}},
          "turrets":{"2051":{"intCD":2051,"level":3,"descriptor_fields":{"weight":12},"default_buy":{"credits":60}}},
          "guns":{"2305":{"intCD":2305,"level":3,"descriptor_fields":{"weight":20},"default_buy":{"credits":30}}}}
    r=expanded(e,C(),rows,[])
    assert r["identity_coverage"]["chassis"]["vehicle_local"]==1
    assert r["identity_coverage"]["turrets"]["vehicle_local"]==1
    assert r["identity_coverage"]["guns"]["shared"]==1
    assert r["field_comparisons"]["chassis.weight"]["equal"]==1
    assert r["relationship_resolution"]["primary_turret_gun_pairs"]==1
    assert r["research_target_cost_evidence"]["native_cost_target_agree"]==1
    assert r["identity_coverage"]["vehicles"]["missing_or_ambiguous_definition"]==1
