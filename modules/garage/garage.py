"""Alpha Garage 0.1.2. Owns presentation, not database writes or advice."""
from concurrent.futures import CancelledError
from queue import Full
import time
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QPixmap,QPalette,QColor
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


TABLE_STYLE = '''
QTableWidget { background-color:#202429; alternate-background-color:#2b3036; color:#e2e5e8; gridline-color:#424951; selection-background-color:#455b72; selection-color:#ffffff; border:1px solid #49515a; }
QTableWidget::item { padding:4px 6px; }
QTableWidget::item:selected { background-color:#455b72; color:#ffffff; }
QHeaderView { background-color:#373e46; color:#f0f2f4; }
QHeaderView::section { background-color:#373e46; color:#f0f2f4; border:0; border-right:1px solid #505861; border-bottom:1px solid #505861; padding:6px; font-weight:bold; }
QTableCornerButton::section { background-color:#373e46; border:0; }
'''

def table(headers):
    t=QTableWidget(0,len(headers));t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    # Set both palette and style sheet: the Windows native alternate/header palette is not dark.
    palette=t.palette()
    for role,color in ((QPalette.ColorRole.Base,'#202429'),(QPalette.ColorRole.AlternateBase,'#2b3036'),(QPalette.ColorRole.Text,'#e2e5e8'),(QPalette.ColorRole.WindowText,'#e2e5e8'),(QPalette.ColorRole.Button,'#373e46'),(QPalette.ColorRole.ButtonText,'#f0f2f4'),(QPalette.ColorRole.Highlight,'#455b72'),(QPalette.ColorRole.HighlightedText,'#ffffff')):
        palette.setColor(role,QColor(color))
    t.setPalette(palette);t.setStyleSheet(TABLE_STYLE);t.setAlternatingRowColors(True)
    t.verticalHeader().hide();t.verticalHeader().setDefaultSectionSize(30);t.setWordWrap(True)
    h=t.horizontalHeader();h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive);h.setMinimumSectionSize(65)
    widths=[130,210,130,130,110] if len(headers)==5 else [120,175,175,320]
    for i,w in enumerate(widths):t.setColumnWidth(i,w)
    h.setStretchLastSection(True)
    resize=QTimer(t);resize.setSingleShot(True);resize.setInterval(100)
    resize.timeout.connect(t.resizeRowsToContents)
    h.sectionResized.connect(lambda *_:resize.start())
    return t


def fill(t,rows):
    rows=tuple(tuple(str(v) for v in row) for row in rows)
    if getattr(t,'_shown_rows',None)==rows:return
    t.setUpdatesEnabled(False)
    try:
        t.setRowCount(len(rows))
        for r,row in enumerate(rows):
            for c,v in enumerate(row):
                item=t.item(r,c)
                if item is None:item=QTableWidgetItem();t.setItem(r,c,item)
                if item.text()!=v:item.setText(v);item.setToolTip(v)
        t._shown_rows=rows;t.resizeRowsToContents()
    finally:t.setUpdatesEnabled(True)


class GaragePage(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.snapshot=None;self.detail=None;self.account=None;self.offline_account=None
        self.inspected=None;self.epoch=0;self.snapshot_job=None;self.detail_jobs=[];self.request_number=0;self.detail_cache={};self.selection_started=0;self.next_snapshot=0;self.next_detail=0;self.detail_token=None;self.list_token=None;self.account_token=None
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        self.note=label('Waiting for saved garage data…');outer.addWidget(self.note)
        self.account_box=QComboBox();self.account_box.hide();outer.addWidget(self.account_box);self.account_box.currentIndexChanged.connect(ctx.guard(self.choose_account))
        controls=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText('Search owned vehicles');controls.addWidget(self.search,2)
        self.nation=QComboBox();self.nation.addItems(['All nations','USSR','Germany','USA','China','France','UK','Japan','Czechoslovakia','Sweden','Poland','Italy','Unknown']);controls.addWidget(self.nation)
        self.tier=QComboBox();self.tier.addItems(['All tiers']+[str(n) for n in range(1,12)]+['Unknown']);controls.addWidget(self.tier)
        self.kind=QComboBox();self.kind.addItems(['All classes','Light tank','Medium tank','Heavy tank','Tank destroyer','SPG','Unknown']);controls.addWidget(self.kind)
        self.status=QComboBox();self.status.addItems(['All statuses','Premium','Elite','Rented','Locked','Standard','Unknown']);controls.addWidget(self.status);outer.addLayout(controls)
        options=QHBoxLayout();self.follow=QCheckBox('Follow selected in-game vehicle');self.follow.setChecked(ctx.follow_vehicle());self.follow.toggled.connect(ctx.guard(self.follow_changed));options.addWidget(self.follow);options.addStretch()
        options.addWidget(label('Sort by:'));self.sort_by=QComboBox();self.sort_by.addItems(['Vehicle name','Tier','Nation','Vehicle class','Combat XP','Premium status']);options.addWidget(self.sort_by)
        self.sort_order=QComboBox();self.sort_order.addItems(['Ascending','Descending']);options.addWidget(self.sort_order);outer.addLayout(options)
        split=QSplitter();self.vehicles=QListWidget();self.vehicles.setMinimumWidth(140);split.addWidget(self.vehicles)
        right=QWidget();r=QVBoxLayout(right);r.setContentsMargins(4,0,0,0);head=QHBoxLayout()
        self.image=label('Vehicle image unavailable');self.image.setAlignment(Qt.AlignmentFlag.AlignCenter);self.image.setFixedSize(180,96);head.addWidget(self.image)
        headings=QVBoxLayout();self.title=label('Select a vehicle');self.title.setStyleSheet('font-size: 18px; font-weight: bold');headings.addWidget(self.title)
        self.description=label();headings.addWidget(self.description);head.addLayout(headings,1);r.addLayout(head)
        self.detail_note=label();r.addWidget(self.detail_note)
        self.tabs=QTabWidget();over=QWidget();o=QVBoxLayout(over);self.resources=label();o.addWidget(self.resources)
        self.stats=table(['Category','Statistic','Stock','Current','Change']);o.addWidget(self.stats,1);self.tabs.addTab(over,'Overview')
        self.modules=table(['Component','Stock','Installed','Characteristics (stock → installed)']);self.tabs.addTab(self.modules,'Modules')
        self.crew_view=ctx.optional_view('crew_vehicle_view')
        if isinstance(self.crew_view,QWidget):self.tabs.addTab(self.crew_view,'Crew')
        else:self.crew_view=None
        self.inventory_views=[]
        for service,title in (('inventory_equipment_view','Equipment'),('inventory_ammunition_view','Ammunition'),('inventory_consumables_view','Consumables'),('research_vehicle_view','Research')):
            view=ctx.optional_view(service)
            if isinstance(view,QWidget):self.inventory_views.append(view);self.tabs.addTab(view,title)
        self.performance=ctx.optional_view('battle_performance_summary')
        if self.performance is not None:self.tabs.addTab(self.performance,'Performance')
        r.addWidget(self.tabs,1);split.addWidget(right);split.setStretchFactor(1,1);split.setSizes([210,740]);outer.addWidget(split,1)
        self.vehicles.currentItemChanged.connect(ctx.guard(self.manual_pick));self.search.textChanged.connect(ctx.guard(self.render_list))
        for c in (self.nation,self.tier,self.kind,self.status,self.sort_by,self.sort_order):c.currentIndexChanged.connect(ctx.guard(self.render_list))
        self.timer=QTimer(self);self.timer.setInterval(75);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
    def sync_crew(self):
        row=self.selected_row()
        if self.performance is not None:self.performance.select(self.account if row else None,str(row['tank_id']) if row else None)
        if self.crew_view is not None:self.crew_view.set_vehicle(self.account,self.inspected)
        for view in self.inventory_views:view.set_vehicle(self.account,self.inspected)
    def clear_detail(self):
        self.detail=None;self.detail_token=None;self.title.setText('Select a vehicle');self.description.clear();self.resources.clear();self.detail_note.clear();self.image.clear();self.image.setText('Vehicle image unavailable');fill(self.stats,[]);fill(self.modules,[])
    def context_changed(self,account=None):
        if self.performance is not None:self.performance.select(None)
        # In-flight results from an old account cannot repaint the page.
        self.epoch+=1;self.next_snapshot=0;self.detail_cache.clear();self.cancel_obsolete(all_jobs=True)
        if self.crew_view is not None:self.crew_view.set_vehicle(None,None)
        for view in self.inventory_views:view.set_vehicle(None,None)
        if account is not None and tuple(account)!=self.account:
            self.snapshot=None;self.account=None;self.offline_account=None;self.inspected=None;self.list_token=None
            self.vehicles.clear();self.account_box.hide();self.account_token=None;self.clear_detail();self.note.setText('Refreshing account data…')
        else:
            # Refresh the live/offline boundary before reusing any previous details.
            self.snapshot=None;self.clear_detail();self.next_detail=0;self.note.setText('Refreshing saved account data…')
    def sync_follow(self):
        value=self.ctx.follow_vehicle();self.follow.blockSignals(True);self.follow.setChecked(value);self.follow.blockSignals(False);self.apply_selection()
    def follow_changed(self,value):
        self.ctx.follow_vehicle(bool(value));self.apply_selection()
    def choose_account(self,*_):
        a=self.account_box.currentData();self.offline_account=tuple(a) if a else None
        self.epoch+=1;self.detail_cache.clear();self.cancel_obsolete(all_jobs=True);self.snapshot=None;self.account=None;self.inspected=None;self.list_token=None;self.vehicles.clear();self.clear_detail();self.next_snapshot=0;self.sync_crew()
    def manual_pick(self,current,previous):
        if current is None:return
        inv=current.data(Qt.ItemDataRole.UserRole)
        if self.follow.isChecked():self.follow.setChecked(False)
        self.select(inv);self.render_list()
    def select(self,inv):
        if inv!=self.inspected:
            self.inspected=inv;self.selection_started=time.monotonic();self.cancel_obsolete();self.clear_detail();self.next_detail=0
            row=self.selected_row()
            if row is not None:
                self.show_header(row)
                self.detail_note.setText('Loading vehicle details…')
                self.request_detail()
            self.sync_crew()
    def selected_row(self):
        return next((v for v in (self.snapshot or {}).get('vehicles',[]) if v['inventory_id']==self.inspected),None)
    def token_for(self,row):
        s=self.snapshot or {}
        return repr((self.account,row['inventory_id'],row['tank_id'],row['name'],row['tier'],row['nation'],row['vehicle_class'],row['configuration'],row['configuration_quality'],row['ownership_quality'],row['combat_xp'],row['performance_revision'],s.get('live'),s.get('catalogue'),s.get('reference_state')))
    def cancel_obsolete(self,all_jobs=False):
        # Cancel only queued work. A running read cannot be interrupted through the existing API.
        for j in self.detail_jobs:
            if all_jobs or j['inv']!=self.inspected or j['epoch']!=self.epoch:j['future'].cancel()
    def request_detail(self):
        row=self.selected_row()
        if row is None or self.account is None:return
        now=time.monotonic();token=self.token_for(row)
        if token==self.detail_token and now<self.next_detail:return
        cached=self.detail_cache.get(row['inventory_id'])
        if cached and cached[0]==token and now<cached[1]:
            self.render_detail(cached[2]);self.detail_token=token;self.next_detail=cached[1]
            self.ctx.debug('GARAGE_DETAIL_CACHE_HIT',f'Cached vehicle rendered in {(time.monotonic()-self.selection_started)*1000:.1f} ms')
            return
        # Coalesce rapid clicks without delaying the immediate header or cache hit.
        if now-self.selection_started<0.075:return
        # Keep at most two running/queued detail reads. Prefer the latest selection.
        for j in self.detail_jobs:
            if j['token']!=token or j['epoch']!=self.epoch:j['future'].cancel()
        active=[j for j in self.detail_jobs if not j['future'].done()]
        if any(j['token']==token and j['epoch']==self.epoch and not j['future'].cancelled() for j in self.detail_jobs) or len(active)>=2:return
        if now<self.next_detail and self.detail_token is None:return
        if token!=self.detail_token:
            # A changed snapshot must not keep displaying a previous configuration as current.
            self.clear_detail();self.show_header(row);self.detail_note.setText('Loading vehicle details…')
        self.request_number+=1
        try:
            f=self.ctx.data_task('detail_'+str(self.request_number),'core_data_garage_detail',self.inspected,self.account)
        except (Full,RuntimeError):
            self.next_detail=now+1;return
        j=dict(future=f,epoch=self.epoch,token=token,inv=self.inspected,submitted=now,finished=None)
        f.add_done_callback(lambda _,j=j:j.update(finished=time.monotonic()))
        self.detail_jobs.append(j)
    def show_header(self,v):
        self.title.setText(f"{v['name']} · Tier {text(v['tier'])} · {v['nation']} · {v['vehicle_class']}")
        self.resources.setText('Combat XP: '+text(v.get('combat_xp')))
    def apply_selection(self):
        s=self.snapshot or {};rows=s.get('vehicles',[]);ids=[v['inventory_id'] for v in rows]
        if self.follow.isChecked() and s.get('live'):
            self.select(s.get('selected') if s.get('selected') in ids else None)
        elif self.inspected not in ids:self.select(ids[0] if len(ids)==1 else None)
        self.render_list();self.sync_crew()
    def accept_snapshot(self,s):
        if not isinstance(s,dict) or s.get('error'):
            self.note.setText('Garage data unavailable. Existing database retained.');return
        a=s.get('account');a=tuple(a) if a else None
        if a!=self.account:
            self.epoch+=1;self.detail_cache.clear();self.cancel_obsolete(all_jobs=True);self.account=a;self.inspected=None;self.clear_detail();self.list_token=None
        self.snapshot=s
        # Prune sold vehicles and invalidate cache entries whose inputs changed.
        live_rows={v['inventory_id']:self.token_for(v) for v in s.get('vehicles',[]) if v['inventory_id'] in self.detail_cache}
        for inv,entry in list(self.detail_cache.items()):
            if live_rows.get(inv)!=entry[0]:self.detail_cache.pop(inv,None)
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
        rows=[v for v in (self.snapshot or {}).get('vehicles',[]) if self.filter_row(v)]
        # Stable tie breaks, real numeric tier/XP, and missing values always last.
        rows.sort(key=lambda v:(str(v['name']).casefold(),v['inventory_id']))
        field=('name','tier','nation','vehicle_class','combat_xp','premium')[self.sort_by.currentIndex()]
        def key(v):
            x=(v.get('configuration') or {}).get('isPremium') if field=='premium' else v.get(field)
            if x is None or x=='Unknown':return None
            return x.casefold() if isinstance(x,str) else x
        known=[v for v in rows if key(v) is not None];unknown=[v for v in rows if key(v) is None]
        known.sort(key=key,reverse=self.sort_order.currentIndex()==1);rows=known+unknown
        token=(self.account,tuple((v['inventory_id'],v['name'],v['tier'],v['nation'],v['vehicle_class']) for v in rows))
        self.vehicles.blockSignals(True)
        try:
            if token!=self.list_token:
                self.list_token=token;self.vehicles.clear()
                for v in rows:
                    i=QListWidgetItem(f"{v['name']}\nTier {text(v['tier'])} · {v['nation']} · {v['vehicle_class']}");i.setData(Qt.ItemDataRole.UserRole,v['inventory_id']);self.vehicles.addItem(i)
            for i in range(self.vehicles.count()):
                item=self.vehicles.item(i)
                if item.data(Qt.ItemDataRole.UserRole)==self.inspected:
                    if self.vehicles.currentItem()!=item:self.vehicles.setCurrentItem(item)
                    break
            else:
                self.vehicles.setCurrentRow(-1)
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
        for j in self.detail_jobs[:]:
            f=j['future']
            if not f.done():continue
            self.detail_jobs.remove(j)
            try:d=f.result()
            except CancelledError:continue
            row=self.selected_row()
            if j['epoch']!=self.epoch or row is None or j['inv']!=self.inspected or j['token']!=self.token_for(row):continue
            if not isinstance(d,dict) or d.get('error') or tuple(d.get('account') or ())!=self.account or not isinstance(d.get('vehicle'),dict) or self.token_for(d['vehicle'])!=j['token']:
                self.detail_note.setText('Vehicle details not yet available.');self.detail_token=j['token'];self.next_detail=now+2
                continue
            began=time.monotonic();self.render_detail(d);finished=time.monotonic()
            # Cache only matching data, never use a cached live sample beyond its freshness window.
            expiry=now+30
            stamp=(d['vehicle'].get('performance') or {}).get('sampled_at')
            if d['vehicle'].get('performance_quality')=='verified' and isinstance(stamp,(int,float)):
                expiry=min(expiry,now+max(0,120-(time.time()-stamp)))
            self.detail_cache.pop(j['inv'],None);self.detail_cache[j['inv']]=(j['token'],expiry,d)
            while len(self.detail_cache)>16:self.detail_cache.pop(next(iter(self.detail_cache)))
            self.detail_token=j['token'];self.next_detail=max(now+0.1,expiry)
            self.ctx.debug('GARAGE_DETAIL_TIMING',f"Worker queue and retrieval: {((j['finished'] or began)-j['submitted'])*1000:.1f} ms; result dispatch: {(began-(j['finished'] or began))*1000:.1f} ms; UI render: {(finished-began)*1000:.1f} ms; since selection: {(finished-self.selection_started)*1000:.1f} ms")
        # Submit the selected detail before scheduling routine snapshot refresh.
        self.request_detail()
        if self.snapshot_job is None and now>=self.next_snapshot:
            try:self.snapshot_job=(self.ctx.data_task('snapshot','core_data_garage_snapshot',self.offline_account),self.epoch)
            except (Full,RuntimeError):self.next_snapshot=now+2
    def render_detail(self,d):
        self.detail=d;v=d['vehicle'];c=v['configuration'];self.title.setText(f"{v['name']} · Tier {text(v['tier'])} · {v['nation']} · {v['vehicle_class']}")
        self.description.setText(str(d.get('description') or ''))
        flags=[name for flag,name in (('isPremium','Premium'),('isElite','Elite'),('isRented','Rental'),('isLocked','Locked')) if c.get(flag) is True]
        self.resources.setText(' · '.join(flags+[f"Combat XP: {text(v['combat_xp'])}",f"Purchase: {text(c.get('purchase_price'))}",f"Resale: {text(c.get('resale_price'))}",f"Personal discount price: {text(c.get('personal_discount_price'))}"]))
        p=v.get('performance') or {};sample=p.get('sampled_at');age=time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(sample)) if isinstance(sample,(int,float)) else 'not sampled'
        self.detail_note.setText(f"Reference: {d['reference_quality'].replace('_',' ')} · Setup: {v['configuration_quality']} · Configured performance: {v['performance_quality']} ({age})")
        if not p:self.detail_note.setText(self.detail_note.text()+' · Awaiting a matching configured sample from the Connector.')
        image_started=time.monotonic()
        pm=QPixmap(d['image']) if d.get('image') else QPixmap();self.image.clear()
        if pm.isNull():self.image.setText('Vehicle image unavailable')
        else:self.image.setPixmap(pm.scaled(self.image.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
        self.ctx.debug('GARAGE_IMAGE_TIMING',f'Local pixmap decode and scale: {(time.monotonic()-image_started)*1000:.1f} ms')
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
        if page is not None:page.timer.stop();page.cancel_obsolete(all_jobs=True);page.detail_cache.clear()
    return dict(pages={'Garage':create},events={'core_account_changed':changed,'settings_changed':settings},stop=stop)
