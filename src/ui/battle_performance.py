"""Read-only history view. Queries use the shared module worker queue."""
import json
from concurrent.futures import CancelledError
from PySide6.QtCore import QTimer, QPointF
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QTabWidget,QComboBox,QLabel,QPlainTextEdit,QSpinBox
from .vehicle_table import table,fill
from src.core.playstyles import PROFILES


class TrendChart(QWidget):
    def __init__(self):
        super().__init__()
        self.values=[]
        self.setMinimumHeight(90)

    def paintEvent(self,event):
        painter=QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        valid=[v for v in self.values if v is not None]
        if not valid:
            painter.drawText(8,22,'Insufficient comparable history')
            return
        low,high=min(valid),max(valid)
        painter.drawText(3,15,f'{high:.1f}')
        painter.drawText(3,self.height()-4,f'{low:.1f}')
        painter.setPen(QColor('#54cfa5'))
        previous=None
        for i,v in enumerate(self.values):
            if v is None:
                previous=None
                continue
            x=48+(self.width()-58)*i/max(1,len(self.values)-1)
            y=self.height()/2 if high==low else 10+(self.height()-22)*(high-v)/(high-low)
            point=QPointF(x,y)
            if previous is not None:painter.drawLine(previous,point)
            painter.drawPoint(point)
            previous=point


class PerformancePage(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx, self.job, self.request = ctx, None, None
        self.rows = []
        self.open_request=None
        self.account = None
        self.dirty = False
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        layout.addLayout(filters)
        self.controls = []
        for title, options in [
            ('Battle mode', [('Random Battles','random'),('Human Random','random_pvp'),('AI or mixed','ai_or_mixed'),
                             ('Unverified Random','random_unverified'),('Other mode','other_mode'),('Unknown','unknown'),('All modes','all')]),
            ('Vehicle',[('All vehicles',None)]),
            ('Primary',[('All playstyles',None),*[(v['name'],k) for k,v in PROFILES.items()],('Unclassified','unclassified')]),
            ('Period',[('All battles',None),*[(f'Last {i}',i) for i in (10,20,50,100)]]),
            ('Map',[('All maps',None)]),('Nation',[('All nations',None)]),
            ('Class',[('All classes',None)]),('Tier',[('All tiers',None)])]:
            box = QComboBox()
            box.setAccessibleName(title)
            for name, data in options:
                box.addItem(name,data)
            filters.addWidget(box)
            self.controls.append(box)
        self.note = QLabel()
        layout.addWidget(self.note)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.tables = []
        for title, headers in [('Overview',['Metric','Value','Reporting','Denominator']),
                               ('Battles',['Battle','Vehicle','Mode','Playstyle','Quality']),
                               ('Vehicles',['Vehicle','Recorded battles']),
                               ('Playstyles',['Primary','Recorded battles']),
                               ('Trends',['Battle','Rolling 20 damage','Personal index']),
                               ('Assessment',['Metric','Previous','Recent','Change','Raw index','Reporting (prior/recent)','Weighted contribution'])]:
            panel = QWidget()
            inner = QVBoxLayout(panel)
            grid = table(headers)
            inner.addWidget(grid)
            self.tables.append(grid)
            self.tabs.addTab(panel,title)
            if title == 'Trends':
                self.trend=[]
                self.trend_page=QSpinBox()
                self.trend_page.setMinimum(1)
                self.trend_page.setPrefix('Trend page ')
                inner.insertWidget(0,self.trend_page)
                self.trend_page.valueChanged.connect(ctx.guard(self.refresh))
                self.trend_metric=QComboBox()
                self.trend_metric.addItems(['damage','radio','track','stun','blocked','kills','spotted','accuracy','life_fraction','index'])
                self.chart=TrendChart()
                inner.insertWidget(0,self.trend_metric)
                inner.insertWidget(1,self.chart)
                self.trend_metric.currentTextChanged.connect(self.draw_trend)
            if title == 'Battles':
                self.page=QSpinBox()
                self.page.setPrefix('History page ')
                self.page.setMinimum(1)
                inner.insertWidget(0,self.page)
                self.page.valueChanged.connect(self.draw_history)
                self.detail = QPlainTextEdit()
                self.detail.setReadOnly(True)
                inner.addWidget(self.detail)
                grid.itemSelectionChanged.connect(self.show_record)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(ctx.guard(self.refresh))
        self.timer.start()
        for control in self.controls:
            control.currentIndexChanged.connect(ctx.guard(self.changed))
        self.refresh()

    def account_changed(self):
        self.account=None
        self.open_request=None
        self.rows=[]
        self.dirty=False
        if self.job:
            self.drop_job=True
        for grid in self.tables:fill(grid,[])
        self.chart.values=[]
        self.chart.update()
        self.detail.clear()
        self.refresh()

    def changed(self,*_):
        self.dirty=True
        self.refresh()

    def refresh(self,*_):
        if self.job is not None:
            return
        self.request_page=self.trend_page.value()
        self.request = tuple(c.currentData() for c in self.controls)
        self.job = self.ctx.data_task('performance_history','core_data_battle_performance',*self.request,remember=self.account if self.dirty else None,trend_page=self.request_page)
        self.dirty=False
        QTimer.singleShot(100,self.ctx.guard(self.receive))

    def receive(self):
        if not self.job.done():
            QTimer.singleShot(100,self.ctx.guard(self.receive))
            return
        job, self.job = self.job, None
        try:
            result = job.result()
        except (CancelledError,ValueError,RuntimeError):
            result = None
        if getattr(self,'drop_job',False):
            self.drop_job=False
            self.refresh()
            return
        if self.request_page != self.trend_page.value() or self.request != tuple(c.currentData() for c in self.controls):
            self.refresh()
            return
        if not result or result.get('error'):
            self.note.setText((result or {}).get('error','Battle history unavailable'))
            self.rows=[]
            for grid in self.tables:fill(grid,[])
            self.detail.clear()
            self.chart.values=[]
            self.chart.update()
            return
        for idx,key in [(1,'vehicles'),(4,'maps'),(5,'nation'),(6,'vehicle_class'),(7,'tier')]:
            box = self.controls[idx]
            options = result.get(key,[])
            if options != [box.itemData(i) for i in range(1,box.count())]:
                selected = box.currentData()
                box.blockSignals(True)
                while box.count()>1:
                    box.removeItem(box.count()-1)
                for value in options:
                    box.addItem(str(value),value)
                box.setCurrentIndex(max(0,box.findData(selected)))
                box.blockSignals(False)
        if self.account != result['account']:
            self.account = result['account']
            for box,value in zip(self.controls,result.get('saved_filters',['random',None,None,None,None,None,None,None])):
                box.blockSignals(True)
                box.setCurrentIndex(max(0,box.findData(value)))
                box.blockSignals(False)
            if self.request_page != self.trend_page.value() or self.request != tuple(c.currentData() for c in self.controls):
                self.refresh()
                return
        if self.open_request:
            account,vehicle=self.open_request
            self.open_request=None
            if tuple(result.get('account') or ())==tuple(account):
                box=self.controls[1]
                idx=box.findData(vehicle)
                if idx<0:
                    box.addItem(vehicle,vehicle)
                    idx=box.count()-1
                box.setCurrentIndex(idx)
                self.tabs.setCurrentIndex(1)
                if self.request[1]!=vehicle:return
        self.rows = result['rows']
        compare = result['assessment'] or {}
        index = compare.get('index')
        self.note.setText(f"{result.get('maturity','No data')} · {result['count']} recorded battles · Personal index " +
                          (f'{index:.1f}' if index is not None else 'unavailable'))
        fmt = lambda x: '—' if x is None else f'{x:.2f}'
        overview=[(k,fmt(v['value']),v['reporting'],v['denominator']) for k,v in sorted(result['stats'].items())]
        for mode,stats in result.get('mode_stats',{}).items():
            overview.extend((mode+' · '+k,fmt(v['value']),v['reporting'],v['denominator']) for k,v in sorted(stats.items()))
        fill(self.tables[0],overview)
        self.trend_page.blockSignals(True)
        self.trend_page.setMaximum(max(1,(result.get('dated_count',0)+99)//100))
        self.trend_page.blockSignals(False)
        self.page.setMaximum(max(1,(len(self.rows)+199)//200))
        self.draw_history()
        for idx,key in [(2,'vehicle'),(3,'primary')]:
            fill(self.tables[idx],result['groups'].get(key,{}).items())
        self.trend=result.get('trend',[])
        self.draw_trend()
        fill(self.tables[5],[(k,fmt(v['previous']['value']),fmt(v['recent']['value']),fmt(v['difference']),fmt(v['raw']),f"{v['previous']['reporting']}/{v['recent']['reporting']}",fmt(v['contribution']))
                             for k,v in compare.get('components',{}).items()])
        self.show_record()

    def draw_trend(self,*_):
        key=self.trend_metric.currentText()
        values=[r['index'] if key=='index' else r['stats'].get(key,{}).get('value') for r in self.trend]
        self.chart.values=values[::-1]
        self.chart.update()
        self.tables[4].setHorizontalHeaderLabels(['Battle','Rolling 20 '+key,'Personal index'])
        fill(self.tables[4],[(r['battle'],'—' if v is None else f'{v:.2f}','—' if r['index'] is None else f"{r['index']:.2f}") for r,v in zip(self.trend,values)])

    def draw_history(self,*_):
        start=(self.page.value()-1)*200
        grid=self.tables[1]
        selected=grid.item(grid.currentRow(),0)
        selected=selected.text() if selected else None
        grid.setSortingEnabled(False)
        fill(grid,[(r['battle'],r['vehicle'] or '—',r['mode'],r['primary'],r['quality']) for r in self.rows[start:start+200]])
        grid.setSortingEnabled(True)
        for i in range(grid.rowCount()):
            if grid.item(i,0).text()==selected:
                grid.selectRow(i)
                break

    def show_record(self):
        i = self.tables[1].currentRow()
        item=self.tables[1].item(i,0) if i>=0 else None
        start=(self.page.value()-1)*200
        row=next((r for r in self.rows[start:start+200] if item and r['battle']==item.text()),None)
        self.detail.setPlainText(json.dumps(row,indent=2) if row else '')


class PerformanceSummary(QLabel):
    def __init__(self, submit, parent=None):
        super().__init__(parent)
        self.submit = submit
        self.selection = None
        self.job = None
        self.setWordWrap(True)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def select(self, account, vehicle=None, primary=None):
        selection = (tuple(account) if account else None, vehicle, primary)
        if self.selection != selection:
            self.selection = selection
            self.setText('Loading recorded performance…' if account else 'No account selected')
            self.refresh()

    def refresh(self):
        if not self.selection or not self.selection[0] or self.job or not self.isVisible():
            return
        account, vehicle, primary = self.selection
        self.requested = self.selection
        self.job = self.submit(vehicle=vehicle, primary=primary, account_guard=account)
        QTimer.singleShot(100,self.receive)

    def receive(self):
        if not self.job.done():
            QTimer.singleShot(100,self.receive)
            return
        job, self.job = self.job, None
        if self.requested != self.selection:
            self.refresh()
            return
        try:
            result = job.result()
            count = result['count']
            stats = result.get('recent_stats',{})
            win = stats.get('win',{}).get('value')
            index = (result['assessment'] or {}).get('index')
            self.latest_trend=result.get('trend',[])
            self.setText(f'{count} recorded Random battles · ' +
                         (f'{100*win:.1f}% recent wins' if win is not None else 'Win rate unavailable') +
                         (f' · Personal index {index:.1f}' if index is not None else ' · Personal index unavailable') + self.details(result))
        except (CancelledError,RuntimeError,KeyError,TypeError):
            self.setText('Battle performance unavailable')

    def details(self,result):
        compare=result.get('assessment') or {}
        parts=[]
        if compare:
            parts.append(f"{compare['count']} comparable dated battles / 40 required")
            for key,item in compare['components'].items():
                prior,recent=item['previous'],item['recent']
                if recent['value'] is not None:
                    parts.append(f"{key}: {recent['value']:.2f} ({recent['reporting']}/20)")
        for (vehicle,primary),(n,index) in result.get('breakdown',{}).items():
            if len(parts)>=12:break
            parts.append(f"{vehicle} · {primary}: {n} battles" + (f" · {index:.1f}" if index is not None else ""))
        return ('\n'+' | '.join(parts)) if parts else ''
