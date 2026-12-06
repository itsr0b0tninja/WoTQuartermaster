"""Read-only history view. Queries use the shared module worker queue."""
import json
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QTabWidget,QComboBox,QLabel,QPlainTextEdit
from .vehicle_table import table,fill
from src.core.playstyles import PROFILES


class PerformancePage(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx, self.job, self.request = ctx, None, None
        self.rows = []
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
                               ('Assessment',['Metric','Previous','Recent','Raw index'])]:
            panel = QWidget()
            inner = QVBoxLayout(panel)
            grid = table(headers)
            inner.addWidget(grid)
            self.tables.append(grid)
            self.tabs.addTab(panel,title)
            if title == 'Battles':
                self.detail = QPlainTextEdit()
                self.detail.setReadOnly(True)
                inner.addWidget(self.detail)
                grid.itemSelectionChanged.connect(self.show_record)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(ctx.guard(self.refresh))
        self.timer.start()
        for control in self.controls:
            control.currentIndexChanged.connect(ctx.guard(self.refresh))
        self.refresh()

    def refresh(self,*_):
        if self.job is not None:
            return
        self.request = tuple(c.currentData() for c in self.controls)
        self.job = self.ctx.data_task('performance_history','core_data_battle_performance',*self.request)
        QTimer.singleShot(100,self.ctx.guard(self.receive))

    def receive(self):
        if not self.job.done():
            QTimer.singleShot(100,self.ctx.guard(self.receive))
            return
        job, self.job = self.job, None
        result = job.result()
        if self.request != tuple(c.currentData() for c in self.controls):
            self.refresh()
            return
        if not result or result.get('error'):
            self.note.setText('Battle history unavailable')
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
        self.rows = result['rows']
        compare = result['assessment'] or {}
        index = compare.get('index')
        self.note.setText(f"{result.get('maturity','No data')} · {result['count']} recorded battles · Personal index " +
                          (f'{index:.1f}' if index is not None else 'unavailable'))
        fmt = lambda x: '—' if x is None else f'{x:.2f}'
        fill(self.tables[0],[(k,fmt(v['value']),v['reporting'],v['denominator']) for k,v in sorted(result['stats'].items())])
        fill(self.tables[1],[(r['battle'],r['vehicle'],r['mode'],r['primary'],r['quality']) for r in self.rows[:200]])
        for idx,key in [(2,'vehicle'),(3,'primary')]:
            fill(self.tables[idx],result['groups'].get(key,{}).items())
        fill(self.tables[4],[(r['battle'],fmt(r['stats'].get('damage',{}).get('value')),fmt(r['index'])) for r in result.get('trend',[])])
        fill(self.tables[5],[(k,fmt(v['previous']['value']),fmt(v['recent']['value']),fmt(v['raw']))
                             for k,v in compare.get('components',{}).items()])
        self.show_record()

    def show_record(self):
        i = self.tables[1].currentRow()
        self.detail.setPlainText(json.dumps(self.rows[i],indent=2) if 0<=i<len(self.rows) else '')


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
            stats = result['stats']
            win = stats.get('win',{}).get('value')
            index = (result['assessment'] or {}).get('index')
            self.setText(f'{count} recorded Random battles · ' +
                         (f'{100*win:.1f}% wins' if win is not None else 'Win rate unavailable') +
                         (f' · Personal index {index:.1f}' if index is not None else ' · Personal index unavailable'))
        except (RuntimeError,KeyError,TypeError):
            self.setText('Battle performance unavailable')
