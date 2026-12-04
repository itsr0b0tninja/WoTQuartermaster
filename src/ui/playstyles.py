"""Shared account-scoped playstyle selector and read-only suitability page."""
import time
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QComboBox,QLabel,QPushButton,QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView,QLineEdit)


def label(text=''):
    w=QLabel(text);w.setTextFormat(Qt.TextFormat.PlainText);w.setWordWrap(True);return w

class Selector(QWidget):
    def __init__(self,definitions,snapshot,save,select,changed=None):
        super().__init__();self.profiles=definitions['profiles'];self.snapshot=snapshot;self.save=save;self.select=select;self.changed=changed;self.state=None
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
        try:s=self.snapshot()
        except Exception:self.note.setText('Saved preferences unavailable.');return None
        if not isinstance(s,dict):return None
        if s==self.state:return s
        self.state=s;a=s.get('account');c=s.get('choice') or {};p=c.get('primary');spec=c.get('specialisation')
        self.fill(self.accounts,[('Select account',None)]+[(x[0].upper()+' / '+x[1][:8],tuple(x)) for x in s.get('accounts',[])],tuple(a) if a else None)
        self.accounts.setEnabled(not s.get('live'));self.accounts.setVisible(len(s.get('accounts',[]))>1)
        self.fill(self.primary,[('Select playstyle',None)]+[(v['name'],k) for k,v in self.profiles.items()],p);self.primary.setEnabled(bool(a))
        profile=self.profiles.get(p,{});options=profile.get('specialisations',{})
        self.fill(self.special,[('Select specialisation',None)]+[(v[0],k) for k,v in options.items()],spec);self.special.setEnabled(bool(a and p))
        self.note.setText((profile.get('description','')+' '+options.get(spec,('',''))[1]).strip() if p else ('Choose a primary playstyle to enable suitability.' if a else 'Connect to World of Tanks or choose a saved account.'))
        return s
    def choose_account(self,*_):
        a=self.accounts.currentData()
        if a:
            try:self.select(a);self.state=None;self.refresh();self.notify()
            except Exception:self.note.setText('Account changed; please select again.')
    def choose_primary(self,*_):
        p=self.primary.currentData()
        if p:self.commit(p,next(iter(self.profiles[p]['specialisations'])))
        else:self.state=None;self.refresh()
    def choose_special(self,*_):
        p,s=self.primary.currentData(),self.special.currentData()
        if p and s:self.commit(p,s)
        else:self.state=None;self.refresh()
    def commit(self,p,s):
        try:
            r=self.save(self.state['account'],p,s);self.state=None;self.refresh();self.notify()
            if not r.get('battle_capture_ready',True):self.note.setText('Preference saved; battle-start capture unavailable.')
        except Exception:self.state=None;self.refresh();self.note.setText('Selection not saved; account or database unavailable.')
    def notify(self):
        if self.changed:self.changed()

class PlaystylesPage(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.job=None;self.token=None;self.data={};self.requested=None;self.force=True;self.next_refresh=0
        self.defs=ctx.service('core_data_playstyle_definitions');layout=QVBoxLayout(self)
        self.selector=Selector(self.defs,lambda:ctx.service('core_data_playstyle_snapshot'),ctx.set_playstyle,ctx.select_playstyle_account,self.invalidate);layout.addWidget(self.selector)
        self.weights=label();layout.addWidget(self.weights);self.destination=label('Choose a playstyle.');layout.addWidget(self.destination)
        row=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText('Filter vehicle names');row.addWidget(self.search);b=QPushButton('Refresh suitability');b.clicked.connect(self.invalidate);row.addWidget(b);layout.addLayout(row)
        self.table=QTableWidget(0,5);self.table.setHorizontalHeaderLabels(['Vehicle','Tier','Stock suitability','Potential suitability','Coverage']);self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents);self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table,2)
        self.current=label();layout.addWidget(self.current);self.recent=label();layout.addWidget(self.recent);self.note=label();layout.addWidget(self.note)
        self.search.textChanged.connect(self.render);self.timer=QTimer(self);self.timer.setInterval(750);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start();ctx.debug('PLAYSTYLES_PAGE_READY','Playstyles page ready')
    def invalidate(self,*_):self.force=True
    def tick(self):
        s=self.selector.refresh() or {};c=s.get('choice') or {};primary=c.get('primary');account=s.get('account');p=self.defs['profiles'].get(primary,{})
        labels={'damage':'Damage','radio':'Spotting assist','track':'Tracking assist','life_fraction':'Survival time','spotted':'Enemies spotted','kills':'Kills','accuracy':'Accuracy','blocked':'Blocked damage','trade':'Damage exchange','stun':'Stun assist'}
        self.weights.setText('Performance weights: '+', '.join(f'{labels.get(k,k)} {v}%' for k,v in p.get('performance',{}).items()) if p else '')
        self.recent.setText('Recent battle intents: '+(' · '.join(self.defs['profiles'].get(r.get('primary'),{}).get('name','Unclassified') for r in s.get('recent',[])) or 'No recorded battles'))
        token=(tuple(account) if account else None,primary)
        if token!=self.token:self.token=token;self.force=True;self.data={};self.render()
        if self.job and self.job.done():
            try:r=self.job.result()
            except Exception:r=None
            self.job=None
            if self.requested==token and isinstance(r,dict):self.data=r;self.render()
        if primary and (self.force or time.monotonic()>=self.next_refresh) and self.job is None and self.isVisible():
            self.force=False;self.next_refresh=time.monotonic()+20;self.requested=token;self.note.setText('Calculating suitability…')
            try:self.job=self.ctx.data_task('suitability','core_data_suitability_snapshot',primary,account)
            except Exception:self.note.setText('Suitability unavailable; refresh to retry.')
    def render(self,*_):
        d=self.data;dest=d.get('destination');self.destination.setText('Provisional destination: '+dest['name']+' — '+f"{dest['potential']['score']:.1f}/100" if dest else 'Choose a playstyle / suitability not yet available.')
        self.note.setText(d.get('status',''));cur=d.get('current');self.current.setText('Current selected tank: '+f"{cur['score']:.1f}/100 · {cur['coverage']:.0f}% coverage · {cur.get('quality','provisional')}" if cur else 'Current tank suitability unavailable.')
        q=self.search.text().strip().casefold();rows=[r for r in d.get('vehicles',[]) if q in r['name'].casefold()];self.table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            vals=[r['name'],str(r['tier']),f"{r['natural']['score']:.1f}" if r.get('natural') else 'Unknown',f"{r['potential']['score']:.1f}",f"{r['potential']['coverage']:.0f}%"]
            for j,v in enumerate(vals):self.table.setItem(i,j,QTableWidgetItem(v))
