"""WoTQuartermaster Data Collector 0.4.0. Local evidence only."""
import argparse
import hashlib
import json
import os
import queue
import re
import sqlite3
import sys
import tempfile
import threading
import time
import zipfile
import analysis_v02
from pathlib import Path, PurePosixPath

VERSION = "0.4.0"
MAX_BYTES = 128 * 1024 * 1024
MAX_RUN_BYTES = 4 * 1024**3
CATEGORIES = ("vehicles", "guns", "turrets", "chassis", "engines", "radios",
              "ammunition", "equipment", "consumables", "crew_perks", "crew_books",
              "maps", "boosters", "camouflage", "styles")
AUDITS = ("configuration-audit", "supplemental-audit", "targeted-audit")
DEFINITION_PREFIXES = ("scripts/item_defs/", "scripts/arena_defs/", "arena_defs/",
                       "scripts/vehicle_defs/", "scripts/vehicles/")
PLAN = {
    "vehicles/modules/ammunition/maps": "Catalogue and game definitions; normalize IDs, units and availability later.",
    "research": "Catalogue unlocks; verify native automatic unlocks, all six artillery cases.",
    "configurations": "Configuration audit; calculated candidates are not proof of load legality.",
    "equipment/consumables/perks": "Catalogue and supplementary audit; validate slot/combination/effect rules.",
    "mechanics": "Targeted audit; finite wheeled fields, special-mode flags and remaining unknowns.",
    "economy": "Base definitions plus separate account quotes; verify complete preparation and removal costs.",
    "account/battles": "Private connector snapshots and history only; actual PvP results require gameplay.",
    "matchmaking/rules": "Research during development; preserve agreed tier brackets. Do not rescan them."
}

def sha(data):
    return hashlib.sha256(data).hexdigest()

def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")

def parse(raw):
    def bad(x):
        raise ValueError("Nonfinite JSON: " + x)
    return json.loads(raw.decode("utf-8-sig"), parse_constant=bad)

def safe_name(name):
    name = name.replace("\\", "/")
    p = PurePosixPath(name)
    if not name or p.is_absolute() or ".." in p.parts or ":" in name or "\x00" in name:
        raise ValueError("Unsafe member name")
    return str(p)

def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def collectable(name):
    p = PurePosixPath(name)
    low = p.name.lower()
    if low in ("connector.json", "diagnostics.json", "battle_context.json", "version.xml"):
        return True
    if re.fullmatch(r"(connector|diagnostics)(\s*\(\d+\))?\.json", low):
        return True
    return p.suffix.lower() in (".json", ".jsonl") and (
        low in ("manifest.json", "progress.json", "enrichment.json") or
        p.stem in CATEGORIES or
        any(part.startswith(AUDITS + ("catalogue", "enrichment", "history")) for part in p.parts) or
        low in ("battles.jsonl", "battle_results.jsonl", "configurations.jsonl", "account.jsonl"))

class Collector:
    def __init__(self, root, notify=lambda s: None, stopped=lambda: False):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.notify = notify
        self.stopped = stopped
        self.db = sqlite3.connect(self.root / "evidence.sqlite3")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS objects(hash TEXT PRIMARY KEY, bytes INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS observations(
          source TEXT NOT NULL, member TEXT NOT NULL, hash TEXT NOT NULL,
          kind TEXT NOT NULL, observed REAL NOT NULL,
          PRIMARY KEY(source,member,hash));
        """)
        self.bytes = 0
        self.new = 0
        self.reused = 0
        self.warnings = []
        self.generations = []
        self.snapshots = []
        self.game_files = 0
        self.sources = []
        self.start = time.monotonic()

    def close(self):
        self.db.close()

    def check(self):
        if self.stopped():
            raise InterruptedError("Stopped by user; saved evidence retained")

    def warn(self, message):
        self.warnings.append(str(message))
        self.notify("Warning: " + str(message))

    def add(self, source, name, raw, kind):
        self.check()
        if len(raw) > MAX_BYTES or self.bytes + len(raw) > MAX_RUN_BYTES:
            raise ValueError("Collection size limit reached")
        self.bytes += len(raw)
        digest = sha(raw)
        path = self.root / "raw" / digest[:2] / digest
        if path.exists() and sha(path.read_bytes()) == digest:
            self.reused += 1
        else:
            atomic(path, raw)
            self.new += 1
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO objects VALUES (?,?)", (digest, len(raw)))
            self.db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?)",
                            (source, name, digest, kind, time.time()))
        return digest

    def collect(self, path):
        path = Path(path).resolve()
        self.sources.append(str(path))
        if path.is_dir():
            source = str(path)
            records = {}
            for base, dirs, files in os.walk(path, followlinks=False):
                self.check()
                dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()
                           and d not in ("collector-data", ".git", "__pycache__")]
                for f in sorted(files):
                    item = Path(base) / f
                    name = item.relative_to(path).as_posix()
                    if item.is_symlink():
                        continue
                    if item.suffix.lower() == ".zip" and any(x in f.lower() for x in
                            ("audit", "catalogue", "enrichment", "connector")):
                        self.collect(item)
                    elif collectable(name):
                        self.capture(source, name, lambda p=item: p.read_bytes(), item.stat().st_size, records)
            self.validate(source, records)
        elif path.suffix.lower() == ".zip":
            self.collect_zip(path)
        elif path.is_file() and path.suffix.lower() in (".json", ".jsonl"):
            records = {}
            self.capture(str(path), path.name, path.read_bytes, path.stat().st_size, records)
            self.validate(str(path), records)
        else:
            raise ValueError("Select an export folder, ZIP, JSON or JSONL file")

    def capture(self, source, name, read, size, records):
        self.check()
        try:
            if size > MAX_BYTES or self.bytes + size > MAX_RUN_BYTES:
                raise ValueError("Collection size limit reached")
            raw = read()
            kind = "connector_evidence_private"
            digest = self.add(source, name, raw, kind)
            records[name] = digest
            if name.endswith(".json"):
                obj = parse(raw)
                if isinstance(obj, dict) and "connector_version" in obj and (
                        "account" in obj or "data" in obj or "sections" in obj):
                    sections = obj.get("sections", {})
                    self.snapshots.append({
                        "game_version": obj.get("game_version"),
                        "connector_version": obj.get("connector_version"),
                        "status": obj.get("status"),
                        "sections": {k: v.get("status", "present") if isinstance(v, dict)
                                     else "present" for k,v in sections.items()},
                        "battle_results_observed": obj.get("battle_results", {}).get("results_observed"),
                        "catalogue_claimed_categories": sorted(obj.get("catalogue", {}).get("files", {}))
                    })
            self.notify("Captured " + name)
        except InterruptedError:
            raise
        except Exception as e:
            self.warn(name + ": " + str(e))

    def collect_zip(self, path):
        source = str(path)
        records = {}
        with zipfile.ZipFile(path) as z:
            seen = set()
            for info in z.infolist():
                self.check()
                if info.is_dir():
                    continue
                try:
                    name = safe_name(info.filename)
                    if name in seen:
                        raise ValueError("Duplicate archive member")
                    seen.add(name)
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError("Symbolic link in archive")
                    if collectable(name):
                        self.capture(source, name, lambda i=info: z.read(i), info.file_size, records)
                except InterruptedError:
                    raise
                except Exception as e:
                    self.warn(str(e))
        self.validate(source, records)

    def read_object(self, digest):
        raw = (self.root / "raw" / digest[:2] / digest).read_bytes()
        if sha(raw) != digest:
            raise ValueError("Local evidence hash mismatch")
        return raw

    def validate(self, source, records):
        for name, digest in sorted(records.items()):
            self.check()
            if PurePosixPath(name).name != "manifest.json":
                continue
            try:
                m = parse(self.read_object(digest))
                entries = m.get("files")
                if not isinstance(entries, dict) or not entries:
                    self.warn(name + ": unsupported or empty manifest")
                    continue
                folder = PurePosixPath(name).parent
                audit = any(p.startswith(AUDITS) for p in folder.parts)
                identity = {k:m.get(k) for k in ("schema","collector_version","game_version","base_checksums")}
                result = {"manifest_sha256":digest, "kind": "audit" if audit else "catalogue_or_enrichment",
                          "game_version":m.get("game_version"),"manifest_status":m.get("status"),
                          "collection_finished":m.get("collection_finished"),
                          "expected_files":len(entries),"verified_files":0,"failed_files":0,
                          "verified_rows":{},"row_status":{},"missing_fields":{},
                          "base_checksums":m.get("base_checksums",{})}
                for key, entry in entries.items():
                    self.check()
                    try:
                        fn = entry.get("file", key + ".json")
                        if safe_name(fn) != fn or "/" in fn:
                            raise ValueError("Invalid manifest filename")
                        loc = str(folder / fn)
                        h = records.get(loc)
                        if not h or h != entry.get("sha256"):
                            raise ValueError("Missing file or checksum mismatch")
                        row = parse(self.read_object(h))
                        if audit:
                            if row.get("identity") != identity or row.get("finished") is not True:
                                raise ValueError("Audit identity/finished mismatch")
                            if ":" in key:
                                cat, ident = key.split(":",1)
                                if row.get("category") != cat or str(row.get("key")) != ident:
                                    raise ValueError("Audit row key mismatch")
                                data = row["data"]
                                if sha(canonical(data)) != row.get("data_sha256"):
                                    raise ValueError("Canonical data checksum mismatch")
                                if cat == "vehicle" and str(data.get("vehicle_id")) != ident:
                                    raise ValueError("Vehicle ID mismatch")
                                status = str(data.get("status","unknown"))
                                for field in data.get("field_errors", {}):
                                    result["missing_fields"][field] = result["missing_fields"].get(field,0)+1
                                result["verified_rows"][cat] = result["verified_rows"].get(cat,0)+1
                            else:
                                configs = row.get("configurations",[])
                                if str(row.get("vehicle_id")) != key or len(configs) != entry.get("count"):
                                    raise ValueError("Configuration ID/count mismatch")
                                status = "candidates_not_load_verified"
                                result["verified_rows"]["configurations"] = result["verified_rows"].get("configurations",0)+len(configs)
                                result["verified_rows"]["vehicle"] = result["verified_rows"].get("vehicle",0)+1
                            result["row_status"][status] = result["row_status"].get(status,0)+1
                        elif isinstance(row.get("rows"),dict):
                            if row.get("game_version") != m.get("game_version") or row.get("category") != key:
                                raise ValueError("Catalogue row identity mismatch")
                            if len(row["rows"]) != entry.get("count"):
                                raise ValueError("Catalogue row count mismatch")
                            result["verified_rows"][key] = len(row["rows"])
                        else:
                            # Hash-verified evidence, not semantic validation.
                            result["row_status"]["hash_only"] = result["row_status"].get("hash_only",0)+1
                        result["verified_files"] += 1
                    except InterruptedError:
                        raise
                    except Exception as e:
                        result["failed_files"] += 1
                        self.warn(name + " / " + str(key) + ": " + str(e))
                self.generations.append(result)
            except InterruptedError:
                raise
            except Exception as e:
                self.warn(name + ": " + str(e))

    def game(self, root):
        root = Path(root).resolve()
        if not (root / "version.xml").is_file() or not (root / "res").is_dir():
            raise ValueError("Not a World of Tanks installation root (version.xml and res required)")
        source = str(root)
        self.sources.append(source)
        self.add(source,"version.xml",(root/"version.xml").read_bytes(),"game_definition_private")
        for prefix in DEFINITION_PREFIXES:
            base = root / "res" / prefix
            if not base.is_dir():
                continue
            for item in base.rglob("*"):
                self.check()
                if not item.is_file() or item.is_symlink() or item.suffix.lower() not in (".xml",".def",".json",".dat"):
                    continue
                try:
                    if item.stat().st_size > MAX_BYTES:
                        raise ValueError("File too large")
                    self.add(source,item.relative_to(root).as_posix(),item.read_bytes(),"game_definition_private")
                    self.game_files += 1
                except InterruptedError:
                    raise
                except Exception as e:
                    self.warn(str(e))
        for pkg in sorted((root/"res"/"packages").glob("*.pkg")):
            self.check()
            self.notify("Inspecting package " + pkg.name)
            try:
                with zipfile.ZipFile(pkg) as z:
                    for info in z.infolist():
                        self.check()
                        name = safe_name(info.filename)
                        if name.startswith("res/"):
                            name = name[4:]
                        if (not info.is_dir() and name.startswith(DEFINITION_PREFIXES)
                                and PurePosixPath(name).suffix.lower() in (".xml",".def",".json",".dat")):
                            if info.file_size > MAX_BYTES or self.bytes + info.file_size > MAX_RUN_BYTES:
                                self.warn("Skipped oversized definition: " + name)
                                continue
                            self.add(source,pkg.name+"/"+name,z.read(info),"game_definition_private")
                            self.game_files += 1
            except InterruptedError:
                raise
            except Exception as e:
                self.warn(pkg.name + ": " + str(e))
        if not self.game_files:
            self.warn("No supported definition files found; native exports still required")
        self.notify("Game definitions retained as raw evidence; packed XML decoding not implemented")

    def report(self, status="finished"):
        result = {"collector_version":VERSION,"schema":1,"status":status,
                  "new_objects":self.new,"reused_objects":self.reused,
                  "bytes_read":self.bytes,"elapsed_seconds":round(time.monotonic()-self.start,3),
                  "stored_objects":self.db.execute("SELECT COUNT(*) FROM objects").fetchone()[0],
                  "observations":self.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],
                  "game_definition_files":self.game_files,"generations":self.generations,
                  "snapshots":self.snapshots,"warnings":self.warnings,
                  "coverage_plan":PLAN,
                  "limitations":["Verified file integrity is not complete game-mechanic coverage.",
                                 "Unlinked generations must not be merged as a baseline.",
                                 "No static pack or new native mod in 0.4.0.",
                                 "All raw evidence is private until reviewed and sanitized."]}
        atomic(self.root/"coverage.json", json.dumps(result,indent=2,ensure_ascii=True).encode())
        return result

    def export(self, dest):
        """Explicit local private archive, not a static pack."""
        dest = Path(dest).resolve()
        if dest.is_relative_to(self.root.resolve()):
            raise ValueError("Choose export outside collector-data")
        dest.parent.mkdir(parents=True,exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=dest.parent,suffix=".zip")
        os.close(fd)
        try:
            with zipfile.ZipFile(temp,"w",zipfile.ZIP_DEFLATED) as z:
                if (self.root/"coverage.json").exists():
                    z.write(self.root/"coverage.json","coverage.json")
                rows = list(self.db.execute("SELECT source,member,hash,kind,observed FROM observations ORDER BY source,member,observed"))
                z.writestr("private-index.json",json.dumps(rows,ensure_ascii=True))
                for (digest,) in self.db.execute("SELECT hash FROM objects ORDER BY hash"):
                    self.check()
                    z.writestr("raw/"+digest,self.read_object(digest))
            os.replace(temp,dest)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

def portable_root():
    return (Path(sys.executable).resolve().parent if getattr(sys,"frozen",False)
            else Path(__file__).resolve().parent) / "collector-data"

def self_test():
    analysis_v02.self_test()
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        data = {"vehicle_id":1,"status":"partial","field_errors":{"xphysics":"ValueError"}}
        ident = {"schema":1,"collector_version":"0.0.12","game_version":"test","base_checksums":{}}
        row = dict(identity=ident,category="vehicle",key="1",finished=True,data=data,data_sha256=sha(canonical(data)))
        raw = canonical(row)
        manifest = dict(ident,files={"vehicle:1":{"file":"vehicle-1.json","sha256":sha(raw)}},
                        status="partial",collection_finished=True)
        source = root/"targeted-audit-v2.zip"
        with zipfile.ZipFile(source,"w") as z:
            z.writestr("targeted-audit-v2/manifest.json",canonical(manifest))
            z.writestr("targeted-audit-v2/vehicle-1.json",raw)
            z.writestr("../escape.json","{}")
        c = Collector(root/"collector-data")
        try:
            c.collect(source)
            assert c.generations[0]["verified_files"] == 1
            assert c.generations[0]["row_status"] == {"partial":1}
            assert c.generations[0]["missing_fields"] == {"xphysics":1}
            assert c.warnings and not (root/"escape.json").exists()
            c.collect(source)
            assert c.new == 2 and c.reused == 2
            game = root/"game"
            (game/"res"/"packages").mkdir(parents=True)
            (game/"version.xml").write_text("<version>test</version>")
            with zipfile.ZipFile(game/"res"/"packages"/"scripts.pkg","w") as z:
                z.writestr("scripts/item_defs/vehicles/test.xml",b"<tank/>")
                z.writestr("textures/not-needed.xml",b"<no/>")
            c.game(game)
            assert c.game_files == 1
            c.report()
            c.export(root/"private.zip")
            with zipfile.ZipFile(root/"private.zip") as z:
                assert z.testzip() is None
                assert len([x for x in z.namelist() if x.startswith("raw/")]) == 4
            # Damaged manifest file must not be counted as verified.
            broken = root/"targeted-audit-broken.zip"
            with zipfile.ZipFile(broken,"w") as z:
                z.writestr("targeted-audit-v2/manifest.json",canonical(manifest))
                z.writestr("targeted-audit-v2/vehicle-1.json",b"{}")
            c.collect(broken)
            assert c.generations[-1]["verified_files"] == 0
            assert c.generations[-1]["failed_files"] == 1
            assert c.report()["stored_objects"] == 5
        finally:
            c.close()

def gui(smoke=False):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    win = tk.Tk()
    win.title("WoTQuartermaster Data Collector " + VERSION)
    win.geometry("850x610")
    win.minsize(660,420)
    q = queue.Queue()
    stop = threading.Event()
    active = False
    chosen = []
    settings = {}
    try:
        settings = parse((portable_root()/"settings.json").read_bytes())
    except Exception: pass
    game_root = tk.StringVar(value=settings.get("game_folder",""))
    qm_root = tk.StringVar(value=settings.get("quartermaster_folder",""))
    status = tk.StringVar(value="Ready. Select existing exports or game installation.")
    frame = ttk.Frame(win,padding=12)
    frame.pack(fill="both",expand=True)
    ttk.Label(frame,text="WoTQuartermaster Data Collector 0.4.0",font=("Segoe UI",16,"bold")).pack(anchor="w")
    ttk.Label(frame,text="Development evidence only · no game or Quartermaster changes").pack(anchor="w",pady=(0,8))
    listing = tk.Listbox(frame,height=5)
    listing.pack(fill="x")
    row = ttk.Frame(frame); row.pack(fill="x",pady=5)
    controls = []
    def add_paths(paths):
        for p in paths:
            if p and p not in chosen:
                chosen.append(p); listing.insert("end",p)
    def button(parent,label,command):
        b=ttk.Button(parent,text=label,command=command)
        b.pack(side="left",padx=(0,5)); controls.append(b)
        return b
    button(row,"Add export folder",lambda:add_paths([filedialog.askdirectory()]))
    button(row,"Add ZIP / JSON",lambda:add_paths(filedialog.askopenfilenames(filetypes=[("Exports","*.zip *.json *.jsonl"),("All files","*.*")])))
    def clear():
        chosen.clear(); listing.delete(0,"end")
    button(row,"Clear selection",clear)
    row = ttk.Frame(frame); row.pack(fill="x",pady=4)
    ttk.Label(row,text="Quartermaster folder:").pack(side="left")
    qe=ttk.Entry(row,textvariable=qm_root);qe.pack(side="left",fill="x",expand=True,padx=5)
    controls.append(qe)
    button(row,"Browse",lambda:qm_root.set(filedialog.askdirectory()))
    row = ttk.Frame(frame); row.pack(fill="x",pady=4)
    ttk.Label(row,text="Game folder (optional):").pack(side="left")
    entry=ttk.Entry(row,textvariable=game_root);entry.pack(side="left",fill="x",expand=True,padx=5)
    controls.append(entry)
    button(row,"Browse",lambda:game_root.set(filedialog.askdirectory()))
    bar=ttk.Progressbar(frame,mode="indeterminate");bar.pack(fill="x",pady=8)
    ttk.Label(frame,textvariable=status,wraplength=780).pack(anchor="w")
    log=tk.Text(frame,height=14,wrap="word",state="disabled");log.pack(fill="both",expand=True)
    row=ttk.Frame(frame);row.pack(fill="x",pady=8)
    def worker(paths, game, dest, qm, mode):
        c=None
        try:
            c=Collector(portable_root(),lambda s:q.put(("log",s)),stop.is_set)
            if dest:
                c.export(dest)
                q.put(("log","Private archive exported: "+dest))
            else:
                if mode=="collect":
                    if qm:
                        discovered=analysis_v02.discover(qm)
                        if not discovered:c.warn("No known Quartermaster export folders found")
                        for p in discovered:
                            c.notify("Discovered "+str(p));c.collect(p)
                    for p in paths:c.collect(p)
                    if game:c.game(game)
                    c.report()
                c.notify("Analysing saved evidence...")
                r=analysis_v02.analyse(c,atomic)
                q.put(("log","Analysis finished. See analysis.json and reference-preview.json.\n"+json.dumps({"definition_files":r["definition_files"],"verified_manifests":r["verified_manifests"],"base_generations":len(r["base_generations"]),"errors":r["errors"]},indent=2)))
            q.put(("done","Finished"))
        except Exception as e:
            if c and not dest:
                c.report("stopped" if isinstance(e,InterruptedError) else "error")
            q.put(("done",str(e)))
        finally:
            if c:c.close()
    def begin(dest=None,mode="analyse"):
        nonlocal active
        if active:return
        if not dest and mode=="collect" and not chosen and not game_root.get() and not qm_root.get():
            messagebox.showinfo("Choose a source","Add exports or select a game folder.");return
        if not dest:
            try: atomic(portable_root()/"settings.json",canonical({"game_folder":game_root.get(),"quartermaster_folder":qm_root.get()}))
            except Exception as e: messagebox.showerror("Settings",str(e));return
        active=True;stop.clear()
        for b in controls:b.configure(state="disabled")
        stop_btn.configure(state="normal")
        status.set("Collecting / validating..." if not dest else "Exporting private evidence...")
        bar.start(12)
        threading.Thread(target=worker,args=(list(chosen),game_root.get(),dest,qm_root.get(),mode),daemon=True).start()
    def export():
        if not messagebox.askyesno("Private evidence","This archive may contain account information and game files. Keep it private. Export locally?"):return
        dest=filedialog.asksaveasfilename(defaultextension=".zip",initialfile="WoTQM-private-evidence.zip")
        if dest:begin(dest)
    button(row,"Analyse saved data",begin)
    button(row,"Collect + analyse",lambda:begin(mode="collect"))
    stop_btn=ttk.Button(row,text="Stop",command=stop.set,state="disabled");stop_btn.pack(side="left",padx=5)
    button(row,"Export private evidence",export)
    def open_data():
        p=portable_root();p.mkdir(exist_ok=True)
        if os.name=="nt":os.startfile(str(p))
        else:messagebox.showinfo("Data folder",str(p))
    button(row,"Open data folder",open_data)
    def tick():
        nonlocal active
        try:
            for _ in range(100):
                kind,s=q.get_nowait()
                log.configure(state="normal");log.insert("end",s+"\n");log.see("end");log.configure(state="disabled")
                if kind=="done":
                    active=False;bar.stop();status.set(s);stop_btn.configure(state="disabled")
                    for b in controls:b.configure(state="normal")
        except queue.Empty:pass
        win.after(100,tick)
    def closing():
        if active:
            stop.set()
            status.set("Stopping; close after saved evidence is flushed.")
        else:win.destroy()
    win.protocol("WM_DELETE_WINDOW",closing)
    win.after(100,tick)
    if smoke:win.after(300,win.destroy)
    win.mainloop()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--ui-smoke",action="store_true")
    p.add_argument("--source",action="append",default=[])
    p.add_argument("--game")
    p.add_argument("--quartermaster")
    p.add_argument("--analyse",action="store_true")
    p.add_argument("--output")
    args=p.parse_args()
    if args.self_test:self_test();return
    if args.ui_smoke:gui(True);return
    if args.source or args.game or args.analyse or args.quartermaster:
        c=Collector(Path(args.output) if args.output else portable_root())
        try:
            if args.quartermaster:
                for x in analysis_v02.discover(args.quartermaster):c.collect(x)
            for x in args.source:c.collect(x)
            if args.game:c.game(args.game)
            if not args.analyse or args.source or args.game or args.quartermaster:c.report()
            analysis_v02.analyse(c,atomic)
        finally:c.close()
    else:gui()

if __name__=="__main__":
    main()
