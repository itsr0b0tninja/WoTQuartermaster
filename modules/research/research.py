"""Research 0.1.0. Read-only views over shared core research services."""
from concurrent.futures import CancelledError
from queue import Full
import time
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QLineEdit,QTabWidget,QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView,QSplitter,QPushButton)

def label(v=''):
    w=QLabel(v);w.setTextFormat(Qt.TextFormat.PlainText);w.setWordWrap(True);return w
def fmt(v):
    if v is None:return 'Unknown'
    if type(v) is bool:return 'Yes' if v else 'No'
    if isinstance(v,(int,float)):return f'{v:,}'
    if isinstance(v,dict):return ' · '.join(f'{k}: {fmt(x)}' for k,x in v.items()) or 'Unknown'
    return str(v)
def table(headers):
    t=QTableWidget(0,len(headers));t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);t.setAlternatingRowColors(True);t.verticalHeader().hide()
    t.setStyleSheet('QTableWidget {background:#202429;alternate-background-color:#2b3036;color:#e2e5e8;gridline-color:#424951;selection-background-color:#455b72;selection-color:white;} QHeaderView::section {background:#373e46;color:#f0f2f4;padding:5px;border:1px solid #505861;}')
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive);t.horizontalHeader().setStretchLastSection(True)
    return t
def populate(t,rows):
    rows=tuple((i,tuple(fmt(v) for v in r)) for i,r in rows)
    if getattr(t,'_rows',None)==rows:return
    old=selected(t);t.blockSignals(True);t.setUpdatesEnabled(False)
    try:
        t.setRowCount(len(rows))
        for n,(i,values) in enumerate(rows):
            for c,v in enumerate(values):
                x=t.item(n,c)
                if x is None:x=QTableWidgetItem();t.setItem(n,c,x)
                x.setText(v);x.setToolTip(v)
                if c==0:x.setData(Qt.ItemDataRole.UserRole,i)
            if i==old:t.selectRow(n)
        t._rows=rows
    finally:t.blockSignals(False);t.setUpdatesEnabled(True)
def selected(t):
    i=t.item(t.currentRow(),0)
    return i.data(Qt.ItemDataRole.UserRole) if i is not None else None
def result(f):
    try:return f.result()
    except (CancelledError,RuntimeError,ValueError):return None
def names(s,ids):
    return ', '.join(s.get('items',{}).get(i,{}).get('name','ID '+str(i)) for i in ids) or 'None'
def edge_rows(s,edges):
    rows=[]
    for n,e in enumerate(edges):
        a,b=e['source'],e['target'];items=s.get('items',{})
        status=items.get(b,{}).get('status','Unknown')
        if b not in s.get('unlocked',[]) and s.get('known'):status='Available' if e['available'] else 'Locked prerequisites'
        rows.append((n,(names(s,[a]),names(s,[b]),status,e['xp'],e['adjusted_xp'],e['combat_xp'],e['outstanding_xp'],e['purchase_price'],names(s,e['requires']),e['quality'])))
    return rows
EDGE_HEADERS=['From vehicle','Target','Status','Base XP','Blueprint XP','Combat XP','Remaining XP*','Purchase price','Prerequisites','Source']
def info(s):
    account=s.get('account');return ('Live' if s.get('live') else 'Saved / offline')+' · '+(' / '.join(account) if account else 'Select saved account')+' · Unlock data: '+s.get('quality','missing')+' · Free XP: '+fmt(s.get('free_xp'))+(' (included)' if s.get('include_free') else ' (excluded)')+'. Historical / undiscounted figures are scenarios, not exact live quotes.'

class ResearchPage(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.epoch=0;self.account=None;self.offline=None;self.s=None;self.job=None;self.pathjob=None;self.imagejob=None;self.target=None;self.image_token=None;self.path_result=None;self.next_read=0
        outer=QVBoxLayout(self);self.note=label('Loading saved research data…');outer.addWidget(self.note)
        self.accounts=QComboBox();self.accounts.hide();outer.addWidget(self.accounts)
        self.tabs=QTabWidget();outer.addWidget(self.tabs,1)
        vehicle=QWidget();v=QVBoxLayout(vehicle);self.tabs.addTab(vehicle,'Vehicles')
        r=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText('Search vehicle name');r.addWidget(self.search,2)
        self.nation=QComboBox();self.nation.addItems(['All nations','USSR','Germany','USA','China','France','UK','Japan','Czechoslovakia','Sweden','Poland','Italy','Unknown']);r.addWidget(self.nation)
        self.tier=QComboBox();self.tier.addItems(['All tiers']+[str(n) for n in range(1,12)]+['Unknown']);r.addWidget(self.tier)
        self.kind=QComboBox();self.kind.addItems(['All classes','Light tank','Medium tank','Heavy tank','Tank destroyer','SPG','Unknown']);r.addWidget(self.kind)
        self.status=QComboBox();self.status.addItems(['All statuses','Owned','Researched','Available','Locked prerequisites','No recorded research route','Unknown']);r.addWidget(self.status);v.addLayout(r)
        self.vehicles=table(['Vehicle','Nation','Tier','Class','Status','Premium','Collector','Reward','Price','Definition source']);v.addWidget(self.vehicles,2)
        row=QHBoxLayout();self.image=label('Vehicle image unavailable');self.image.setFixedSize(160,90);self.image.setAlignment(Qt.AlignmentFlag.AlignCenter);row.addWidget(self.image)
        self.selected_note=label('Select a vehicle to see direct research edges.');row.addWidget(self.selected_note,1)
        button=QPushButton('Inspect research paths');button.clicked.connect(ctx.guard(self.open_path));row.addWidget(button);v.addLayout(row)
        self.direct=table(EDGE_HEADERS);v.addWidget(self.direct,1)
        module=QWidget();m=QVBoxLayout(module);self.tabs.addTab(module,'Modules')
        mr=QHBoxLayout();self.module_search=QLineEdit();self.module_search.setPlaceholderText('Search module name');mr.addWidget(self.module_search)
        self.module_kind=QComboBox();self.module_kind.addItems(['All types','chassis','turrets','guns','engines','radios','fuelTanks','fuel_tanks','unknown']);mr.addWidget(self.module_kind);m.addLayout(mr)
        self.modules=table(['Module','Type','Research status','Depot','Mounted','Price','Definition source']);m.addWidget(self.modules,2)
        self.module_edges=table(EDGE_HEADERS);m.addWidget(self.module_edges,1)
        path=QWidget();p=QVBoxLayout(path);self.tabs.addTab(path,'Research paths')
        pr=QHBoxLayout();self.target_box=QComboBox();self.target_box.setEditable(True);self.target_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert);pr.addWidget(self.target_box,2)
        self.calculate=QPushButton('Calculate paths');pr.addWidget(self.calculate);p.addLayout(pr)
        self.path_note=label('Choose a destination. Routes use recorded prerequisites; unavailable data stays unknown.');p.addWidget(self.path_note)
        self.routes=table(['Alternative','Base XP','Scenario XP','XP remaining*','Free XP used','XP outstanding*','Vehicle purchases','Purchase price subtotal']);p.addWidget(self.routes,1)
        self.steps=table(['From vehicle','Research target','Base XP','Blueprint XP','Prerequisites','Quote source']);p.addWidget(self.steps,2)
        self.route_note=label();p.addWidget(self.route_note)
        self.accounts.currentIndexChanged.connect(ctx.guard(self.choose_account))
        for w in (self.nation,self.tier,self.kind,self.status,self.module_kind):w.currentIndexChanged.connect(ctx.guard(self.render))
        for w in (self.search,self.module_search):w.textChanged.connect(ctx.guard(self.render))
        self.vehicles.currentCellChanged.connect(ctx.guard(self.pick_vehicle));self.modules.currentCellChanged.connect(ctx.guard(self.pick_module))
        self.calculate.clicked.connect(ctx.guard(self.request_path));self.routes.currentCellChanged.connect(ctx.guard(self.pick_route))
        self.target_box.currentIndexChanged.connect(ctx.guard(self.clear_path))
        self.timer=QTimer(self);self.timer.setInterval(150);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
    def invalidate(self,account=None):
        self.epoch+=1;self.s=None;self.next_read=0
        if account is not None:self.offline=None
        for j in (self.job,self.pathjob,self.imagejob):
            if j:j[0].cancel()
        for t in (self.vehicles,self.modules,self.direct,self.module_edges):populate(t,[])
        self.image_token=None;self.image.clear();self.image.setText('Vehicle image unavailable');self.note.setText('Refreshing research data…')
        self.clear_path()
    def choose_account(self,*_):
        if self.accounts.currentData() is not None:self.offline=tuple(self.accounts.currentData());self.invalidate()
    def accept(self,s):
        a=tuple(s.get('account') or ()) or None
        if self.account!=a:self.epoch+=1;self.clear_path();self.image_token=None
        if self.s and self.s.get('input_token')!=s.get('input_token'):self.clear_path()
        self.account=a;self.s=s;self.note.setText(info(s))
        if not s.get('live') and len(s.get('accounts',[]))>1:
            self.accounts.blockSignals(True);self.accounts.clear();self.accounts.addItem('Choose saved account',None)
            for x in s['accounts']:self.accounts.addItem(' / '.join(x),tuple(x))
            self.accounts.setCurrentIndex(next((i for i in range(self.accounts.count()) if self.accounts.itemData(i)==a),0));self.accounts.blockSignals(False);self.accounts.show()
        else:self.accounts.hide()
        vehicles=[(i,r) for i,r in s.get('items',{}).items() if r.get('category')=='vehicles']
        counts={}
        for _,r in vehicles:counts[r['name']]=counts.get(r['name'],0)+1
        options=sorted((r['name'] if counts[r['name']]==1 else r['name']+' · '+str(r.get('nation','Unknown'))+' / tier '+fmt(r.get('tier'))+' · ID '+str(i),i) for i,r in vehicles)
        token=tuple(options)
        if getattr(self,'target_token',None)!=token:
            old=self.target_box.currentData();self.target_box.blockSignals(True);self.target_box.clear()
            for n,i in options:self.target_box.addItem(n,i)
            self.target_box.setCurrentIndex(next((j for j in range(self.target_box.count()) if self.target_box.itemData(j)==old),-1));self.target_box.blockSignals(False);self.target_token=token
        self.render()
    def render(self,*_):
        if not self.s:return
        s=self.s;items=s.get('items',{});rows=[]
        for i,r in sorted(items.items(),key=lambda x:(str(x[1].get('name','')).casefold(),x[0])):
            if r.get('category')!='vehicles':continue
            if self.search.text().casefold() not in r['name'].casefold():continue
            if self.nation.currentIndex() and r.get('nation','Unknown')!=self.nation.currentText():continue
            if self.tier.currentIndex() and fmt(r.get('tier'))!=self.tier.currentText():continue
            if self.kind.currentIndex() and r.get('vehicle_class','Unknown')!=self.kind.currentText():continue
            if self.status.currentIndex() and r.get('status')!=self.status.currentText():continue
            rows.append((i,(r['name'],r.get('nation'),r.get('tier'),r.get('vehicle_class'),r.get('status'),r.get('premium'),r.get('collectible'),r.get('reward'),r.get('price'),r.get('price_quality',r.get('quality')))))
        populate(self.vehicles,rows)
        rows=[]
        for i,r in sorted(items.items(),key=lambda x:(str(x[1].get('name','')).casefold(),x[0])):
            if r.get('category')=='vehicles':continue
            if self.module_search.text().casefold() not in r['name'].casefold() or (self.module_kind.currentIndex() and r.get('category')!=self.module_kind.currentText()):continue
            rows.append((i,(r['name'],r.get('category'),r.get('status'),r.get('depot'),r.get('mounted'),r.get('price'),r.get('price_quality',r.get('quality')))))
        populate(self.modules,rows);self.pick_vehicle();self.pick_module()
    def pick_vehicle(self,*_):
        s=self.s or {};i=selected(self.vehicles);r=s.get('items',{}).get(i)
        populate(self.direct,edge_rows(s,[e for e in s.get('edges',[]) if i in (e['source'],e['target'])]))
        self.selected_note.setText((r['name']+' · '+r.get('status','Unknown')+' · Combat XP '+fmt(r.get('combat_xp'))) if r else 'Select a vehicle')
        token=(self.epoch,i,s.get('catalogue'))
        if token!=self.image_token:
            self.image_token=token;self.image.clear();self.image.setText('Vehicle image unavailable')
            if self.imagejob:self.imagejob[0].cancel()
            self.image_requested=False
    def pick_module(self,*_):
        s=self.s or {};i=selected(self.modules);populate(self.module_edges,edge_rows(s,[e for e in s.get('edges',[]) if e['target']==i]))
    def clear_path(self,*_):
        self.path_result=None;self.target=None;populate(self.routes,[]);populate(self.steps,[]);self.route_note.clear();self.path_note.setText('Choose a destination and calculate recorded routes.')
        if self.pathjob:self.pathjob[0].cancel()
    def open_path(self,*_):
        i=selected(self.vehicles)
        if i is None:return
        ix=self.target_box.findData(i)
        if ix>=0:self.target_box.setCurrentIndex(ix);self.tabs.setCurrentIndex(2);self.request_path()
    def request_path(self,*_):
        if not self.s or self.account is None or self.pathjob is not None:return
        idx=self.target_box.currentIndex()
        if idx<0 or self.target_box.itemText(idx)!=self.target_box.currentText():
            idx=self.target_box.findText(self.target_box.currentText(),Qt.MatchFlag.MatchExactly)
        if idx<0:self.path_note.setText('Select an exact vehicle from the list.');return
        i=self.target_box.itemData(idx);self.target=i
        self.path_note.setText('Calculating recorded prerequisites…')
        try:self.pathjob=(self.ctx.data_task('research_path','core_data_research_path',self.account,i),self.epoch,i)
        except (RuntimeError,Full):self.path_note.setText('Research service busy; retry.')
    def accept_path(self,p):
        self.path_result=p;routes=p.get('routes',[])
        self.path_note.setText(p.get('reason') or (f'{len(routes)} recorded alternative(s)'+(' · bounded search; more may exist' if p.get('limited') else '')))
        populate(self.routes,[(n,(n+1,r['raw_xp'],r['scenario_xp'],r['remaining_xp'],r['free_xp_used'],r['outstanding_xp'],names(p,r['purchases']),r['purchase_prices'])) for n,r in enumerate(routes)])
        if routes:self.routes.selectRow(0);self.pick_route()
        else:populate(self.steps,[]);self.route_note.clear()
    def pick_route(self,*_):
        p=self.path_result or {};i=selected(self.routes);routes=p.get('routes',[])
        if type(i) is not int or not 0<=i<len(routes):return
        r=routes[i];populate(self.steps,[(n,(names(p,[e['source']]),names(p,[e['target']]),e['xp'],e['adjusted_xp'],names(p,e['requires']),e['quality'])) for n,e in enumerate(r['steps'])])
        self.route_note.setText('Scenario only; no purchases/spending performed. '+str(r['unknown_discount_count'])+' vehicle blueprint quotes unavailable. Missing XP balances: '+names(p,r['missing_xp_sources'])+'. Missing purchase prices: '+names(p,r['missing_prices'])+'. '+r['quality'])
    def tick(self):
        if not self.isVisible():return
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,e=self.job;self.job=None;s=result(f)
            if e==self.epoch and isinstance(s,dict) and 'items' in s:self.accept(s)
            elif e==self.epoch:self.note.setText('Research data unavailable; retained database unchanged.')
            self.next_read=now+5
        if self.job is None and now>=self.next_read:
            try:self.job=(self.ctx.data_task('research_page','core_data_research_snapshot',self.offline),self.epoch)
            except (RuntimeError,Full):self.next_read=now+2
        if self.pathjob and self.pathjob[0].done():
            f,e,i=self.pathjob;self.pathjob=None;p=result(f)
            if e==self.epoch and i==self.target and isinstance(p,dict) and tuple(p.get('account') or ())==self.account and self.s and p.get('input_token')==self.s.get('input_token'):self.accept_path(p)
            elif e==self.epoch and i==self.target:self.path_note.setText('Research route unavailable.')
        if self.imagejob and self.imagejob[0].done():
            f,k=self.imagejob;self.imagejob=None;p=result(f)
            if k==self.image_token and isinstance(p,str):
                pix=QPixmap(p)
                if not pix.isNull():self.image.setPixmap(pix.scaled(self.image.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
        if self.imagejob is None and self.image_token and self.image_token[1] is not None and not getattr(self,'image_requested',False):
            try:self.imagejob=(self.ctx.data_task('research_image','core_data_research_image',self.image_token[1]),self.image_token);self.image_requested=True
            except (RuntimeError,Full):pass
    def stop(self):
        self.timer.stop()
        for j in (self.job,self.pathjob,self.imagejob):
            if j:j[0].cancel()

class VehicleResearch(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.account=None;self.vehicle=None;self.epoch=0;self.job=None;self.next_read=0
        l=QVBoxLayout(self);self.note=label('Select an owned vehicle');l.addWidget(self.note)
        self.rows=table(EDGE_HEADERS);l.addWidget(self.rows,2)
        self.compat=table(['Compatible module','Research status','Depot','Mounted on selected vehicle','Price']);l.addWidget(self.compat,1)
        self.timer=QTimer(self);self.timer.setInterval(150);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
        self.set_vehicle=ctx.guard(self.set_vehicle)
    def set_vehicle(self,account,vehicle):
        a=tuple(account) if account else None
        if (a,vehicle)==(self.account,self.vehicle):return
        self.account=a;self.vehicle=vehicle;self.invalidate()
    def invalidate(self,*_):
        self.epoch+=1;self.next_read=0
        if self.job:self.job[0].cancel()
        populate(self.rows,[]);populate(self.compat,[]);self.note.setText('Loading research…' if self.vehicle else 'Select an owned vehicle')
    def tick(self):
        if not self.isVisible() or self.account is None or self.vehicle is None:return
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,e=self.job;self.job=None;s=result(f)
            if e==self.epoch:
                if isinstance(s,dict) and tuple(s.get('account') or ())==self.account and s.get('vehicle') is not None:
                    i=s['vehicle'];self.note.setText(info(s)+' · '+names(s,[i])+' · Combat XP '+fmt(s['xp'].get(i)))
                    populate(self.rows,edge_rows(s,[e for e in s['edges'] if e['source']==i]))
                    rows=[]
                    for mid in s['compatibility'].get(i,[]):
                        r=s['items'].get(mid,{})
                        rows.append((mid,(r.get('name','ID '+str(mid)),r.get('status'),r.get('depot'),mid in s['mounted'].get(i,[]),r.get('price'))))
                    populate(self.compat,rows)
                else:self.note.setText('Vehicle research unavailable or account changed');populate(self.rows,[]);populate(self.compat,[])
            self.next_read=now+5
        if self.job is None and now>=self.next_read:
            try:self.job=(self.ctx.data_task('research_vehicle','core_data_research_snapshot',self.account,self.vehicle),self.epoch)
            except (RuntimeError,Full):self.next_read=now+2
    def stop(self):
        self.timer.stop()
        if self.job:self.job[0].cancel()

def register(ctx):
    page=None;views=[]
    def create():
        nonlocal page
        page=ResearchPage(ctx);return page
    def vehicle():
        v=VehicleResearch(ctx);views.append(v);return v
    def changed(account):
        if page is not None:page.invalidate(account)
        for v in views:v.invalidate()
    def stop():
        if page is not None:page.stop()
        for v in views:v.stop()
    return dict(pages={'Research':create},services={'research_vehicle_view':vehicle},events={'core_account_changed':changed,'settings_changed':changed},stop=stop)
