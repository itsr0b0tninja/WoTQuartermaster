"""Bounded local XML decoder reused from Data Collector 0.4.0; no game data embedded."""
import math, struct, xml.etree.ElementTree as ET
MAGIC = b"\x45\x4e\xa1\x62"
def decode(raw):
    """Return structured ordered nodes. Unknown formats/types are never guessed."""
    if len(raw) > 32*1024*1024: raise ValueError("Definition too large for decoder")
    if not raw.startswith(MAGIC):
        if b"\0" in raw or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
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

