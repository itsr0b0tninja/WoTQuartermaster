"""Inventory 0.1.1 — shared account stock, item details and optional Garage views."""
import json,time,re,html
from concurrent.futures import CancelledError
from queue import Full
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QColor,QPalette,QPixmap
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QLineEdit,QTableWidget,
 QTableWidgetItem,QAbstractItemView,QTextBrowser,QSplitter,QHeaderView)

GROUPS=['Overview','Equipment','Ammunition','Consumables','Directives','Personal reserves','Vehicle modules','Crew items','Customisation','Other']
def label(value=''):
    w=QLabel(value);w.setWordWrap(True);w.setTextFormat(Qt.TextFormat.PlainText);return w
def plain_description(value):
    if not isinstance(value,str):return ''
    return html.unescape(re.sub(r'<[^>]*>','',value)).strip()
def display(v):
    if v is None:return 'Unknown'
    if isinstance(v,bool):return 'Yes' if v else 'No'
    if isinstance(v,(int,float)):return f'{v:,g}' if isinstance(v,float) else f'{v:,}'
    if isinstance(v,dict):return ', '.join(field_label(k)+': '+display(x) for k,x in v.items()) or 'None reported'
    if isinstance(v,list):return ', '.join(display(x) for x in v) or 'None reported'
    return str(v)
def field_label(k):
    value=str(k)
    labels={'resourceType':'Resource type','isPercentage':'Percentage effect','targetType':'Target type','piercingPower':'Penetration','cooldown':'Cooldown','isForSale':'Can be sold','isRemovable':'Removable','effectTime':'Duration','effectValue':'Effect'}
    return labels.get(value,re.sub(r'(?<=[a-z0-9])(?=[A-Z])',' ',value).replace('_',' ').capitalize())
def mounted_text(row):return 'N/A' if row.get('mounted_applicable') is False else row.get('mounted')
def money(v):
    if not isinstance(v,dict):return 'Unknown'
    names={'credits':'credits','gold':'gold','crystal':'bonds','eventCoin':'event coins','bpcoin':'Battle Pass points','equipCoin':'equipment components'}
    return ' · '.join(display(x)+' '+names.get(k,k) for k,x in v.items() if x>0) or 'No positive quote'
def table(headers):
    w=QTableWidget(0,len(headers));w.setHorizontalHeaderLabels(headers);w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    w.verticalHeader().hide();w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive);w.horizontalHeader().setStretchLastSection(True)
    w.setAlternatingRowColors(True);w.setWordWrap(True)
    p=w.palette();p.setColor(QPalette.ColorRole.Base,QColor('#202429'));p.setColor(QPalette.ColorRole.AlternateBase,QColor('#292e34'))
    p.setColor(QPalette.ColorRole.Text,QColor('#e5e8ec'));p.setColor(QPalette.ColorRole.Highlight,QColor('#465971'));p.setColor(QPalette.ColorRole.HighlightedText,QColor('#ffffff'));w.setPalette(p)
    w.setStyleSheet('QTableWidget {background:#202429;alternate-background-color:#292e34;color:#e5e8ec;gridline-color:#42474f;selection-background-color:#465971;selection-color:white;} QHeaderView::section {background:#333941;color:#edf1f5;padding:5px;border:1px solid #434951;}')
    w.setColumnWidth(0,200)
    return w
def fill(w,rows,selected=-1):
    w.blockSignals(True)
    try:
        w.setRowCount(len(rows))
        for i,row in enumerate(rows):
            for j,v in enumerate(row):
                t=display(v);item=w.item(i,j)
                if item is None:w.setItem(i,j,QTableWidgetItem(t))
                elif item.text()!=t:item.setText(t)
        if selected>=0:w.setCurrentCell(selected,0)
        else:w.clearSelection();w.setCurrentCell(-1,-1)
        w.resizeRowsToContents()
    finally:w.blockSignals(False)
def future_result(f):
    try:return f.result()
    except CancelledError:return None
def row_key(r):return r['category'],r['id']
def quality(s):
    return ('Live account' if s.get('live') else 'Saved / offline account')+' · Configuration: '+s.get('configuration_quality','missing')
def value_text(value):
    return money(value.get('currencies'))+' · '+str(value.get('unvalued_rows',0))+' unvalued item rows'+(' · incomplete' if not value.get('complete') else '')+(' · saved quote' if value.get('saved') else '')
def subtotal(s,k):return value_text(s.get(k,{}))
def details_text(row,ref=None):
    if not row:return 'Select an item to see its details.'
    d=ref or {};out=[d.get('name') or row['name'],'Native identity: '+str(row['id']),'Category: '+row['group'],
       'Depot stock: '+display(row.get('depot'))+' ('+row.get('stock_quality','missing')+')',
       'Mounted / loaded: '+display(mounted_text(row))+(' (reported; may be incomplete)' if not row.get('mounted_complete') else ''),
       'Total observed units: '+display(row.get('total')),
       'Account purchase quote: '+money(row.get('buy')),'Account resale quote: '+money(row.get('sell')),
       'Account quote quality: '+row.get('price_quality','missing')]
    presentation=row.get('presentation') or row.get('reserve') or {}
    desc=plain_description(presentation.get('description'))
    if desc:out+=['','Game-reported description:',desc]
    if row.get('reserve'):
        reserve=row['reserve'];resource=reserve.get('resource')
        duration=reserve.get('duration_seconds')
        if type(duration) in (int,float) and duration>0:out+=['Duration: '+display(duration/60)+' minutes']
        if isinstance(resource,dict) and resource.get('isPercentage') is True and type(resource.get('value')) in (int,float):out+=['Reported effect: '+display(resource['value'])+'%']
    if row.get('vehicles'):
        out+=['','Mounted / loaded on:']+[str(v['vehicle'])+' · slot '+str(v['slot'])+' · '+display(v['count']) for v in row['vehicles']]
    if ref is None:out+=['','Reference details loading or not available.']
    else:
        out+=['','Reference quality: '+d.get('quality','missing'),plain_description(d.get('description')) or ('See game-reported description above' if desc else 'Description unavailable'),
              'Reference base purchase: '+money(d.get('base_buy')),'Reference base resale: '+money(d.get('base_sell'))]
        if d.get('shot'):out+=['','Exact gun / shell reference ('+d.get('context_quality','unknown')+'):',display(d['shot'])]
        if d.get('context_shell'):out+=['','Contextual shell statistics:',display(d['context_shell'])]
        if d.get('kpi'):out+=['','Native effects (reported values; not calculated final bonuses):',display(d['kpi'])]
        for field in ('level_range','fields','rules'):
            value=d.get(field)
            if isinstance(value,dict):value={k:v for k,v in value.items() if k not in ('name','userName','tags')}
            if value:out+=['',field.replace('_',' ').title()+':',display(value)]
    return '\n'.join(out)

class Detail(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.job=None;self.key=None;self.row=None;self.ref=None;self.next_read=0
        l=QVBoxLayout(self);l.setContentsMargins(0,0,0,0);self.icon=label('Local item icon unavailable');self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter);self.icon.setFixedHeight(64);l.addWidget(self.icon)
        self.text=QTextBrowser();self.text.setOpenExternalLinks(False);l.addWidget(self.text,1)
        self.text.setPlainText(details_text(None))
    def set_row(self,row,token,vehicle=None):
        v=vehicle or {}
        args=(row['category'],row['id'],v.get('tank_id'),v.get('gun'),v.get('turret'),row.get('image_resource')) if row else None
        key=(token,args) if row else None
        if key!=self.key:
            self.key=key;self.ref=None;self.next_read=0
            if self.job:self.job[0].cancel()
            self.icon.clear();self.icon.setText('Local item icon unavailable')
        self.row=row
        t=details_text(row,self.ref)
        if self.text.toPlainText()!=t:self.text.setPlainText(t)
    def tick(self):
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,k=self.job;self.job=None;r=future_result(f)
            if k==self.key and isinstance(r,dict):
                self.ref=r;self.text.setPlainText(details_text(self.row,r))
                pix=QPixmap(r['image']) if r.get('image') else QPixmap()
                if not pix.isNull():self.icon.setPixmap(pix.scaled(self.icon.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
            self.next_read=now+2
        if self.job is None and self.key and self.ref is None and now>=self.next_read:
            args=self.key[1]
            if (not self.row.get('reference') or not isinstance(args[1],int)) and not args[4]:
                self.ref={'quality':'No matched reference definition'};self.text.setPlainText(details_text(self.row,self.ref));return
            try:self.job=(self.ctx.data_task('inventory_item_'+format(id(self),'x'),'core_data_inventory_reference',*args),self.key)
            except (RuntimeError,Full):self.next_read=now+2
    def stop(self):
        if self.job:self.job[0].cancel()

class DepotPage(QWidget):
    def __init__(self,ctx):
        super().__init__();self.ctx=ctx;self.snapshot=None;self.account=None;self.offline=None;self.epoch=0;self.job=None;self.next_read=0;self.rows=[];self.selected=None;self.token=None
        l=QVBoxLayout(self);l.setContentsMargins(0,0,0,0)
        self.note=label('Waiting for saved inventory…');l.addWidget(self.note)
        self.accounts=QComboBox();self.accounts.hide();l.addWidget(self.accounts)
        self.summary=label();l.addWidget(self.summary)
        controls=QHBoxLayout();self.category=QComboBox();self.category.addItems(GROUPS);controls.addWidget(self.category)
        self.search=QLineEdit();self.search.setPlaceholderText('Search item name or ID');controls.addWidget(self.search,1)
        self.sort=QComboBox();self.sort.addItems(['Name','Category','Depot quantity','Mounted quantity','Total quantity','Resale credits']);controls.addWidget(self.sort)
        self.direction=QComboBox();self.direction.addItems(['Ascending','Descending']);controls.addWidget(self.direction);l.addLayout(controls)
        split=QSplitter();self.grid=table(['Item','Category','Depot','Mounted','Total','Stock quality']);split.addWidget(self.grid)
        for i,w in enumerate((205,110,70,70,70,90)):self.grid.setColumnWidth(i,w)
        self.detail=Detail(ctx);split.addWidget(self.detail);split.setSizes([580,400]);l.addWidget(split,1)
        self.accounts.currentIndexChanged.connect(ctx.guard(self.choose_account))
        self.grid.currentCellChanged.connect(ctx.guard(self.pick))
        self.search.textChanged.connect(ctx.guard(self.render))
        for w in (self.category,self.sort,self.direction):w.currentIndexChanged.connect(ctx.guard(self.render))
        self.timer=QTimer(self);self.timer.setInterval(100);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
    def invalidate(self,account=None):
        self.epoch+=1;self.next_read=0;self.snapshot=None;self.selected=None
        if account is not None and tuple(account)!=self.account:self.account=None;self.offline=None
        if self.job:self.job[0].cancel()
        self.note.setText('Refreshing inventory…');self.render()
    def choose_account(self,*_):
        a=self.accounts.currentData();self.offline=tuple(a) if a else None;self.account=None;self.invalidate()
    def accept(self,s):
        if not isinstance(s,dict) or s.get('error'):
            self.snapshot=None;self.note.setText('Inventory data unavailable; saved database retained.');self.render();return
        a=tuple(s['account']) if s.get('account') else None
        if a!=self.account:self.selected=None
        self.account=a;self.snapshot=s
        choices=[tuple(x) for x in s.get('accounts',[])];token=(tuple(choices),a,s.get('live'))
        if getattr(self,'account_token',None)!=token:
            self.account_token=token;self.accounts.blockSignals(True)
            try:
                self.accounts.clear();self.accounts.addItem('Choose saved account',None)
                for x in choices:self.accounts.addItem(x[0].upper()+' · '+x[1][-8:],x)
                self.accounts.setCurrentIndex(choices.index(a)+1 if a in choices else 0);self.accounts.setVisible(not s.get('live') and len(choices)>1)
            finally:self.accounts.blockSignals(False)
        if s.get('live'):self.offline=None
        self.note.setText(quality(s) if a else 'Choose a saved account.' if choices else 'Connect World of Tanks to collect your inventory.')
        self.render()
    def pick(self,*_):
        r=self.grid.currentRow();self.selected=row_key(self.rows[r]) if 0<=r<len(self.rows) else None
        self.detail.set_row(self.rows[r] if 0<=r<len(self.rows) else None,(self.account,(self.snapshot or {}).get('reference_token')))
    def render(self,*_):
        s=self.snapshot or {};group=self.category.currentText();q=self.search.text().casefold()
        rows=[r for r in s.get('rows',[]) if (group=='Overview' or r['group']==group) and q in (r['name']+' '+str(r['id'])).casefold()]
        rows.sort(key=lambda r:(r['name'].casefold(),str(r['id'])))
        field=('name','group','depot','mounted','total','sell')[self.sort.currentIndex()]
        def key(r):
            v=r.get(field)
            if field=='sell':return v.get('credits') if isinstance(v,dict) else None
            return v.casefold() if isinstance(v,str) else v
        known=[r for r in rows if key(r) is not None];unknown=[r for r in rows if key(r) is None]
        known.sort(key=key,reverse=self.direction.currentIndex()==1);self.rows=known+unknown
        data=[(r['name'],r['group'],r['depot'],mounted_text(r),r['total'],r['stock_quality']) for r in self.rows]
        token=(self.account,tuple(data))
        idx=next((i for i,r in enumerate(self.rows) if row_key(r)==self.selected),-1)
        if token!=self.token:self.token=token;fill(self.grid,data,idx)
        elif idx<0 and self.grid.currentRow()>=0:self.grid.clearSelection()
        self.detail.set_row(self.rows[idx] if idx>=0 else None,(self.account,s.get('reference_token')))
        qs=s.get('stock_quality',{});bad=[k+' ('+v+')' for k,v in qs.items() if v!='verified']
        self.summary.setText(str(len(self.rows))+' item identities shown · Depot reported resale subtotal: '+subtotal(s,'depot_value')+'\nMounted reported-price subtotal (not liquidation value): '+subtotal(s,'mounted_value')+('\nUnavailable / incomplete stock: '+', '.join(bad) if bad else '')) if s.get('account') else self.summary.clear()
    def tick(self):
        if not self.isVisible():return
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,e=self.job;self.job=None;r=future_result(f)
            if e==self.epoch:self.accept(r)
            self.next_read=now+2
        if self.job is None and now>=self.next_read:
            try:self.job=(self.ctx.data_task('inventory_stock','core_data_inventory_snapshot',self.offline),self.epoch)
            except (Full,RuntimeError):self.next_read=now+2
        self.detail.tick()
    def stop(self):
        self.timer.stop();self.detail.stop()
        if self.job:self.job[0].cancel()

class VehicleInventoryView(QWidget):
    def __init__(self,ctx,category):
        super().__init__();self.ctx=ctx;self.category=category;self.account=None;self.vehicle=None;self.epoch=0;self.job=None;self.fit_job=None;self.fit=None;self.next_read=0;self.snapshot=None;self.rows=[];self.selected=None;self.token=None;self.fit_token=None
        l=QVBoxLayout(self);self.note=label('Select an owned vehicle');l.addWidget(self.note)
        self.summary=label();l.addWidget(self.summary)
        split=QSplitter();left=QWidget();ll=QVBoxLayout(left);ll.setContentsMargins(0,0,0,0)
        self.grid=table(['Slot','Installed / loaded item','Count','Depot','Status']);self.grid.setColumnWidth(0,65);self.grid.setColumnWidth(1,205);ll.addWidget(self.grid,1)
        self.fit_note=label('Depot stock compatibility: select a vehicle.');ll.addWidget(self.fit_note)
        self.available=table(['Depot item','Quantity','Reference slots']);ll.addWidget(self.available,1)
        split.addWidget(left);self.detail=Detail(ctx);split.addWidget(self.detail);split.setSizes([570,370]);l.addWidget(split,1)
        self.grid.currentCellChanged.connect(ctx.guard(self.pick));self.available.currentCellChanged.connect(ctx.guard(self.pick_available))
        self.timer=QTimer(self);self.timer.setInterval(100);self.timer.timeout.connect(ctx.guard(self.tick));self.timer.start()
        self.set_vehicle=ctx.guard(self.set_vehicle)
    def set_vehicle(self,account,vehicle):
        a=tuple(account) if account else None
        if (a,vehicle)==(self.account,self.vehicle):return
        self.account,self.vehicle=a,vehicle;self.invalidate()
    def invalidate(self,*_):
        self.epoch+=1;self.snapshot=None;self.fit=None;self.fit_token=None;self.next_read=0;self.selected=None;self.rows=[];self.token=None;self.candidates=[];self.candidate_token=None
        for j in (self.job,self.fit_job):
            if j:j[0].cancel()
        fill(self.grid,[]);fill(self.available,[]);self.detail.set_row(None,None);self.summary.clear()
        self.note.setText('Loading vehicle inventory…' if self.vehicle is not None else 'Select an owned vehicle')
        self.fit_note.setText('Depot stock compatibility: awaiting reference observations.')
    def vehicle_data(self):return (self.snapshot or {}).get('vehicles',{}).get(self.vehicle,{})
    def item_map(self):return {row_key(r):r for r in (self.snapshot or {}).get('rows',[])}
    def pick(self,*_):
        i=self.grid.currentRow()
        if 0<=i<len(self.rows):
            r=self.rows[i];self.selected=(r['category'],r['id']) if r.get('id') is not None else None
            self.available.blockSignals(True);self.available.clearSelection();self.available.blockSignals(False)
            self.show_detail()
    def pick_available(self,*_):
        i=self.available.currentRow()
        if 0<=i<len(self.candidates):
            self.selected=row_key(self.candidates[i]);self.grid.blockSignals(True);self.grid.clearSelection();self.grid.blockSignals(False);self.show_detail()
    def show_detail(self):
        self.detail.set_row(self.item_map().get(self.selected),(self.account,(self.snapshot or {}).get('reference_token')),self.vehicle_data())
    def render(self,s):
        self.snapshot=s;v=self.vehicle_data();items=self.item_map()
        cats=[self.category]+(['BATTLE_BOOSTER'] if self.category=='EQUIPMENT' else [])
        self.rows=[r for cat in cats for r in v.get('slots',{}).get(cat,[])]
        data=[]
        for r in self.rows:
            row=items.get((r['category'],r['id']),{})
            slot=str(r['slot']+1) if isinstance(r['slot'],int) else str(r['slot'])
            if r['category']=='BATTLE_BOOSTER':slot='Directive '+slot
            data.append((slot,row.get('name',r.get('status')),r['count'],row.get('depot'),r['status']))
        token=(tuple(data),self.account,self.vehicle)
        if token!=self.token:
            self.token=token;idx=next((i for i,r in enumerate(self.rows) if (r['category'],r['id'])==self.selected),-1);fill(self.grid,data,idx)
        self.note.setText(quality(s)+' · '+str(v.get('name') or 'Vehicle')+(' · loadout unavailable' if not v.get('setup_available') else ''))
        if self.category=='SHELL':
            total=sum(r['count'] for r in self.rows if type(r['count']) is int);complete=all(type(r['count']) is int for r in self.rows) and v.get('setup_available') and s.get('configuration_quality')=='verified'
            self.summary.setText('Reported loaded shells: '+display(total)+' / '+display(v.get('ammo_capacity'))+(' · incomplete observations' if not complete else '')+'\nLoadout replacement: '+value_text(v.get('replacement',{}).get(self.category,{})))
        else:self.summary.setText('Installed slots as reported. Item effects are reference definitions, not calculated active bonuses.\nReplacement quote: '+value_text(v.get('replacement',{}).get(self.category,{})))
        self.render_available();self.show_detail()
    def render_available(self):
        s=self.snapshot or {};fit=self.fit or {};mapping=fit.get('items',{})
        self.candidates=[r for r in s.get('rows',[]) if r['category']==self.category and (r.get('depot') or 0)>0 and any(x.get('allowed') for x in mapping.get(r['id'],[]))]
        data=[(r['name'],r['depot'],', '.join(str(x['slot']+1) for x in mapping[r['id']] if x.get('allowed'))) for r in self.candidates]
        t=tuple(data)
        if getattr(self,'candidate_token',None)!=t:
            self.candidate_token=t;fill(self.available,data,next((i for i,r in enumerate(self.candidates) if row_key(r)==self.selected),-1))
        if self.category=='SHELL':self.fit_note.setText('Depot shells in the matching gun reference; not a live fit calculation.' if fit.get('items') else 'No matching gun ammunition reference available.')
        else:self.fit_note.setText('Depot items with a historical stock-vehicle fit observation. Current setup compatibility is not verified.' if fit.get('items') else 'Stock-vehicle fit observations unavailable.')
    def tick(self):
        if not self.isVisible() or self.vehicle is None or self.account is None:return
        now=time.monotonic()
        if self.job and self.job[0].done():
            f,e=self.job;self.job=None;s=future_result(f)
            if e==self.epoch:
                if isinstance(s,dict) and tuple(s.get('account') or ())==self.account and self.vehicle in s.get('vehicles',{}):self.render(s)
                else:self.snapshot=None;self.rows=[];fill(self.grid,[]);fill(self.available,[]);self.detail.set_row(None,None);self.note.setText('Vehicle inventory unavailable or account changed')
            self.next_read=now+2
        if self.job is None and now>=self.next_read:
            try:self.job=(self.ctx.data_task('inventory_vehicle_'+self.category.lower(),'core_data_inventory_snapshot',self.account,self.vehicle),self.epoch)
            except (RuntimeError,Full):self.next_read=now+2
        if self.fit_job and self.fit_job[0].done():
            f,k=self.fit_job;self.fit_job=None;d=future_result(f)
            if k==self.fit_token and isinstance(d,dict):self.fit=d;self.render_available()
        v=self.vehicle_data()
        if v:
            k=(self.epoch,v.get('tank_id'),v.get('gun'),v.get('turret'),(self.snapshot or {}).get('reference_token'))
            if k!=self.fit_token:self.fit_token=k;self.fit=None;self.render_available()
            if self.fit_job is None and self.fit is None:
                try:self.fit_job=(self.ctx.data_task('inventory_fit_'+self.category.lower(),'core_data_inventory_fit',v['tank_id'],self.category,v.get('gun'),v.get('turret')),k)
                except (RuntimeError,Full):pass
        self.detail.tick()
    def stop(self):
        self.timer.stop();self.detail.stop()
        for j in (self.job,self.fit_job):
            if j:j[0].cancel()

def register(ctx):
    page=None;views=[]
    def create():
        nonlocal page
        page=DepotPage(ctx);return page
    def vehicle(category):
        v=VehicleInventoryView(ctx,category);views.append(v);return v
    def changed(account):
        if page is not None:page.invalidate(account)
        for view in views:view.invalidate()
    def stop():
        if page is not None:page.stop()
        for v in views:v.stop()
    return dict(pages={'Depot':create},services={'inventory_equipment_view':lambda:vehicle('OPTIONALDEVICE'),
                'inventory_ammunition_view':lambda:vehicle('SHELL'),'inventory_consumables_view':lambda:vehicle('EQUIPMENT')},
                events={'core_account_changed':changed},stop=stop)
