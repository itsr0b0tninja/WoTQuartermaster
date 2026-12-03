"""Crew 0.1.0 — read-only roster, barracks, perk reference and optional Garage view."""
import html,re,time
from concurrent.futures import CancelledError
from queue import Full
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QPixmap,QPalette,QColor
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QComboBox,QListWidget,QListWidgetItem,QTableWidget,QTableWidgetItem,QAbstractItemView,QHeaderView,QTabWidget,QSplitter,QPushButton,QTextBrowser)

def text(v):
    if v is None:return 'Unknown'
    if type(v) is bool:return 'Yes' if v else 'No'
    if isinstance(v,dict):return '; '.join(str(k)+': '+text(x) for k,x in v.items()) or 'None reported'
    if isinstance(v,(list,tuple)):return ' / '.join(text(x) for x in v) or 'None reported'
    if isinstance(v,float):return f'{v:,.2f}'.rstrip('0').rstrip('.')
    if isinstance(v,int):return f'{v:,}'
    return str(v)
def pct(v):return text(v)+('%' if v is not None else '')
def label(t=''):
    w=QLabel(t);w.setWordWrap(True);w.setTextFormat(Qt.TextFormat.PlainText);return w
def combo(values):
    w=QComboBox();w.addItems(values);return w
def table(headers,widths):
    w=QTableWidget(0,len(headers));w.setHorizontalHeaderLabels(headers)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    p=w.palette()
    for r,c in ((QPalette.ColorRole.Base,'#202429'),(QPalette.ColorRole.AlternateBase,'#2b3036'),(QPalette.ColorRole.Text,'#e2e5e8'),(QPalette.ColorRole.WindowText,'#e2e5e8'),(QPalette.ColorRole.Button,'#373e46'),(QPalette.ColorRole.ButtonText,'#f0f2f4'),(QPalette.ColorRole.Highlight,'#455b72'),(QPalette.ColorRole.HighlightedText,'#ffffff')):p.setColor(r,QColor(c))
    w.setPalette(p);w.setStyleSheet('QTableWidget{background:#202429;alternate-background-color:#2b3036;color:#e2e5e8;gridline-color:#424951;selection-background-color:#455b72;selection-color:#fff} QHeaderView::section{background:#373e46;color:#f0f2f4;padding:5px;border:1px solid #505861} QTableWidget::item{padding:3px} QTableWidget::item:selected{background:#455b72;color:#fff}')
    w.verticalHeader().hide();w.setAlternatingRowColors(True);w.setWordWrap(True)
    h=w.horizontalHeader();h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive);h.setMinimumSectionSize(50);h.setStretchLastSection(True)
    for i,v in enumerate(widths):w.setColumnWidth(i,v)
    timer=QTimer(w);timer.setSingleShot(True);timer.setInterval(100);timer.timeout.connect(w.resizeRowsToContents);h.sectionResized.connect(lambda *_:timer.start())
    return w
def fill(w,rows):
    rows=tuple(tuple(text(x) for x in row) for row in rows)
    if getattr(w,'_rows',None)==rows:return
    w.setUpdatesEnabled(False)
    try:
        w.setRowCount(len(rows))
        for i,row in enumerate(rows):
            for j,v in enumerate(row):
                item=w.item(i,j)
                if item is None:item=QTableWidgetItem();w.setItem(i,j,item)
                if item.text()!=v:item.setText(v);item.setToolTip(v)
        w._rows=rows;w.resizeRowsToContents()
    finally:w.setUpdatesEnabled(True)
def quality(s):return ('Live' if s.get('live') else 'Saved / offline')+' · Roster: '+s.get('roster_quality','missing')+' · Assignments: '+s.get('configuration_quality','missing')
def observed_time(t):return time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(t)) if isinstance(t,(int,float)) else 'Unknown'
def job_result(f):
    try:return f.result()
    except (CancelledError,RuntimeError,ValueError,OSError):return None

class RosterPanel(QWidget):
    def __init__(self,owner,barracks=False):
        super().__init__();self.owner=owner;self.barracks=barracks;self.member=None;self.token=None;self.rows=[];self.list_token=None
        ctx=owner.ctx;outer=QVBoxLayout(self);controls=QHBoxLayout()
        self.search=QLineEdit();self.search.setPlaceholderText('Name, tank or specialisation');controls.addWidget(self.search,2)
        self.nation=combo(['All nations','USSR','Germany','USA','China','France','UK','Japan','Czechoslovakia','Sweden','Poland','Italy','Unknown']);controls.addWidget(self.nation)
        self.role=combo(['All primary roles','Commander','Gunner','Driver','Radio operator','Loader','Unknown']);controls.addWidget(self.role)
        self.secondary=combo(['All secondary roles','Commander','Gunner','Driver','Radio operator','Loader']);controls.addWidget(self.secondary);outer.addLayout(controls)
        options=QHBoxLayout()
        self.status=combo(['All assignments','Assigned','Barracks','Assignment unverified']);options.addWidget(self.status)
        self.training=combo(['All training states','Available to select','Training','Trained','Locked','Unknown']);options.addWidget(self.training)
        self.sort=combo(['Name','Nation','Primary role','Assigned vehicle','Trained perks','Crew XP','Efficiency']);options.addWidget(self.sort)
        self.direction=combo(['Ascending','Descending']);options.addWidget(self.direction);outer.addLayout(options)
        if barracks:self.status.setCurrentText('Barracks');self.status.setEnabled(False)
        split=QSplitter();self.list=QListWidget();self.list.setMinimumWidth(150);split.addWidget(self.list)
        detail=QWidget();d=QVBoxLayout(detail);self.title=label('Select a crew member');self.title.setStyleSheet('font-size:17px;font-weight:bold');d.addWidget(self.title)
        self.info=label();d.addWidget(self.info);self.xp=label();d.addWidget(self.xp)
        self.perks=table(['Role','Slot','Perk','Progress','Free','Status'],[115,78,175,80,65,135]);d.addWidget(self.perks,1)
        self.perk_button=QPushButton('View selected perk reference');self.perk_button.setEnabled(False);d.addWidget(self.perk_button)
        self.costs=QTextBrowser();self.costs.setOpenExternalLinks(False);self.costs.setMaximumHeight(110);d.addWidget(self.costs);split.addWidget(detail);split.setSizes([240,740]);split.setStretchFactor(1,1);outer.addWidget(split,1)
        self.list.currentItemChanged.connect(ctx.guard(self.pick));self.search.textChanged.connect(ctx.guard(self.render))
        for w in (self.nation,self.role,self.secondary,self.status,self.training,self.sort,self.direction):w.currentIndexChanged.connect(ctx.guard(self.render))
        self.perks.currentCellChanged.connect(ctx.guard(self.perk_selected));self.perk_button.clicked.connect(ctx.guard(self.open_perk))
    def clear(self):
        self.member=None;self.token=None;self.list_token=None;self.list.clear();self.rows=[];self.render_detail(None)
    def reset_filters(self):
        self.search.clear()
        for w in (self.nation,self.role,self.secondary,self.training):w.setCurrentIndex(0)
        self.status.setCurrentIndex(2 if self.barracks else 0)
    def pick(self,current,previous):
        if current is None:return
        self.member=current.data(Qt.ItemDataRole.UserRole);self.render_detail(next((m for m in self.rows if m['id']==self.member),None))
    def matches(self,m):
        if self.barracks and m['assignment']!='Barracks':return False
        if self.search.text().casefold() not in ' '.join(text(m[k]) for k in ('name','vehicle','specialisation','role')).casefold():return False
        for w,k in ((self.nation,'nation'),(self.role,'role'),(self.status,'assignment')):
            if w.currentIndex() and w.currentText()!=m.get(k):return False
        if self.secondary.currentIndex() and (self.secondary.currentText() not in m['roles'] or self.secondary.currentText()==m['role']):return False
        if self.training.currentIndex():
            target=self.training.currentText()
            if not any(p['status']==target or target=='Training' and 'training' in p['status'].lower() or target=='Unknown' and ('unknown' in p['status'].lower() or p['status']=='Unavailable') for p in m['perks']):return False
        return True
    def render(self,*_):
        s=self.owner.snapshot or {};self.rows=[m for m in s.get('members',[]) if self.matches(m)]
        self.rows.sort(key=lambda m:(str(m['name']).casefold(),m['id']))
        field=('name','nation','role','vehicle','trained','xp','efficiency')[self.sort.currentIndex()]
        def key(m):
            v=m.get(field)
            if field in ('trained','xp','efficiency'):return v if type(v) in (int,float) else None
            return v.casefold() if isinstance(v,str) and v!='Unknown' else None
        known=[m for m in self.rows if key(m) is not None];unknown=[m for m in self.rows if key(m) is None];known.sort(key=key,reverse=self.direction.currentIndex()==1);self.rows=known+unknown
        token=tuple((m['id'],m['name'],m['role'],m['vehicle'],m['assignment'],m['trained']) for m in self.rows)
        self.list.blockSignals(True)
        try:
            if self.list_token!=token:
                self.list_token=token;self.list.clear()
                for m in self.rows:
                    item=QListWidgetItem(f"{m['name']}\n{m['role']} · {m['vehicle'] or m['assignment']}\n{m['nation']} · {text(m['trained'])} trained perks")
                    item.setData(Qt.ItemDataRole.UserRole,m['id']);self.list.addItem(item)
            idx=next((i for i,m in enumerate(self.rows) if m['id']==self.member),None)
            if idx is None:self.list.setCurrentRow(-1)
            else:self.list.setCurrentRow(idx)
        finally:self.list.blockSignals(False)
        self.render_detail(next((m for m in self.rows if m['id']==self.member),None))
    def render_detail(self,m):
        s=self.owner.snapshot or {};costs=s.get('costs');names=self.owner.names
        token=repr((m,costs,s.get('cost_quality'),[(p['key'],names.get(p['key'])) for p in m['perks']] if m else []))
        if self.token==token:return
        self.token=token;self.current=m;self.perk_button.setEnabled(False)
        if m is None:
            self.title.setText('Select a crew member');self.info.clear();self.xp.clear();fill(self.perks,[])
        else:
            self.title.setText(str(m['name'])+' · '+m['role'])
            self.info.setText(f"{m['nation']} · {m['vehicle'] or m['assignment']}\nSpecialisation: {text(m['specialisation'])} · Roles: {text(m['roles'])}\nQualification: {pct(m['qualification'])} · Current skills efficiency: {pct(m['efficiency'])}"+(' (untrained)' if m['raw'].get('currentVehicleSkillsEfficiency')==-1 else ''))
            self.xp.setText(f"Unspent crew XP: {text(m['xp'])} · Next skill XP cost (reported): {text(m['next_xp'])}")
            fill(self.perks,[(p['role'],p['kind']+' '+str(p['slot']),names.get(p['key'],p['key']) if p['key'] else '—',pct(p['level']),text(p['free']),p['status']) for p in m['perks']])
            self.perk_selected()
        # Raw native quote fields stay clearly labelled; no invented target-specific quote.
        self.costs.setPlainText('Account training costs ('+s.get('cost_quality','missing')+'): '+text(costs))
    def perk_selected(self,*_):
        m=getattr(self,'current',None);r=self.perks.currentRow();self.perk_button.setEnabled(bool(m and 0<=r<len(m['perks']) and m['perks'][r]['key']))
    def open_perk(self,*_):
        m=getattr(self,'current',None);r=self.perks.currentRow()
        if m and 0<=r<len(m['perks']) and m['perks'][r]['key']:self.owner.open_perk(m['perks'][r]['key'])

class CrewPage(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.snapshot=None;self.account=None;self.offline=None;self.epoch=0;self.job=None;self.next_read=0;self.pending_profile=None
        self.names={};self.name_job=None;self.name_attempted=set();self.reference_token=None;self.ref_job=None;self.ref_keys=None;self.ref_key=None;self.ref_detail=None;self.ref_next=0
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0);self.note=label('Waiting for saved crew data…');outer.addWidget(self.note)
        self.accounts=QComboBox();self.accounts.hide();outer.addWidget(self.accounts);self.accounts.currentIndexChanged.connect(ctx.guard(self.choose_account))
        self.tabs=QTabWidget();self.roster=RosterPanel(self);self.barracks=RosterPanel(self,True);self.tabs.addTab(self.roster,'Roster');self.tabs.addTab(self.barracks,'Barracks')
        reference=QWidget();l=QVBoxLayout(reference);self.ref_note=label('Select a perk to inspect its reference definition.');l.addWidget(self.ref_note)
        self.ref_search=QLineEdit();self.ref_search.setPlaceholderText('Search perk identity');l.addWidget(self.ref_search)
        split=QSplitter();self.ref_list=QListWidget();split.addWidget(self.ref_list);right=QWidget();r=QVBoxLayout(right);self.ref_icon=label('Perk icon unavailable');self.ref_icon.setFixedSize(100,80);r.addWidget(self.ref_icon)
        self.ref_text=QTextBrowser();self.ref_text.setOpenExternalLinks(False);r.addWidget(self.ref_text,1);split.addWidget(right);split.setSizes([230,700]);split.setStretchFactor(1,1);l.addWidget(split,1)
        self.tabs.addTab(reference,'Perk Reference');outer.addWidget(self.tabs,1)
        self.ref_search.textChanged.connect(ctx.guard(self.render_reference_list));self.ref_list.currentItemChanged.connect(ctx.guard(self.choose_perk))
        self.timer=QTimer(self);self.timer.setInterval(100);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
    def invalidate(self,account=None):
        self.epoch+=1;self.next_read=0;self.snapshot=None
        if self.job:self.job[0].cancel()
        if account is not None and tuple(account)!=self.account:
            self.account=None;self.offline=None;self.pending_profile=None;self.roster.member=None;self.barracks.member=None
        self.roster.render();self.barracks.render();self.note.setText('Refreshing crew data…')
    def choose_account(self,*_):
        a=self.accounts.currentData();self.offline=tuple(a) if a else None
        self.invalidate();self.account=None;self.pending_profile=None;self.roster.member=None;self.barracks.member=None
    def open_profile(self,account,member):
        self.tabs.setCurrentIndex(0);self.roster.reset_filters();self.pending_profile=(tuple(account),member)
        if self.snapshot and self.account==tuple(account):
            self.roster.member=member;self.roster.render();self.pending_profile=None
        else:
            self.offline=tuple(account);self.invalidate()
    def accept(self,s):
        if not isinstance(s,dict) or s.get('error'):
            self.note.setText('Crew data unavailable; saved records retained.');return
        a=tuple(s['account']) if s.get('account') else None
        if a!=self.account:self.roster.member=None;self.barracks.member=None
        self.account=a;self.snapshot=s
        if s.get('reference_token')!=self.reference_token:
            self.reference_token=s.get('reference_token');self.names.clear();self.name_attempted.clear();self.ref_keys=None;self.ref_detail=None;self.ref_next=0
            self.ref_text.setPlainText('Select a perk to inspect its reference definition.');self.ref_icon.clear();self.ref_icon.setText('Perk icon unavailable')
            self.render_reference_list()
        choices=[tuple(x) for x in s.get('accounts',[])];token=(tuple(choices),a,s.get('live'))
        if getattr(self,'account_token',None)!=token:
            self.account_token=token;self.accounts.blockSignals(True)
            try:
                self.accounts.clear();self.accounts.addItem('Choose saved account',None)
                for entry in choices:self.accounts.addItem(entry[0].upper()+' · '+entry[1][-8:],entry)
                self.accounts.setCurrentIndex(choices.index(a)+1 if a in choices else 0);self.accounts.setVisible(not s.get('live') and len(choices)>1)
            finally:self.accounts.blockSignals(False)
        if s.get('live'):self.offline=None
        if a is None:self.note.setText('Choose a saved account.' if choices else 'Connect World of Tanks to collect crew.')
        else:self.note.setText(f"{len(s['members'])} reported crew · "+quality(s)+' · Last saved: '+observed_time(s.get('roster_observed')))
        if self.pending_profile:
            wanted,mid=self.pending_profile;self.pending_profile=None
            if wanted==a and any(m['id']==mid for m in s['members']):self.roster.member=mid
        self.roster.render();self.barracks.render()
    def open_perk(self,key):
        self.ref_key=key;self.ref_detail=None;self.ref_next=0;self.tabs.setCurrentIndex(2);self.ref_search.clear();self.render_reference_list()
    def choose_perk(self,current,previous):
        if current is not None:
            self.ref_key=current.data(Qt.ItemDataRole.UserRole);self.ref_detail=None;self.ref_next=0;self.ref_text.setPlainText('Loading perk reference…');self.ref_icon.clear();self.ref_icon.setText('Perk icon unavailable')
    def render_reference_list(self,*_):
        keys=self.ref_keys or [];q=self.ref_search.text().casefold()
        rows=[k for k in keys if q in (k+' '+self.names.get(k,'')).casefold()]
        token=tuple((k,self.names.get(k)) for k in rows)
        self.ref_list.blockSignals(True)
        try:
            if getattr(self,'ref_token',None)!=token:
                self.ref_token=token;self.ref_list.clear()
                for k in rows:
                    item=QListWidgetItem(self.names.get(k,k));item.setData(Qt.ItemDataRole.UserRole,k);self.ref_list.addItem(item)
            self.ref_list.setCurrentRow(next((i for i,k in enumerate(rows) if k==self.ref_key),-1))
        finally:self.ref_list.blockSignals(False)
    def show_reference(self,d):
        self.ref_detail=d;key=d['key'];self.names[key]=d['name'];self.render_reference_list()
        desc=html.unescape(re.sub(r'\{[A-Za-z0-9_]+\}','',str(d.get('description') or 'Description unavailable')))
        details=[d['name'],'Internal ID: '+key,'Source quality: '+d['quality'],'Roles: '+text(d.get('roles')),'',desc]
        if d.get('description_arguments'):details+=['','Native effect arguments (not estimated):',text(d['description_arguments'])]
        for k in ('params','kpi','definition'):
            if d.get(k):details+=['',k.title()+':',text(d[k])]
        self.ref_text.setPlainText('\n'.join(details));pm=QPixmap(d['image']) if d.get('image') else QPixmap();self.ref_icon.clear()
        if pm.isNull():self.ref_icon.setText('Perk icon unavailable')
        else:self.ref_icon.setPixmap(pm.scaled(self.ref_icon.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
    def tick(self):
        if not self.isVisible():return
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,epoch=self.job;self.job=None
            if epoch==self.epoch:self.accept(job_result(f))
            self.next_read=now+2
        if self.job is None and now>=self.next_read:
            try:self.job=(self.ctx.data_task('crew_roster','core_data_crew_snapshot',self.offline),self.epoch)
            except (RuntimeError,Full):self.next_read=now+2
        if self.name_job and self.name_job[0].done():
            f,token=self.name_job;self.name_job=None;data=job_result(f)
            if token==self.reference_token and isinstance(data,dict) and isinstance(data.get('names'),dict):
                self.names.update(data['names']);self.roster.render();self.barracks.render();self.render_reference_list()
        if self.tabs.currentIndex()!=2:
            panel=self.roster if self.tabs.currentIndex()==0 else self.barracks;m=getattr(panel,'current',None)
            if self.name_job is None and m:
                keys=list(dict.fromkeys(p['key'] for p in m['perks'] if p['key'] and p['key'] not in self.names and p['key'] not in self.name_attempted))[:30]
                if keys:
                    try:self.name_job=(self.ctx.data_task('crew_names','core_data_crew_reference',keys),self.reference_token);self.name_attempted.update(keys)
                    except (RuntimeError,Full):pass
        if self.ref_job and self.ref_job[0].done():
            f,key,token=self.ref_job;self.ref_job=None;d=job_result(f)
            if token!=self.reference_token:d=None
            if isinstance(d,dict) and key is None:
                self.ref_keys=d.get('keys',[]);self.render_reference_list()
                if not self.ref_keys:self.ref_note.setText('No perk reference records available.')
            elif isinstance(d,dict) and key==self.ref_key and d.get('key')==key:self.show_reference(d)
            self.ref_next=now+2
        if self.tabs.currentIndex()==2 and self.ref_job is None and now>=self.ref_next:
            if self.ref_keys is None or self.ref_key and not self.ref_detail:
                key=None if self.ref_keys is None else self.ref_key
                try:self.ref_job=(self.ctx.data_task('crew_reference','core_data_crew_reference',key),key,self.reference_token)
                except (RuntimeError,Full):self.ref_next=now+2
    def stop(self):
        self.timer.stop()
        for f in (self.job[0] if self.job else None,self.name_job[0] if self.name_job else None,self.ref_job[0] if self.ref_job else None):
            if f:f.cancel()

class VehicleCrewView(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.account=None;self.vehicle=None;self.epoch=0;self.job=None;self.next_read=0;self.rows=[];self.snapshot=None
        l=QVBoxLayout(self);self.note=label('Select an owned vehicle');l.addWidget(self.note)
        self.grid=table(['Slot','Crew member','Roles','Efficiency','Perk summary','Status'],[65,155,145,88,180,130]);l.addWidget(self.grid,1)
        self.open=QPushButton('Open selected crew profile');self.open.setEnabled(False);l.addWidget(self.open)
        self.grid.currentCellChanged.connect(ctx.guard(self.changed));self.grid.cellDoubleClicked.connect(ctx.guard(self.open_selected));self.open.clicked.connect(ctx.guard(self.open_selected))
        self.timer=QTimer(self);self.timer.setInterval(100);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
        self.set_vehicle=ctx.guard(self.set_vehicle)
    def set_vehicle(self,account,vehicle):
        account=tuple(account) if account else None
        if (account,vehicle)==(self.account,self.vehicle):return
        self.account,self.vehicle=account,vehicle;self.invalidate()
    def invalidate(self,*_):
        self.epoch+=1;self.next_read=0;self.snapshot=None;self.rows=[];fill(self.grid,[]);self.open.setEnabled(False)
        self.note.setText('Loading assigned crew…' if self.vehicle is not None else 'Select an owned vehicle')
        if self.job:self.job[0].cancel()
    def changed(self,*_):
        r=self.grid.currentRow();self.open.setEnabled(0<=r<len(self.rows) and self.rows[r] is not None)
    def open_selected(self,*_):
        r=self.grid.currentRow()
        if self.account and 0<=r<len(self.rows) and self.rows[r] is not None:self.ctx.emit('open_profile',(self.account,self.rows[r]))
    def tick(self):
        if not self.isVisible() or self.vehicle is None or self.account is None:return
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,epoch=self.job;self.job=None;d=job_result(f)
            if epoch==self.epoch and isinstance(d,dict) and tuple(d.get('account') or ())==self.account:
                self.snapshot=d;members={m['id']:m for m in d['members']};rows=[];self.rows=[]
                for slot in d['slots'].get(self.vehicle,[]):
                    m=members.get(slot['crew_id']);self.rows.append(m['id'] if m else None)
                    if m:
                        trained=m['trained'];available=sum(p['status']=='Available to select' for p in m['perks'])
                        summary=f"{text(trained)} trained · {available} selectable"
                        rows.append((slot['slot'],m['name'],text(m['roles']) if m['roles'] else m['role'],pct(m['efficiency']),summary,slot['status']))
                    else:rows.append((slot['slot'],'—','—','—','—',slot['status']))
                fill(self.grid,rows);self.note.setText(quality(d)+((' · No slot observations available') if not rows else ''));self.changed()
            elif epoch==self.epoch:
                self.snapshot=None;self.rows=[];fill(self.grid,[]);self.note.setText('Crew information unavailable or account changed');self.changed()
            self.next_read=now+2
        if self.job is None and now>=self.next_read:
            try:self.job=(self.ctx.data_task('vehicle_crew','core_data_crew_snapshot',self.account,self.vehicle),self.epoch)
            except (RuntimeError,Full):self.next_read=now+2
    def stop(self):
        self.timer.stop()
        if self.job:self.job[0].cancel()

def register(ctx):
    page=None;view=None
    def create():
        nonlocal page
        page=CrewPage(ctx);return page
    def garage_view():
        nonlocal view
        view=VehicleCrewView(ctx);return view
    def changed(account):
        if page is not None:page.invalidate(account)
        if view is not None:view.invalidate()
    def stop():
        if page is not None:page.stop()
        if view is not None:view.stop()
    return dict(pages={'Crew':create},services={'crew_vehicle_view':garage_view},events={'core_account_changed':changed},stop=stop)
