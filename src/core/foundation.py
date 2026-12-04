"""Portable paths, validated settings, task lifecycle and game detection."""
from __future__ import annotations
import configparser
import io
import os
import queue
import sys
import tempfile
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from uuid import uuid4

VERSION = 'A-v0.4.0.1'
MODULE_CORE_VERSION = '0.4.0'
FOLDERS = ('modules', 'components', 'database', 'assets', 'cache', 'updates', 'backups', 'logs')
DEFAULTS = dict(game_path='', remember_window='yes', maximized='no', geometry='',
                always_on_top='no', auto_switch='yes', follow_vehicle='yes', include_free_xp='no',
                update_checks='yes', reference_auto='yes', third_party_modules='no', safe_modules='no', log_mode='Debug', theme='dark')
BOOL_KEYS = {k for k, v in DEFAULTS.items() if v in ('yes', 'no')}
MODES = ('Normal', 'Error', 'Debug', 'Trace')


def atomic_text(path: Path, value: str):
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def default_root():
    return Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2] / 'portable-alpha'


class Paths:
    def __init__(self, root):
        self.root = Path(root).resolve()
    def prepare(self):
        # Never adopt an existing legacy or unknown settings file as a new install.
        self.root.mkdir(parents=True, exist_ok=True)
        marker = self.root / '.quartermaster-alpha'
        if not marker.exists():
            conflicts = [n for n in ('settings.ini', 'data', *FOLDERS) if (self.root / n).exists()]
            if conflicts:
                raise ValueError('Choose a separate empty Alpha installation folder.')
            atomic_text(marker, 'quartermaster-alpha-installation-v1\n')
        elif marker.is_symlink() or marker.read_text(encoding='utf-8') != 'quartermaster-alpha-installation-v1\n':
            raise ValueError('Invalid Alpha installation marker.')
        for name in FOLDERS:
            p = self.root / name
            if p.is_symlink() or p.resolve().parent != self.root:
                raise ValueError('Portable folder escapes installation: ' + name)
            p.mkdir(exist_ok=True)
        for name in ('settings.ini', '.running', '.instance.lock'):
            if (self.root / name).is_symlink():
                raise ValueError('Unsafe installation file: ' + name)
        if not (self.root / 'settings.ini').exists():
            Settings(self.root).update()
        return self


class Settings:
    def __init__(self, root):
        self.path = Path(root) / 'settings.ini'
        self.values = DEFAULTS.copy()
        self.warnings = []
        if self.path.exists():
            try:
                p = configparser.ConfigParser(interpolation=None)
                with self.path.open(encoding='utf-8') as f: p.read_file(f)
                if not p.has_section('Application'): raise ValueError('missing Application section')
                for k in DEFAULTS:
                    if k in p['Application']:
                        v = p['Application'][k]
                        if self.valid(k, v): self.values[k] = v
                        else: self.warnings.append('Invalid setting: ' + k)
            except (OSError, ValueError, configparser.Error, UnicodeError):
                self.warnings.append('Unreadable settings; defaults used')
    @staticmethod
    def valid(key, value):
        if not isinstance(value, str) or len(value) > 16384 or '\x00' in value or '\n' in value or '\r' in value: return False
        if key in BOOL_KEYS: return value in ('yes', 'no')
        if key == 'log_mode': return value in MODES
        if key == 'theme': return value == 'dark'
        return key in DEFAULTS
    def flag(self, key): return self.values[key] == 'yes'
    def update(self, **changes):
        if not all(self.valid(k, v) for k, v in changes.items()): raise ValueError('Invalid settings value')
        updated = self.values | changes
        p = configparser.ConfigParser(interpolation=None); p['Application'] = updated
        s = io.StringIO(); p.write(s); atomic_text(self.path, s.getvalue())
        self.values = updated


def game_candidate(path):
    try:
        p = Path(path).expanduser().resolve()
        return p if (p / 'WorldOfTanks.exe').is_file() and (p / 'version.xml').is_file() else None
    except (OSError, ValueError): return None


def detect_game():
    candidates = [Path(r'C:\Games') / n for n in ('World_of_Tanks_EU', 'World_of_Tanks', 'World_of_Tanks_NA', 'World_of_Tanks_ASIA')]
    if os.name == 'nt':
        for d in ('ProgramFiles', 'ProgramFiles(x86)'):
            if os.environ.get(d): candidates.append(Path(os.environ[d]) / 'World_of_Tanks')
    return next((p for c in candidates if (p := game_candidate(c))), None)


class Events:
    """Main-thread delivery; failing subscribers cannot stop other subscribers."""
    def __init__(self, logger): self.logger, self.handlers = logger, {}
    def subscribe(self, name, callback): self.handlers.setdefault(name, []).append(callback)
    def unsubscribe(self, name, callback):
        handlers=self.handlers.get(name,[])
        if callback in handlers: handlers.remove(callback)
        if not handlers:self.handlers.pop(name,None)
    def emit(self, name, value=None):
        for callback in tuple(self.handlers.get(name, ())):
            try: callback(value)
            except Exception as e: self.logger.error('Core', 'EVENT_CALLBACK_FAILED', name, exception=e)


class Tasks:
    """Bounded, priority-ordered cooperative jobs. No UI access from workers."""
    def __init__(self, logger, workers=2, capacity=32):
        self.log, self.q, self.lock = logger, queue.PriorityQueue(capacity), threading.Lock()
        self.jobs, self.threads, self.sequence, self.closed = {}, [], 0, False
        for i in range(workers):
            t = threading.Thread(target=self._work, name=f'qm-task-{i}', daemon=True); t.start(); self.threads.append(t)
    def submit(self, key, fn, priority=10):
        with self.lock:
            if self.closed: raise RuntimeError('Task manager closed')
            previous = self.jobs.get(key)
            if previous and not previous[0].done(): return previous[0]
            future, cancel = Future(), threading.Event(); self.sequence += 1; op = uuid4().hex
            self.jobs[key] = (future, cancel)
            try: self.q.put_nowait((priority, self.sequence, key, fn, future, cancel, op, time.monotonic()))
            except queue.Full:
                self.jobs.pop(key); self.log.error('Tasks', 'QUEUE_FULL', key); raise
            return future
    def _work(self):
        while True:
            try: _, _, key, fn, future, cancel, op, queued = self.q.get(timeout=.1)
            except queue.Empty:
                if self.closed: return
                continue
            start = time.monotonic()
            try:
                if cancel.is_set(): future.cancel()
                if future.set_running_or_notify_cancel():
                    if 'suitability' in key or 'playstyle-preferences' in key:self.log.debug('Tasks','TASK_QUEUE_WAIT',key,operation=op,duration_ms=round((start-queued)*1000,2))
                    self.log.debug('Tasks', 'TASK_START', key, operation=op)
                    try: future.set_result(fn(cancel))
                    except Exception as e:
                        self.log.error('Tasks', 'TASK_FAILED', key, operation=op, exception=e); future.set_exception(e)
                    self.log.debug('Tasks', 'TASK_END', key, operation=op, duration_ms=round((time.monotonic()-start)*1000, 2))
            finally:
                with self.lock:
                    # A completed Future may already have been replaced by a new request.
                    if self.jobs.get(key, (None,))[0] is future: self.jobs.pop(key, None)
                self.q.task_done()
    def cancel(self, key):
        with self.lock:
            job = self.jobs.get(key)
        if job:
            f, c = job
            c.set(); f.cancel()
    def active(self):
        with self.lock: return len(self.jobs)
    def close(self, timeout=3):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
        for f, c in jobs: c.set(); f.cancel()
        end = time.monotonic()+timeout
        for t in self.threads: t.join(max(0, end-time.monotonic()))
        return not any(t.is_alive() for t in self.threads)
