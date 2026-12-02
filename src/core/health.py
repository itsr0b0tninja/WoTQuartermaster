from __future__ import annotations
import time
import psutil

class Health:
    def __init__(self, logger, tasks):
        self.logger,self.tasks=logger,tasks
        self.process=psutil.Process(); self.process.cpu_percent(None)
        self.last=None; self.delay=None; self.last_summary=time.monotonic()
        self.latest={}
    def start_monitor(self):
        self.last=time.monotonic(); self.delay=None
    def tick(self):
        now=time.monotonic()
        if self.last is None:
            self.last=now; return
        self.delay=max(0,(now-self.last-.1)*1000); self.last=now
        if self.delay>150:
            self.logger.debug('Performance','UI_DELAY','Event loop delay',duration_ms=round(self.delay,1))
    def sample(self):
        try:
            cpu=round(self.process.cpu_percent(None),1); ram=round(self.process.memory_info().rss/1048576,1)
        except (psutil.Error,OSError): cpu=ram=None
        self.latest={'cpu_percent':cpu,'ram_mib':ram,'ui_delay_ms':round(self.delay,1) if self.delay is not None else None,'tasks':self.tasks.active(), 'logging':'Degraded' if self.logger.failures or self.logger.dropped else 'Running'}
        if time.monotonic()-self.last_summary>=60:
            self.logger.debug('Performance','HEALTH_SAMPLE',str(self.latest)); self.last_summary=time.monotonic()
        return self.latest.copy()
