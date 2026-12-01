"""Structured, bounded local diagnostics; no network transport."""
from __future__ import annotations
from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import queue
import re
import threading
import time
import traceback
from uuid import uuid4
from .foundation import VERSION, MODES, atomic_text

CAPTURE = {'Normal': {'Normal','Error'}, 'Error': {'Error'}, 'Debug': {'Normal','Error','Debug'}, 'Trace': set(MODES)}
MIB = 1024 * 1024
# Structured fields are allowlisted. Free text must never be used to pass raw payloads.
SECRET = re.compile(r'(?i)\b(password|passwd|access[_ -]?token|refresh[_ -]?token|authorization|api[_ -]?key|secret|cookie|session[_ -]?token)\s*[:=]\s*(?:bearer\s+)?(?:"[^"\n]*"|\'[^\'\n]*\'|[^\s,;]+)')
PATH = re.compile(r'(?i)(?:[a-z]:[\\/]|\\\\|/(?:home|Users|mnt|tmp|opt|var|private)/)[^\n\r"\'<>|]+')

def clean(value):
    s = str(value)[:16000]
    s = SECRET.sub(lambda m: m.group(1)+'=[redacted]', s)
    s = re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+', 'Bearer [redacted]', s)
    s = PATH.sub('[path redacted]', s)
    return s

class Diagnostics:
    def __init__(self, root, mode='Debug', *, max_bytes=10*MIB, total_bytes=200*MIB, days=14, capacity=2048):
        if mode not in MODES: raise ValueError('Invalid log mode')
        if max_bytes <= 0 or total_bytes < max_bytes or days <= 0 or capacity <= 0: raise ValueError('Invalid logging limits')
        self.root = Path(root); self.root.mkdir(parents=True, exist_ok=True)
        for n in ('archive','crashes','reports'):
            p = self.root/n
            if p.is_symlink(): raise ValueError('Unsafe log subfolder')
            p.mkdir(exist_ok=True)
        self.path = self.root/'quartermaster.log'
        if self.path.is_symlink(): raise ValueError('Unsafe log file')
        self.session = uuid4().hex; self.mode = mode; self.previous = 'Debug' if mode=='Trace' else mode
        self.trace_until = time.monotonic()+1800 if mode=='Trace' else None
        self.max_bytes, self.total_bytes, self.days = max_bytes, total_bytes, days
        self.q = queue.Queue(capacity); self.lock = threading.RLock(); self.recent = deque(maxlen=2000)
        self.failures = 0; self.dropped = 0; self.accepting = True; self.stop = threading.Event(); self.duplicates = {}
        self._prune()
        self.thread = threading.Thread(target=self._write, name='qm-log-writer', daemon=True); self.thread.start()
    def set_mode(self, mode, seconds=1800):
        if mode not in MODES: raise ValueError('Invalid log mode')
        with self.lock:
            if mode=='Trace':
                if self.mode!='Trace': self.previous=self.mode
                self.trace_until=time.monotonic()+seconds
            else: self.previous=mode; self.trace_until=None
            self.mode=mode
        self.normal('Core','LOG_MODE',f'Logging mode changed to {mode}',force=True)
    def expire_trace(self):
        with self.lock:
            if self.trace_until is not None and time.monotonic()>=self.trace_until:
                self.set_mode(self.previous)
    def record(self, level, component, code, message, *, operation=None, duration_ms=None, exception=None, fatal=False, context=None, force=False):
        self.expire_trace()
        with self.lock:
            if not self.accepting: return
            if not force and level not in CAPTURE[self.mode]: return
            record=dict(time=datetime.now(timezone.utc).isoformat(timespec='milliseconds'), session=self.session, level=level,
                        component=clean(component), version=VERSION, event=clean(code), operation=clean(operation or uuid4().hex), message=clean(message))
            if duration_ms is not None: record['duration_ms']=duration_ms
            if fatal: record['fatal']=True
            if context: record['context']={k:clean(v) for k,v in context.items() if k in ('account_alias','vehicle','revision','task','formula_version','decision','reason','source','status')}
            if exception is not None: record['exception']=clean(''.join(traceback.format_exception(type(exception),exception,exception.__traceback__)))
            self.recent.append(record)
            try: self.q.put_nowait(record)
            except queue.Full:
                # Prefer preserving errors over queued low-priority records.
                if level=='Error':
                    with self.q.mutex:
                        for i, old in enumerate(self.q.queue):
                            if old['level']!='Error':
                                del self.q.queue[i]; self.q.unfinished_tasks-=1; self.q.queue.append(record); self.q.unfinished_tasks+=1; self.q.not_empty.notify(); break
                        else: self.failures+=1
                self.dropped+=1
    def normal(self,*a,**k): self.record('Normal',*a,**k)
    def error(self,*a,**k): self.record('Error',*a,**k)
    def debug(self,*a,**k): self.record('Debug',*a,**k)
    def trace(self,*a,**k): self.record('Trace',*a,**k)
    def _prune(self):
        try:
            files=sorted((p for p in (self.root/'archive').glob('*.log') if p.is_file() and not p.is_symlink()), key=lambda p:p.stat().st_mtime)
            total=sum(p.stat().st_size for p in files)+(self.path.stat().st_size if self.path.exists() else 0)
            for p in files:
                size=p.stat().st_size
                if time.time()-p.stat().st_mtime>self.days*86400 or total>self.total_bytes:
                    p.unlink(); total-=size
        except OSError: self.failures+=1
    def _append(self, records):
        if not records: return
        try:
            size=self.path.stat().st_size if self.path.exists() else 0
            f=None
            try:
                for record in records:
                    data=(json.dumps(record,ensure_ascii=False,default=str)+'\n').encode('utf-8')
                    if len(data)>self.max_bytes:
                        with self.lock: self.dropped+=1
                        continue
                    if size+len(data)>self.max_bytes and size:
                        if f: f.close(); f=None
                        os.replace(self.path,self.root/'archive'/f'{time.time_ns()}-{uuid4().hex[:6]}.log'); size=0
                    if f is None:f=self.path.open('ab')
                    f.write(data); size+=len(data)
            finally:
                if f:f.close()
            self._prune()
        except OSError:
            with self.lock: self.failures+=1; self.dropped+=len(records)
    def _write(self):
        # Repeated identical errors are coalesced within a short time window.
        pending={}
        last_flush=time.monotonic()
        while not self.stop.is_set() or not self.q.empty():
            batch=[]
            try: batch.append(self.q.get(timeout=.15))
            except queue.Empty: pass
            for _ in range(127):
                try: batch.append(self.q.get_nowait())
                except queue.Empty: break
            out=[]
            for r in batch:
                if r['level']=='Error' and not r.get('fatal'):
                    key=(r['component'],r['event'],r['message'],r.get('exception',''))
                    if key in pending:
                        pending[key][1]+=1
                    else:
                        out.append(r)
                        if len(pending)<2048: pending[key]=[r,0]
                else: out.append(r)
            if time.monotonic()-last_flush>=5 or self.stop.is_set():
                for r,count in pending.values():
                    if count: out.append(dict(r,repeat_count=count,message=r['message']+' (repeated)'))
                pending.clear(); last_flush=time.monotonic()
            self._append(out)
            for _ in batch: self.q.task_done()
        self._append([dict(r,repeat_count=count) for r,count in pending.values() if count])
        if self.dropped:
            self._append([dict(time=datetime.now(timezone.utc).isoformat(),session=self.session,level='Error',component='Core',version=VERSION,event='LOG_LOSS',operation=uuid4().hex,message=f'{self.dropped} entries dropped or failed to write')])
    def records(self):
        with self.lock: return list(self.recent)
    def read_history(self, limit=3000):
        records=deque(maxlen=limit)
        try:
            paths=sorted((self.root/'archive').glob('*.log'),key=lambda p:p.stat().st_mtime)[-3:]+[self.path]
            for p in paths:
                if p.is_symlink() or not p.exists(): continue
                with p.open(encoding='utf-8',errors='replace') as f:
                    for line in f:
                        try:
                            r=json.loads(line)
                            if isinstance(r,dict) and 'level' in r: records.append(r)
                        except ValueError: pass
        except OSError: pass
        return list(records)
    def problem(self, description=''):
        op=uuid4().hex; self.normal('Core','PROBLEM_MARKER',clean(description or 'Problem marked'),operation=op,force=True)
        return self.export('Problem-'+op[:12]+'.txt')
    def report(self, records=None, health=None):
        lines=[f'WoTQuartermaster {VERSION} diagnostic report',f'OS: {platform.system()} {platform.release()} ({platform.machine()})',f'Python: {platform.python_version()}',f'Logical CPUs: {os.cpu_count()}',f'Mode: {self.mode}',f'Log write failures: {self.failures}; dropped: {self.dropped}', 'No game integration or player database in this version.']
        if health: lines.append('Health: '+clean(health))
        for r in (self.records() if records is None else records):
            lines.append(' | '.join(clean(r.get(k,'')) for k in ('time','session','level','component','version','event','operation','message')))
            for key in ('context','duration_ms','exception','repeat_count','fatal'):
                if key in r: lines.append('  '+key+': '+clean(r[key]))
        return '\n'.join(lines)+'\n'
    def export(self, name):
        p=self.root/'reports'/Path(name).name; atomic_text(p,self.report()); return p
    def crash(self, exc):
        self.error('Recovery','FATAL',type(exc).__name__,exception=exc,fatal=True,force=True)
        try:
            p=self.root/'crashes'/f'{time.time_ns()}.txt'; atomic_text(p,self.report())
            for old in sorted((self.root/'crashes').glob('*.txt'))[:-10]: old.unlink()
        except OSError: self.failures+=1
    def close(self,timeout=3):
        with self.lock: self.accepting=False; self.stop.set()
        self.thread.join(timeout); return not self.thread.is_alive() and not self.failures
