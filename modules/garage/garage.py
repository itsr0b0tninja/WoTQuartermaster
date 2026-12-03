"""Alpha Garage 0.1.0. Owns presentation, not database writes or advice."""
from concurrent.futures import CancelledError
from queue import Full
import time
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QComboBox,QCheckBox,
    QSplitter,QListWidget,QListWidgetItem,QTabWidget,QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView)


def text(value):
    if value is None:return 'Unknown'
    if type(value) is bool:return 'Yes' if value else 'No'
    if isinstance(value,(int,float)):
        return f'{value:,.2f}'.rstrip('0').rstrip('.') if isinstance(value,float) else f'{value:,}'
    if isinstance(value,(list,tuple)):return ' / '.join(text(x) for x in value)
    if isinstance(value,dict):return ' · '.join(f'{k}: {text(v)}' for k,v in value.items() if v is not None) or 'Unknown'
    return str(value)


def label(value=''):
    w=QLabel(value);w.setTextFormat(Qt.TextFormat.PlainText);w.setWordWrap(True);return w


def table(headers):
    t=QTableWidget(0,len(headers));t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.verticalHeader().hide();t.setAlternatingRowColors(True);t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True);return t


def fill(t,rows):
    t.setUpdatesEnabled(False)
    try:
        t.setRowCount(len(rows))
        for r,row in enumerate(rows):
            for c,v in enumerate(row):
                item=QTableWidgetItem(str(v));item.setToolTip(str(v));t.setItem(r,c,item)
    finally:t.setUpdatesEnabled(True)


class GaragePage(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.snapshot=None;self.detail=None;self.account=None;self.offline_account=None
        self.inspected=None;self.epoch=0;self.snapshot_job=None;self.detail_job=None;self.next_snapshot=0;self.next_detail=0;self.detail_token=None;self.list_token=None;self.account_token=None
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        self.note=label('Waiting for saved garage data…');outer.addWidget(self.note)
        self.account_box=QComboBox();self.account_box.hide();outer.addWidget(self.account_box);self.account_box.currentIndexChanged.connect(ctx.guard(self.choose_account))
        controls=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText('Search owned vehicles');controls.addWidget(self.search,2)
        self.nation=QComboBox();self.nation.addItems(['All nations','USSR','Germany','USA','China','France','UK','Japan','Czechoslovakia','Sweden','Poland','Italy','Unknown']);controls.addWidget(self.nation)
        self.tier=QComboBox();self.tier.addItems(['All tiers']+[str(n) for n in range(1,12)]+['Unknown']);controls.addWidget(self.tier)
        self.kind=QComboBox();self.kind.addItems(['All classes','Light tank','Medium tank','Heavy tank','Tank destroyer','SPG','Unknown']);controls.addWidget(self.kind)
        self.status=QComboBox();self.status.addItems(['All statuses','Premium','Elite','Rented','Locked','Standard','Unknown']);controls.addWidget(self.status);outer.addLayout(controls)
        self.follow=QCheckBox('Follow selected in-game vehicle');self.follow.setChecked(ctx.follow_vehicle());self.follow.toggled.connect(ctx.guard(self.follow_changed));outer.addWidget(self.follow)
        split=QSplitter();self.vehicles=QListWidget();self.vehicles.setMinimumWidth(140);split.addWidget(self.vehicles)
        right=QWidget();r=QVBoxLayout(right);r.setContentsMargins(4,0,0,0);head=QHBoxLayout()
        self.image=label('Vehicle image unavailable');self.image.setAlignment(Qt.AlignmentFlag.AlignCenter);self.image.setFixedSize(180,96);head.addWidget(self.image)
        headings=QVBoxLayout();self.title=label('Select a vehicle');self.title.setStyleSheet('font-size: 18px; font-weight: bold');headings.addWidget(self.title)
        self.description=label();headings.addWidget(self.description);head.addLayout(headings,1);r.addLayout(head)
        self.detail_note=label();r.addWidget(self.detail_note)
        self.tabs=QTabWidget();over=QWidget();o=QVBoxLayout(over);self.resources=label();o.addWidget(self.resources)
        self.stats=table(['Category','Statistic','Stock','Current','Change']);o.addWidget(self.stats,1);self.tabs.addTab(over,'Overview')
        self.modules=table(['Component','Stock','Installed','Characteristics (stock → installed)']);self.tabs.addTab(self.modules,'Modules')
        r.addWidget(self.tabs,1);split.addWidget(right);split.setStretchFactor(1,1);split.setSizes([210,740]);outer.addWidget(split,1)
        self.vehicles.currentItemChanged.connect(ctx.guard(self.manual_pick));self.search.textChanged.connect(ctx.guard(self.render_list))
        for c in (self.nation,self.tier,self.kind,self.status):c.currentIndexChanged.connect(ctx.guard(self.render_list))
        self.timer=QTimer(self);self.timer.setInterval(250);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
    def clear_detail(self):
        self.detail=None;self.detail_token=None;self.title.setText('Select a vehicle');self.description.clear();self.resources.clear();self.detail_note.clear();self.image.clear();self.image.setText('Vehicle image unavailable');fill(self.stats,[]);fill(self.modules,[])
    def context_changed(self,account=None):
        # In-flight results from an old account cannot repaint the page.
        self.epoch+=1;self.next_snapshot=0
        if account is not None and tuple(account)!=self.account:
            self.snapshot=None;self.account=None;self.offline_account=None;self.inspected=None;self.list_token=None
            self.vehicles.clear();self.account_box.hide();self.account_token=None;self.clear_detail();self.note.setText('Refreshing account data…')
    def sync_follow(self):
        value=self.ctx.follow_vehicle();self.follow.blockSignals(True);self.follow.setChecked(value);self.follow.blockSignals(False);self.apply_selection()
    def follow_changed(self,value):
        self.ctx.follow_vehicle(bool(value));self.apply_selection()
    def choose_account(self,*_):
        a=self.account_box.currentData();self.offline_account=tuple(a) if a else None
        self.epoch+=1;self.snapshot=None;self.account=None;self.inspected=None;self.list_token=None;self.vehicles.clear();self.clear_detail();self.next_snapshot=0
    def manual_pick(self,current,previous):
        if current is None:return
        inv=current.data(Qt.ItemDataRole.UserRole)
        if self.follow.isChecked():self.follow.setChecked(False)
        self.select(inv);self.render_list()
    def select(self,inv):
        if inv!=self.inspected:
            self.inspected=inv;self.clear_detail();self.next_detail=0
    def apply_selection(self):
        s=self.snapshot or {};rows=s.get('vehicles',[]);ids=[v['inventory_id'] for v in rows]
        if self.follow.isChecked() and s.get('live'):
            self.select(s.get('selected') if s.get('selected') in ids else None)
        elif self.inspected not in ids:self.select(ids[0] if len(ids)==1 else None)
        self.render_list()
    def accept_snapshot(self,s):
        if not isinstance(s,dict) or s.get('error'):
            self.note.setText('Garage data unavailable. Existing database retained.');return
        a=s.get('account');a=tuple(a) if a else None
        if a!=self.account:
            self.epoch+=1;self.account=a;self.inspected=None;self.clear_detail();self.list_token=None
        self.snapshot=s
        choices=[tuple(x) for x in s.get('accounts',[])]
        account_token=(tuple(choices),a,bool(s.get('live')))
        if account_token!=self.account_token:
            self.account_token=account_token
            self.account_box.blockSignals(True)
            try:
                self.account_box.clear();self.account_box.addItem('Choose a saved account',None)
                for entry in choices:self.account_box.addItem(entry[0].upper()+' · '+entry[1][-8:],entry)
                self.account_box.setCurrentIndex(choices.index(a)+1 if a in choices else 0)
                self.account_box.setVisible(not s.get('live') and len(choices)>1)
            finally:self.account_box.blockSignals(False)
        if s.get('live'):self.offline_account=None
        if a is None:self.note.setText('Choose a saved account.' if choices else 'Connect World of Tanks to collect your garage.')
        else:self.note.setText(f"{len(s.get('vehicles',[]))} owned vehicles · "+('Live account' if s.get('live') else 'Saved / offline account')+' · Ownership: '+s.get('inventory_quality','missing'))
        self.apply_selection()
    def filter_row(self,v):
        if self.search.text().casefold() not in str(v['name']).casefold():return False
        for combo,field in ((self.nation,'nation'),(self.kind,'vehicle_class')):
            if combo.currentIndex() and combo.currentText()!=v.get(field):return False
        if self.tier.currentIndex() and self.tier.currentText()!=str(v.get('tier') if v.get('tier') is not None else 'Unknown'):return False
        c=v.get('configuration') or {};status=self.status.currentText();flag={'Premium':'isPremium','Elite':'isElite','Rented':'isRented','Locked':'isLocked'}.get(status)
        if flag:return c.get(flag) is True
        if status=='Standard':return c.get('isPremium') is False and c.get('isRented') is False
        if status=='Unknown':return any(c.get(k) is None for k in ('isPremium','isElite','isRented','isLocked'))
        return True
    def render_list(self,*_):
        rows=sorted((v for v in (self.snapshot or {}).get('vehicles',[]) if self.filter_row(v)),key=lambda v:(str(v['name']).casefold(),v['inventory_id']))
        token=(self.account,self.inspected,tuple((v['inventory_id'],v['name'],v['tier'],v['nation'],v['vehicle_class']) for v in rows))
        if token==self.list_token:return
        self.list_token=token;self.vehicles.blockSignals(True)
        try:
            self.vehicles.clear()
            for v in rows:
                i=QListWidgetItem(f"{v['name']}\nTier {text(v['tier'])} · {v['nation']} · {v['vehicle_class']}");i.setData(Qt.ItemDataRole.UserRole,v['inventory_id']);self.vehicles.addItem(i)
                if v['inventory_id']==self.inspected:self.vehicles.setCurrentItem(i)
        finally:self.vehicles.blockSignals(False)
    def tick(self):
        if not self.isVisible():return
        now=time.monotonic()
        if self.snapshot_job is not None and self.snapshot_job[0].done():
            f,epoch=self.snapshot_job;self.snapshot_job=None
            try:
                value=f.result()
                if epoch==self.epoch:self.accept_snapshot(value)
            except CancelledError:pass
            self.next_snapshot=now+2
        if self.detail_job is not None and self.detail_job[0].done():
            f,epoch,token,inv=self.detail_job;self.detail_job=None
            try:
                d=f.result()
                if epoch==self.epoch and inv==self.inspected and d and tuple(d.get('account') or ())==self.account:
                    self.render_detail(d);self.detail_token=token;self.next_detail=now+30
                elif epoch==self.epoch and inv==self.inspected:
                    self.detail_note.setText('Vehicle details not yet available.');self.detail_token=token;self.next_detail=now+3
            except CancelledError:pass
        if self.snapshot_job is None and now>=self.next_snapshot:
            try:self.snapshot_job=(self.ctx.data_task('snapshot','core_data_garage_snapshot',self.offline_account),self.epoch)
            except (Full,RuntimeError):self.next_snapshot=now+2
        row=next((v for v in (self.snapshot or {}).get('vehicles',[]) if v['inventory_id']==self.inspected),None)
        if row is not None and self.account is not None and self.detail_job is None:
            s=self.snapshot;token=repr((self.account,row['inventory_id'],row['configuration'],row['configuration_quality'],row['combat_xp'],row['performance_revision'],s.get('live'),s.get('catalogue'),s.get('reference_state')))
            if token!=self.detail_token or now>=self.next_detail:
                try:self.detail_job=(self.ctx.data_task('detail','core_data_garage_detail',self.inspected,self.account),self.epoch,token,self.inspected)
                except (Full,RuntimeError):self.next_detail=now+2
    def render_detail(self,d):
        self.detail=d;v=d['vehicle'];c=v['configuration'];self.title.setText(f"{v['name']} · Tier {text(v['tier'])} · {v['nation']} · {v['vehicle_class']}")
        self.description.setText(str(d.get('description') or ''))
        flags=[name for flag,name in (('isPremium','Premium'),('isElite','Elite'),('isRented','Rental'),('isLocked','Locked')) if c.get(flag) is True]
        self.resources.setText(' · '.join(flags+[f"Combat XP: {text(v['combat_xp'])}",f"Purchase: {text(c.get('purchase_price'))}",f"Resale: {text(c.get('resale_price'))}",f"Personal discount price: {text(c.get('personal_discount_price'))}"]))
        p=v.get('performance') or {};sample=p.get('sampled_at');age=time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(sample)) if isinstance(sample,(int,float)) else 'not sampled'
        self.detail_note.setText(f"Reference: {d['reference_quality'].replace('_',' ')} · Setup: {v['configuration_quality']} · Configured performance: {v['performance_quality']} ({age})")
        if not p:self.detail_note.setText(self.detail_note.text()+' · Awaiting matching configured sample; Connector 0.1.9 required.')
        pm=QPixmap(d['image']) if d.get('image') else QPixmap();self.image.clear()
        if pm.isNull():self.image.setText('Vehicle image unavailable')
        else:self.image.setPixmap(pm.scaled(self.image.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
        def stat(n,unit):return text(n)+(' '+unit if n is not None and unit else '')
        def change(n,unit):return ('+' if n>0 else '')+stat(n,unit) if n is not None else '—'
        fill(self.stats,[(r['group'],r['label'],stat(r['stock'],r['unit']),stat(r['current'],r['unit']),change(r['delta'],r['unit'])) for r in d['statistics']])
        fields={'level':'Tier','weight':'Weight (kg)','maxHealth':'Module HP','power':'Native engine power','maxAmmo':'Ammo capacity','clip':'Magazine','reloadTime':'Reload (s)','aimingTime':'Aim (s)','rotationSpeed':'Native traverse (rad/s)','distance':'Radio range','terrainResistance':'Terrain resistance','loadLimit':'Native load limit','maxLoad':'Native max load','maxWeight':'Native max weight'}
        fill(self.modules,[(m['label'],m['stock_name'] or ('ID '+str(m['stock_id']) if m['stock_id'] else 'Unknown'),m['mounted_name'] or ('ID '+str(m['mounted_id']) if m['mounted_id'] else 'Unknown'),'; '.join(f"{fields.get(k,k)}: {text(x['stock'])} → {text(x['mounted'])}" for k,x in m['characteristics'].items()) or 'Unknown') for m in d['modules']])


def register(ctx):
    page=None
    def create():
        nonlocal page
        page=GaragePage(ctx);return page
    def changed(_):
        if page is not None:page.context_changed(_)
    def settings(_):
        if page is not None:page.sync_follow()
    def stop():
        if page is not None:page.timer.stop()
    return dict(pages={'Garage':create},events={'core_account_changed':changed,'settings_changed':settings},stop=stop)
