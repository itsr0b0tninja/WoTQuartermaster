"""Account-scoped selectors and read-only suitability. GUI never reads DBs."""
import time
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QComboBox,QLabel,QPushButton,QLineEdit
from .vehicle_table import table,fill


def label(text=''):
    w=QLabel(text);w.setTextFormat(Qt.TextFormat.PlainText);w.setWordWrap(True);return w


class PreferenceController:
    """One shared asynchronous preference snapshot/writer for both selectors.
    Submit to the existing core task lifecycle; never wait on the GUI thread.
    A pending write disables both selectors until the durable mirror is ready.
    """
    def __init__(self,service,tasks,events,log):
        self.service=service;self.tasks=tasks;self.events=events;self.log=log
        self.state={};self.job=None;self.writing=False;self.pending=None;self.next_read=0;self.error='';self.mirror_warning=False
    @property
    def busy(self):return self.pending is not None or self.writing
    def tick(self):
        if self.job is not None and self.job.done():
            try:
                result=self.job.result()
                if isinstance(result,dict):
                    self.state=result
                    if self.writing:
                        self.mirror_warning=not result.get('battle_capture_ready',True);self.error='';self.events.emit('core_playstyle_changed',None)
                else:raise ValueError('Preference task unavailable')
            except Exception:
                self.error='Selection not saved; account or database unavailable.' if self.writing else 'Saved preferences unavailable.'
                self.next_read=0 if self.writing else time.monotonic()+2
            finally:
                self.job=None;self.writing=False
        if self.job is not None:return self.state
        if self.pending is not None:
            fn,args=self.pending
            try:self.job=self.tasks.submit('playstyle-preferences-write',lambda cancel:None if cancel.is_set() else fn(*args),priority=12)
            except Exception:
                self.error='Preference save unavailable; please select again.';self.pending=None;self.next_read=0
            else:
                self.pending=None;self.writing=True;self.next_read=0
        elif time.monotonic()>=self.next_read:
            self.next_read=time.monotonic()+1.5
            try:self.job=self.tasks.submit('playstyle-preferences-read',lambda cancel:None if cancel.is_set() else self.service.snapshot(),priority=25)
            except Exception:pass
        return self.state
    def request(self,fn,*args):
        if self.busy:return
        self.error='';self.mirror_warning=False;self.pending=(fn,args);self.tick()
    def select(self,account):self.request(self.service.select_account,account)
    def save(self,account,primary,specialisation):self.request(self.service.set,account,primary,specialisation)


class Selector(QWidget):
    def __init__(self,definitions,controller):
        super().__init__();self.profiles=definitions['profiles'];self.controller=controller;self.state=None;self.display=None
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        row=QHBoxLayout();self.accounts=QComboBox();self.primary=QComboBox();self.special=QComboBox()
        for name,w in [('Account',self.accounts),('Primary playstyle',self.primary),('Specialisation',self.special)]:row.addWidget(label(name));row.addWidget(w,1)
        layout.addLayout(row);self.note=label();layout.addWidget(self.note)
        self.accounts.activated.connect(self.choose_account);self.primary.activated.connect(self.choose_primary);self.special.activated.connect(self.choose_special)
        self.refresh()
    def fill(self,w,rows,value):
        w.blockSignals(True)
        try:
            w.clear()
            for title,data in rows:w.addItem(title,data)
            w.setCurrentIndex(next((i for i in range(w.count()) if w.itemData(i)==value),0))
        finally:w.blockSignals(False)
    def refresh(self):
        s=self.controller.tick();busy=self.controller.busy
        display=(s,busy,self.controller.error,self.controller.mirror_warning)
        if display==self.display:return s
        self.display=display;self.state=s;a=s.get('account');c=s.get('choice') or {};p=c.get('primary');spec=c.get('specialisation')
        self.fill(self.accounts,[('Select account',None)]+[(x[0].upper()+' / '+x[1][:8],tuple(x)) for x in s.get('accounts',[])],tuple(a) if a else None)
        self.accounts.setEnabled(not busy and not s.get('live'));self.accounts.setVisible(len(s.get('accounts',[]))>1)
        self.fill(self.primary,[('Select playstyle',None)]+[(v['name'],k) for k,v in self.profiles.items()],p);self.primary.setEnabled(bool(a) and not busy)
        profile=self.profiles.get(p,{});options=profile.get('specialisations',{})
        self.fill(self.special,[('Select specialisation',None)]+[(v[0],k) for k,v in options.items()],spec);self.special.setEnabled(bool(a and p) and not busy)
        description=(profile.get('description','')+' '+options.get(spec,('',''))[1]).strip() if p else ('Choose a primary playstyle to enable suitability.' if a else 'Connect to World of Tanks or choose a saved account.')
        if busy:description='Saving playstyle preferences… wait for confirmation before starting a battle.'
        elif self.controller.error:description=self.controller.error
        elif self.controller.mirror_warning:description='Preference saved; battle-start capture unavailable.'
        self.note.setText(description)
        return s
    def choose_account(self,*_):
        a=self.accounts.currentData()
        if a:self.controller.select(a)
        self.display=None;self.refresh()
    def choose_primary(self,*_):
        p=self.primary.currentData()
        if p:self.commit(p,next(iter(self.profiles[p]['specialisations'])))
        else:self.display=None;self.refresh()
    def choose_special(self,*_):
        p,s=self.primary.currentData(),self.special.currentData()
        if p and s:self.commit(p,s)
        else:self.display=None;self.refresh()
    def commit(self,p,s):
        if self.state and self.state.get('account'):self.controller.save(self.state['account'],p,s)
        self.display=None;self.refresh()


class PlaystylesPage(QWidget):
    """One coalesced worker request; cheap probes, not periodic rankings.
    Reference/account keys are checked by the service; only the currently
    selected account/primary receives the completed result.
    """
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.job=None;self.kind=None;self.token=None;self.data={};self.requested=None;self.last_probe=None;self.refresh_requested=True;self.next_probe=0;self.calculate=False;self.status='';self.retry_key=None
        self.defs=ctx.service('core_data_playstyle_definitions');layout=QVBoxLayout(self)
        self.selector=Selector(self.defs,ctx.playstyle_controller());layout.addWidget(self.selector)
        self.weights=label();layout.addWidget(self.weights);self.destination=label('Choose a playstyle.');layout.addWidget(self.destination)
        row=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText('Filter vehicle names');row.addWidget(self.search);self.refresh_button=QPushButton('Refresh suitability');self.refresh_button.clicked.connect(self.invalidate);row.addWidget(self.refresh_button);layout.addLayout(row)
        self.table=table(['Vehicle','Tier','Stock suitability','Potential suitability','Coverage']);self.table.setColumnWidth(0,240);self.table.setColumnWidth(1,65);layout.addWidget(self.table,2)
        self.current=label();layout.addWidget(self.current);self.recent=label();layout.addWidget(self.recent);self.note=label();layout.addWidget(self.note)
        from .battle_performance import PerformanceSummary
        self.performance=PerformanceSummary(lambda **kw:ctx.data_task('style_performance','core_data_battle_performance',**kw))
        layout.addWidget(self.performance)
        self.search.textChanged.connect(self.render);self.timer=QTimer(self);self.timer.setInterval(250);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start();ctx.debug('PLAYSTYLES_PAGE_READY','Playstyles page ready')
    def invalidate(self,*_):
        # Refresh never queues another in-flight job. It asks for an input
        # comparison, and reuses the valid reference and account result.
        self.refresh_requested=True;self.retry_key=None;self.next_probe=0
        if self.job is None:self.tick()
    def set_status(self,text):
        if self.status!=text:self.status=text;self.note.setText(text)
    def start(self,kind,*args,**kw):
        try:self.job=self.ctx.data_task('suitability_'+kind,'core_data_suitability_'+kind,*args,**kw)
        except Exception:self.set_status('Suitability unavailable; refresh to retry.');self.next_probe=time.monotonic()+2;return False
        self.kind=kind;self.requested=self.token;return True
    @staticmethod
    def key(result):return result.get('reference'),result.get('account_key')
    def tick(self):
        s=self.selector.refresh() or {};c=s.get('choice') or {};primary=c.get('primary');account=s.get('account');p=self.defs['profiles'].get(primary,{})
        self.performance.select(account if primary else None,primary=primary)
        labels={'damage':'Damage','radio':'Spotting assist','track':'Tracking assist','life_fraction':'Survival time','spotted':'Enemies spotted','kills':'Kills','accuracy':'Accuracy','blocked':'Blocked damage','trade':'Damage exchange','stun':'Stun assist'}
        weights='Performance weights: '+', '.join(f'{labels.get(k,k)} {v}%' for k,v in p.get('performance',{}).items()) if p else ''
        recent='Recent battle intents: '+(' · '.join(self.defs['profiles'].get(r.get('primary'),{}).get('name','Unclassified') for r in s.get('recent',[])) or 'No recorded battles')
        if self.weights.text()!=weights:self.weights.setText(weights)
        if self.recent.text()!=recent:self.recent.setText(recent)
        token=(tuple(account) if account else None,primary)
        if token!=self.token:
            self.token=token;self.data={};self.last_probe=None;self.retry_key=None;self.calculate=False;self.refresh_requested=True;self.next_probe=0
            self.set_status('Checking suitability…' if primary else 'Choose a primary playstyle.');self.render()
        if self.job is not None and self.job.done():
            try:r=self.job.result()
            except Exception:r=None
            kind=self.kind;requested=self.requested;self.job=None;self.kind=None
            if requested==token:
                if not isinstance(r,dict) or r.get('error'):
                    if kind=='snapshot':self.retry_key=self.last_probe
                    self.set_status('Suitability unavailable or inputs changed; refresh to retry.');self.next_probe=time.monotonic()+2
                elif r.get('paused'):
                    if self.data:self.data=dict(self.data,current=None,account_key=None);self.render()
                    self.set_status('Suitability paused outside the garage; last calculated rankings only.');self.next_probe=time.monotonic()+2;self.retry_key=None;self.calculate=False
                elif kind=='probe':
                    if r.get('account') is not None and tuple(r['account'])!=token[0]:
                        self.next_probe=0;self.calculate=False
                    else:
                        key=self.key(r);previous=self.last_probe;self.last_probe=key
                        if r.get('reference') is None:
                            self.data={};self.render();self.calculate=False;self.set_status('Reference catalogue unavailable.');self.next_probe=time.monotonic()+2
                        elif (not self.data or key!=self.key(self.data)) and key!=self.retry_key:
                            if self.data and self.data.get('reference')!=key[0]:self.data={};self.render()
                            elif self.data and self.data.get('account_key')!=key[1]:self.data=dict(self.data,current=None);self.render()
                            self.calculate=True;self.set_status('Calculating suitability…' if not self.data else 'Updating current tank assessment…')
                        elif self.data and key==self.key(self.data):self.calculate=False;self.set_status(self.data.get('status',''))
                elif kind=='snapshot':
                    if r.get('account') is not None and tuple(r['account'])!=token[0]:
                        self.refresh_requested=True;self.next_probe=0
                    elif r.get('reference') is not None:
                        self.data=r;self.last_probe=self.key(r);self.retry_key=None;self.render();self.set_status(r.get('status',''));self.next_probe=0
                    else:
                        self.data={};self.render();self.set_status(r.get('status','Reference catalogue unavailable.'));self.next_probe=time.monotonic()+2
        # Hidden pages never build tables or start heavy work. The shared
        # preference controller still services both selectors and battle intent.
        if not self.isVisible():return
        self.render()
        if not primary or not account or self.selector.controller.busy or self.job is not None:return
        if self.calculate:
            self.calculate=False;self.start('snapshot',primary,account);return
        if self.refresh_requested or time.monotonic()>=self.next_probe:
            force=self.refresh_requested;self.refresh_requested=False;self.next_probe=time.monotonic()+2
            if not self.start('probe',account,force=force):self.refresh_requested=force
    def render(self,*_):
        if not self.isVisible():return
        d=self.data;dest=d.get('destination');destination='Provisional destination: '+dest['name']+' — '+f"{dest['potential']['score']:.1f}/100" if dest else 'Choose a playstyle / suitability not yet available.'
        if self.destination.text()!=destination:self.destination.setText(destination)
        cur=d.get('current');current='Current selected tank: '+f"{cur['score']:.1f}/100 · {cur['coverage']:.0f}% coverage · {cur.get('quality','provisional')}" if cur else 'Current tank suitability unavailable.'
        if self.current.text()!=current:self.current.setText(current)
        q=self.search.text().strip().casefold();render_key=(id(d.get('vehicles')),q)
        # Holding the rows reference prevents object ID reuse; unchanged timer
        # ticks do not iterate over or reconstruct the table's contents.
        if getattr(self,'_render_key',None)==render_key:return
        self._render_key=render_key;self._render_rows=d.get('vehicles')
        start=time.monotonic();rows=[r for r in d.get('vehicles',[]) if q in r['name'].casefold()]
        fill(self.table,[(r['name'],str(r['tier']),f"{r['natural']['score']:.1f}" if r.get('natural') else 'Unknown',f"{r['potential']['score']:.1f}",f"{r['potential']['coverage']:.0f}%") for r in rows])
        self.ctx.log('Debug','SUITABILITY_RENDER','Updated visible suitability table',duration_ms=round((time.monotonic()-start)*1000,2))
