"""Offline analysis of Collector 0.1 evidence; no runtime access or public data publication."""
import collections
import semantic_v04
import hashlib
import json
import math
import os
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

# BigWorld packed XML framing: magic, reserved byte, NUL-terminated name table,
# uint16 child count, uint32 typed cumulative offsets, uint16 child name IDs.
# Format reference: SkaceKamen/wot-python-lib, wot/XmlUnpacker.py.
# Independent bounded parser; retain type and byte representation where ambiguous.
MAGIC = b"\x45\x4e\xa1\x62"
NATIONS = {"ussr","germany","usa","france","uk","china","japan","czech","sweden","poland","italy"}
GAPS = {
 "research": "Verify automatic unlocks and six artillery prerequisite cases.",
 "configuration": "Calculated configurations are not proof of legal fitting.",
 "equipment": "Verify combined effects, exclusions and upgraded fit; prior samples are not exhaustive.",
 "crew": "Verify target-specific transfers and training entitlements.",
 "economy": "Complete purchase/preparation costs and removal entitlements; live prices separate.",
 "mobility": "Verify finite wheeled physics fields and units.",
 "battle": "Actual battle income, expenditure and XP require ordinary gameplay.",
 "maps": "Map definitions are not validated tactical positions.",
 "matchmaking": "Previously agreed tier brackets retained; no new exhaustive collection needed."
}
def digest(raw): return hashlib.sha256(raw).hexdigest()
def parse_json(raw):
    def fail(v): raise ValueError("Nonfinite JSON")
    return json.loads(raw.decode("utf-8-sig"),parse_constant=fail)

def decode(raw):
    """Return structured ordered nodes. Unknown formats/types are never guessed."""
    if len(raw) > 32*1024*1024: raise ValueError("Definition too large for decoder")
    if not raw.startswith(MAGIC):
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
            raise ValueError("DTD/entity declarations unsupported")
        root=ET.fromstring(raw)
        count=0
        def walk(e,depth=0):
            nonlocal count
            count+=1
            if depth>96 or count>250000: raise ValueError("XML limit")
            return {"name":e.tag,"type":"text","value":(e.text or "").strip(),
                    "attributes":dict(e.attrib),"children":[walk(c,depth+1) for c in e]}
        return "plain_xml",walk(root)
    pos=5
    names=[]
    while True:
        end=raw.find(b"\0",pos)
        if end<0 or end-pos>4096 or len(names)>65535: raise ValueError("Invalid name table")
        if end==pos:
            pos+=1;break
        names.append(raw[pos:end].decode("utf-8"));pos=end+1
    nodes=0
    def section(start,limit,depth=0):
        nonlocal nodes
        if depth>96 or start+6>limit: raise ValueError("Invalid section")
        count, own=struct.unpack_from("<HI",raw,start)
        p=start+6
        if p+6*count>limit: raise ValueError("Invalid child table")
        descriptors=[(None,own)]
        for _ in range(count):
            idx, desc=struct.unpack_from("<HI",raw,p);p+=6
            if idx>=len(names): raise ValueError("Invalid name index")
            descriptors.append((names[idx],desc))
        offset=0; result=[]
        for name,desc in descriptors:
            nodes+=1
            if nodes>250000: raise ValueError("Node limit")
            end=desc&0x0fffffff; typ=desc>>28
            if end<offset or p+end>limit: raise ValueError("Invalid data offset")
            a,b=p+offset,p+end; chunk=raw[a:b];offset=end
            if typ==0:
                if a==b: value={"type":"section","value":None,"children":[]}
                else: value=section(a,b,depth+1)
            elif typ==1: value={"type":"string","value":chunk.decode("utf-8"),"children":[]}
            elif typ==2 and len(chunk) in (0,1,2,4,8):
                value={"type":"integer","value":int.from_bytes(chunk,"little",signed=True),"raw_hex":chunk.hex(),"children":[]}
            elif typ==3 and len(chunk)%4==0:
                vals=list(struct.unpack("<"+"f"*(len(chunk)//4),chunk))
                value={"type":"float32","value":[v if math.isfinite(v) else None for v in vals],
                       "nonfinite":sum(not math.isfinite(v) for v in vals),"children":[]}
            elif typ==4 and chunk in (b"",b"\0",b"\1"):
                value={"type":"boolean","value":chunk==b"\1","children":[]}
            elif typ==5: value={"type":"binary","value":None,"raw_hex":chunk.hex(),"children":[]}
            else: raise ValueError("Unsupported packed value type/length: %s/%s"%(typ,len(chunk)))
            if name is not None:value["name"]=name
            result.append(value)
        if p+offset!=limit: raise ValueError("Unconsumed section bytes")
        out=result[0];out["children"].extend(result[1:]);return out
    root=section(pos,len(raw));root["name"]="root"
    return "packed_xml",root

def discover(root):
    """Search known export trees, not unrelated documents or the entire drive."""
    root=Path(root).resolve()
    if not root.is_dir(): raise ValueError("Quartermaster folder does not exist")
    candidates=[root/"data"/"catalogue",root/"catalogue",root/"data"/"connector",root/"connector"]
    found=[p for p in candidates if p.is_dir()]
    # Support direct catalogue generation / export folder too.
    if (root/"manifest.json").is_file() or (root/"connector.json").is_file():
        found.append(root)
    if not found and (root/"data").is_dir():found.append(root/"data")
    # Include top-level data snapshots, but don't walk the tree twice.
    for p in (root,root/"data"):
        for n in ("connector.json","diagnostics.json","battle_context.json"):
            if (p/n).is_file() and not any((p/n).is_relative_to(x) for x in found):found.append(p/n)
    return list(dict.fromkeys(found))

def field_status(row):
    errors=row.get("field_errors",{})
    return {str(k) for k,v in errors.items()} if isinstance(errors,dict) else set()

def present(v):
    return v is not None and v!="" and v!=[] and v!={}

def child(node,name):
    return next((v for v in node.get("children",[]) if v.get("name")==name),None)

def node_value(n):
    if n is None:return None
    v=n.get("value")
    if isinstance(v,list) and len(v)==1:return v[0]
    return v

def same_value(a,b):
    if isinstance(a,bool) or isinstance(b,bool):return type(a)==type(b) and a==b
    try:return math.isclose(float(a),float(b),rel_tol=1e-6,abs_tol=1e-6)
    except (ValueError,TypeError,OverflowError):return a==b

def vehicle_name(row):
    name=row.get("vehicle_type",{}).get("name") or row.get("name")
    if not isinstance(name,str) or ":" not in name:return None
    nation,tag=name.split(":",1)
    if nation.lower() not in NATIONS:return None
    return nation.lower()+":"+tag.lower()

def analyse(c, write):
    """All source data stays local. Only counts and reviewed, narrow fields leave this stage."""
    t=collections.Counter();errors=collections.Counter(); defs={}; base_sets={}; derivatives=[]
    field_counts={}; comparison=collections.Counter(); conflict_examples=[]; classifications=collections.Counter()
    index=collections.defaultdict(lambda:collections.defaultdict(set))
    # Read stored bytes, not game packages. Select each manifest's exact referenced hashes.
    obs=list(c.db.execute("SELECT source,member,hash,kind FROM observations ORDER BY source,member,hash"))
    for source,member,h,kind in obs:
        index[source][member].add(h)
    manifests=[]
    seen=set(); decoded_nodes={}; semantic=semantic_v04.Evidence()
    for source,member,h,kind in obs:
        c.check()
        if kind=="game_definition_private":
            if h in decoded_nodes:
                node=decoded_nodes[h]
            elif h in seen:
                continue
            else:
                seen.add(h)
                try:
                    fmt,node=decode(c.read_object(h))
                    t[fmt]+=1
                    write(c.root/"decoded"/h[:2]/(h+".json"),json.dumps(node,ensure_ascii=True,allow_nan=False).encode())
                    decoded_nodes[h]=node
                except Exception as e:
                    t["undecoded"]+=1;errors["decode:"+type(e).__name__+":"+str(e)[:100]]+=1;continue
            semantic.add(member,h,node)
            # Only nation vehicle files; exclude list.xml and component tables.
            p=PurePosixPath(member.lower())
            parts=p.parts
            for i,part in enumerate(parts[:-1]):
                if part=="vehicles" and i+2==len(parts)-1 and parts[i+1] in NATIONS and p.suffix==".xml" and p.stem!="list":
                    key=parts[i+1]+":"+p.stem
                    defs.setdefault(key,{})[h]=node
                    break
        elif PurePosixPath(member).name=="manifest.json":
            manifests.append((source,member,h))
    verified=set()
    for source,member,h in manifests:
        c.check()
        if h in verified:continue
        try:
            m=parse_json(c.read_object(h));entries=m["files"]
            if not isinstance(entries,dict) or not entries:raise ValueError("Empty manifest")
            folder=PurePosixPath(member).parent
            rows={};hashes={};audit=any(p.startswith(("configuration-audit","supplemental-audit","targeted-audit")) for p in folder.parts) or bool(m.get("collector_version") and m.get("base_checksums") and not set(entries)<=set(catalogue_categories()))
            identity={k:m.get(k) for k in ("schema","collector_version","game_version","base_checksums")}
            for key,entry in entries.items():
                c.check()
                fn=entry.get("file",key+".json");expected=entry["sha256"]
                if PurePosixPath(fn).name!=fn or "\\" in fn:raise ValueError("Invalid file name")
                if expected not in index[source].get(str(folder/fn),set()):raise ValueError("Missing referenced observation")
                row=parse_json(c.read_object(expected))
                if audit:
                    if row.get("identity")!=identity or row.get("finished") is not True:raise ValueError("Audit identity")
                    if ":" in key:
                        cat,ident=key.split(":",1)
                        if row.get("category")!=cat or str(row.get("key"))!=ident:raise ValueError("Audit key")
                        canonical=json.dumps(row["data"],sort_keys=True,ensure_ascii=True,separators=(",",":"),allow_nan=False).encode("ascii")
                        if digest(canonical)!=row.get("data_sha256"):raise ValueError("Audit payload hash")
                        if cat=="vehicle" and str(row["data"].get("vehicle_id"))!=ident:raise ValueError("Vehicle ID")
                    elif str(row.get("vehicle_id"))!=key or len(row.get("configurations",[]))!=entry.get("count"):
                        raise ValueError("Configuration ID/count")
                elif isinstance(row.get("rows"),dict):
                    if row.get("category")!=key or row.get("game_version")!=m.get("game_version") or len(row["rows"])!=entry.get("count"):
                        raise ValueError("Catalogue identity/count")
                else:raise ValueError("Unsupported manifest data")
                rows[key]=row;hashes[key]=expected
            verified.add(h)
            if not audit and m.get("status")=="complete" and set(hashes)==set(catalogue_categories()) and not m.get("base_checksums"):
                base_sets[h]=(m,hashes,rows)
            else:derivatives.append((h,m,rows,audit))
        except InterruptedError:raise
        except Exception as e:errors["manifest:"+type(e).__name__+":"+str(e)[:100]]+=1
    versions=[]
    references=[]
    for base_h,(m,hashes,rows) in base_sets.items():
        c.check()
        linked=[(h,x,r,a) for h,x,r,a in derivatives if x.get("game_version")==m.get("game_version") and x.get("base_checksums")==hashes]
        catrows={k:v["rows"] for k,v in rows.items()}
        coverage={}
        for cat,items in catrows.items():
            counts=collections.Counter(); missing=collections.Counter()
            for row in items.values():
                if not isinstance(row,dict):continue
                for k,v in row.items():
                    if present(v):counts[k]+=1
                missing.update(field_status(row))
            coverage[cat]={"records":len(items),"populated_fields":dict(counts),"reported_field_errors":dict(missing)}
        audited_ids=set(); unresolved=collections.Counter(); observations=collections.Counter()
        # Compare actual IDs and field availability; never promote partial observations.
        for h,dm,items,audit in linked:
            for key,record in items.items():
                if not audit:continue
                data=record.get("data")
                if not isinstance(data,dict):
                    if key in catrows.get("vehicles",{}):observations["configuration_vehicles"]+=1
                    observations["calculated_configurations"]+=len(record.get("configurations",[]));continue
                if key.startswith("vehicle:"):
                    vid=key.split(":",1)[1]
                    if vid not in catrows.get("vehicles",{}):observations["unknown_audit_vehicle_id"]+=1;continue
                    audited_ids.add(vid)
                unresolved.update(field_status(data))
                observations["audit_records"]+=1
        refs=[]
        cls=collections.Counter();cmp=collections.Counter()
        for ident,row in catrows.get("vehicles",{}).items():
            c.check()
            if not isinstance(row,dict):continue
            if ident in audited_ids:group="previously_audited"
            elif row.get("isPremium") is True:group="marked_premium"
            elif row.get("isCollectible") is True:group="marked_collectible"
            elif row.get("isSecret") is True:group="marked_secret"
            else:group="availability_unconfirmed"
            cls[group]+=1
            name=vehicle_name(row);matches=defs.get(name,{})
            if len(matches)==1:
                cmp["name_matched"]+=1
                node=next(iter(matches.values()))
                # Same named field with explicit comparable scalar meaning.
                for xmltag,catkey in (("level","level"),):
                    a=node_value(child(node,xmltag));b=row.get(catkey)
                    if a is None or b is None:cmp["not_comparable"]+=1
                    elif same_value(a,b):cmp["equal"]+=1
                    else:
                        cmp["different"]+=1
                        if len(conflict_examples)<30:conflict_examples.append({"vehicle_id":ident,"field":catkey,"game":a,"catalogue":b})
            elif len(matches)>1:cmp["ambiguous_definition"]+=1
            else:cmp["no_name_match"]+=1
            # Narrow reference-only export; exclude raw paths, snapshots, descriptions,
            # arbitrary nested structures, user names and account-specific data.
            ref={"id":ident,"classification":group}
            for k in ("nationID","level","isPremium","isCollectible","isSecret"):
                v=row.get(k)
                if type(v) in (int,bool) and (type(v) is bool or 0<=v<=100000):ref[k]=v
            if name and re.fullmatch(r"[a-z]+:[a-z0-9_-]+",name):ref["internal_name"]=name
            refs.append(ref)
        versions.append({"game_version":m.get("game_version"),"base_manifest_sha256":base_h,
                         "linked_derivative_manifests":[h for h,_,_,_ in linked],
                         "catalogue_coverage":coverage,"vehicle_classification":dict(cls),
                         "audit_observations":dict(observations),"reported_audit_field_errors":dict(unresolved),
                         "definition_comparison":dict(cmp),
                         "semantic_comparison":semantic_v04.summarize(semantic,c,catrows,linked,m.get("game_version"))})
        references.append({"base_manifest_sha256":base_h,"game_version":m.get("game_version"),"vehicles":refs})
    result={"collector_version":"0.4.0","stored_observations":len(obs),"definition_files":dict(t),
            "unique_vehicle_definition_names":len(defs),"verified_manifests":len(verified),
            "base_generations":versions,"unlinked_derivative_manifests":sum(not any(dm.get("game_version")==m.get("game_version") and dm.get("base_checksums")==hsh for m,hsh,_ in base_sets.values()) for _,dm,_,_ in derivatives),
            "comparison_examples":conflict_examples,"remaining_questions":GAPS,
            "errors":dict(errors),"limitations":["Game definition bytes may be from a different game build; name and level comparisons are candidates, not verified same-version replacements.",
            "Legacy comparisons retained; expanded_reconciliation includes local module definitions, turret/gun membership, research targets and effect/mechanic evidence. Not all semantic mappings are complete.",
            "Field presence and raw error labels are not completeness or applicability proof.",
            "No missing values are invented. No published static pack; reference export is deliberately narrow."]}
    write(c.root/"analysis.json",json.dumps(result,indent=2,ensure_ascii=True,allow_nan=False).encode())
    write(c.root/"reference-preview.json",json.dumps({"schema":1,"purpose":"development preview, not static pack","generations":references},indent=2,ensure_ascii=True).encode())
    return result

def catalogue_categories():
    return ("vehicles","guns","turrets","chassis","engines","radios","ammunition","equipment","consumables","crew_perks","crew_books","maps","boosters","camouflage","styles")

def self_test():
    semantic_v04.self_test(decode)
    # Independent explicit binary fixture with one string, integer and float leaf.
    raw=MAGIC+b"\0"+b"level\0name\0speed\0\0"+struct.pack("<HI",3,0x10000000)+struct.pack("<HI",0,0x20000001)+struct.pack("<HI",1,0x10000005)+struct.pack("<HI",2,0x30000009)+b"\x05test"+struct.pack("<f",12.5)
    fmt,node=decode(raw)
    assert fmt=="packed_xml" and node_value(child(node,"level"))==5 and node_value(child(node,"speed"))==12.5
    assert decode(b"<tank><level>5</level></tank>")[0]=="plain_xml"
    try:decode(raw[:-1])
    except ValueError:pass
    else:raise AssertionError("Truncated binary accepted")
