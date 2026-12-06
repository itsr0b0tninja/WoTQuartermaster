from __future__ import annotations
from pathlib import Path
import sys
import time
from datetime import datetime
from datetime import date
from queue import Full
from PySide6.QtCore import Qt, QTimer, QByteArray
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QStackedWidget,QButtonGroup,QScrollArea,QFrame,QLineEdit,QCheckBox,QComboBox,QFileDialog,QMessageBox,QPlainTextEdit,QDialog,QDialogButtonBox,QInputDialog,QApplication,QListWidget,QListWidgetItem,QTabWidget)
from ..core.foundation import VERSION,MODES,detect_game,game_candidate,atomic_text
from ..core.database import DataServices
from ..core.backups import Backups,inspect_archive,INTERVAL
from .update_page import UpdatePage
from ..core.connector import Connector, VERSION as CONNECTOR_VERSION
from ..core.modules import Runtime,ModuleStore,Package,EXAMPLE,OFFICIAL,read_limited,ModuleUnavailable

GROUPS=(('',('Overview','General Settings')),('PLAYER',('Garage','Crew','Depot','Research')),('ADVISORS',('Playstyles','Performance','Finance','Progression','Configuration','Tactics')),('BATTLE',('Map atlas','Battle')),('SYSTEM',('Data Manager','Modules','Settings','Updates')))
MILESTONES={'General Settings':'A-v0.1.2 / A-v0.2.x','Garage':'A-v0.3.x','Crew':'A-v0.3.x','Depot':'A-v0.3.x','Research':'A-v0.3.x','Playstyles':'Separate design review','Performance':'A-v0.4.x','Finance':'A-v0.5.x','Progression':'A-v0.6.x','Configuration':'A-v0.7.x','Tactics':'A-v0.8.x','Map atlas':'A-v0.8.x','Battle':'A-v0.8.x','Updates':'A-v0.1.4'}
STYLE='''QWidget {background:#191c20;color:#e2e5e8;font-size:13px;} QFrame#header,QFrame#sidebar {background:#25292d;} QLabel#heading {font-size:20px;font-weight:600;} QLabel#muted {color:#a7afb7;} QPushButton {background:#30363c;border:1px solid #424951;border-radius:4px;padding:6px 10px;} QPushButton:checked {background:#52533e;color:#fff1be;} QPushButton:hover {background:#3e454c;} QPushButton:disabled {color:#767c83;} QLineEdit,QComboBox,QPlainTextEdit {background:#111417;border:1px solid #49515a;border-radius:3px;padding:4px;} QTabWidget::pane {border:1px solid #49515a;background:#191c20;} QTabBar::tab {background:#30363c;color:#e2e5e8;border:1px solid #49515a;padding:8px 15px;margin-right:2px;} QTabBar::tab:selected {background:#46505b;color:#ffffff;border-bottom:3px solid #8bb5de;} QTabBar::tab:hover:!selected {background:#3e454c;color:#ffffff;} QTabBar::tab:disabled {background:#25292d;color:#8e969e;}'''

def label(text, name=None):
    l=QLabel(text); l.setTextFormat(Qt.TextFormat.PlainText); l.setWordWrap(True)
    if name:l.setObjectName(name)
    return l

class Window(QMainWindow,UpdatePage):
    def __init__(self, paths, settings, log, tasks, events, health, runtime=None, update_health_pending=False):
        super().__init__(); self.paths,self.settings,self.log,self.tasks,self.events,self.health=paths,settings,log,tasks,events,health
        self.runtime=runtime if runtime is not None else Runtime(ModuleStore(paths.root),log,tasks,events,allow_third_party=settings.flag('third_party_modules'),safe=settings.flag('safe_modules')).load()
        self.update_health_pending=update_health_pending
        self.owns_runtime=runtime is None; self.data=self.runtime.data or DataServices(paths.root,log); self.runtime.data=self.data; self.db_job=None; self.db_action=""; self.reference_next=0; self.reference_result={}; self.reference_requested=False; self.module_widgets={}; self.module_rows=None
        self.runtime.settings=settings
        self.connector=Connector(paths.root,self.data.player,log,self.data.reconciler); self.connector_job=None;self.connector_installing=False;self.connector_job_install=False;self.connector_install_request=None;self.connector_state={'state':'Checking…'};self.connector_next=0;self.garage_live_account=None
        from .playstyles import PreferenceController
        self.runtime.playstyle_ui=PreferenceController(self.data.playstyles,tasks,events,log)
        self.data.suitability.activity=lambda:self.connector.state
        self.data.battle_performance.defer=lambda:self.connector.state in ("Outside garage","Starting","Waiting for account synchronisation")
        self.backups=Backups(paths.root,self.data.player,log,self.data.catalogue); self.backup_job=None; self.backup_action=''; self.backup_rows=[]; self.backup_scanned=False; self.backup_retry=0; self.backup_next_scan=0; self.backup_error=False; self.restore_prompt_shown=False
        self.setWindowTitle('WoTQuartermaster · '+VERSION); self.resize(1160,760); self.setMinimumSize(720,480); self.setStyleSheet(STYLE)
        # This is a user-launched main window. On Windows, WA_ShowWithoutActivating
        # overrides SW_SHOWMAXIMIZED with SW_SHOWNOACTIVATE in Qt's show_sys().
        # Background refreshes must never raise or activate this window.
        root=QWidget(); self.setCentralWidget(root); layout=QVBoxLayout(root); layout.setContentsMargins(0,0,0,0); layout.setSpacing(0)
        header=QFrame(); header.setObjectName('header'); h=QHBoxLayout(header); h.addWidget(label('WoTQuartermaster','heading')); h.addWidget(label(VERSION,'muted')); h.addStretch(); self.connector_header=label('Connector: checking…','muted'); h.addWidget(self.connector_header); layout.addWidget(header)
        body=QHBoxLayout(); layout.addLayout(body,1); scroll=QScrollArea(); scroll.setWidgetResizable(True); scroll.setFixedWidth(172); sidebar=QFrame(); sidebar.setObjectName('sidebar'); sl=QVBoxLayout(sidebar); self.nav={}; self.pages={}; self.group=QButtonGroup(self); self.group.setExclusive(True)
        self.stack=QStackedWidget(); body.addWidget(scroll); body.addWidget(self.stack,1); scroll.setWidget(sidebar)
        for group,names in GROUPS:
            if group:sl.addWidget(label(group,'muted'))
            for name in names:
                b=QPushButton(name); b.setCheckable(True); self.group.addButton(b); sl.addWidget(b); self.nav[name]=b; b.clicked.connect(lambda _,n=name:self.navigate(n))
                page=QWidget(); pl=QVBoxLayout(page); pl.setContentsMargins(20,16,20,16); pl.addWidget(label(name,'heading')); self.pages[name]=page; self.stack.addWidget(page)
                if name=='Overview': self.overview(pl)
                elif name=='Settings': self.app_settings(pl)
                elif name=='General Settings': self.general_settings(pl)
                elif name=='Data Manager': self.data_manager(pl)
                elif name=='Modules': self.modules_page(pl)
                elif name=='Updates': self.updates_page(pl)
                elif name in self.runtime.pages: pass
                elif name in ('Garage','Crew','Depot','Research','Playstyles'):pl.addWidget(label(name+' module not active — install through Updates or enable it in Modules.','muted'));pl.addStretch()
                else: pl.addWidget(label('Unavailable — planned for '+MILESTONES[name],'muted')); pl.addStretch()
        extensions=[name for name in self.runtime.pages if name not in self.pages]
        if extensions:
            sl.addWidget(label('EXTENSIONS','muted'))
            for name in extensions:
                b=QPushButton(name); b.setCheckable(True); self.group.addButton(b); sl.addWidget(b); self.nav[name]=b; b.clicked.connect(lambda _,n=name:self.navigate(n))
                page=QWidget(); pl=QVBoxLayout(page); pl.addWidget(label(name,'heading')); self.pages[name]=page; self.stack.addWidget(page)
        sl.addStretch(); layout.addWidget(label('ALPHA · Local data only','muted')); self.navigate('Overview'); self.restore_window();self.events.subscribe('crew_open_profile',self.open_crew_profile)
        self.events.subscribe('battle_performance_open_history',self.open_performance_history)
        self.latency=QTimer(self); self.latency.setTimerType(Qt.TimerType.PreciseTimer); self.latency.timeout.connect(health.tick); self.monitor_closed=False
        QTimer.singleShot(0,self,self.start_latency_monitor)
        self.timer=QTimer(self); self.timer.timeout.connect(self.refresh); self.timer.start(2000)
        if not settings.values['game_path']:
            self.detection=tasks.submit('game-detection',lambda cancel:None if cancel.is_set() else detect_game())
        else:self.detection=None
        self.db_start('Load catalogue',self.data.load)
        self.refresh()
        for warning in settings.warnings: self.statusBar().showMessage(warning); log.error('Core','SETTINGS_INVALID',warning)
    def start_latency_monitor(self):
        if not self.monitor_closed:
            self.health.start_monitor(); self.latency.start(100)
    def open_performance_history(self,value):
        if not self.runtime.active('battle_performance') or 'Performance' not in self.runtime.pages:return
        self.navigate('Performance')
        page=self.module_widgets.get('Performance')
        if page:
            page.open_request=value
            page.refresh()

    def open_crew_profile(self,value):
        if not self.runtime.active('crew') or 'Crew' not in self.runtime.pages:return
        if not isinstance(value,(list,tuple)) or len(value)!=2:return
        account,member=value
        if not isinstance(account,(list,tuple)) or len(account)!=2 or type(member) is not int or member<=0:return
        self.navigate('Crew')
        widget=self.module_widgets.get('Crew')
        if widget is not None:
            try:self.runtime.invoke('crew',widget.open_profile,tuple(account),member)
            except RuntimeError:pass
    def navigate(self,name):
        if name in self.runtime.pages:self.ensure_module_page(name)
        self.stack.setCurrentWidget(self.pages[name]); self.nav[name].setChecked(True); self.log.debug('UI','NAVIGATION',name)
        if name=='Data Manager': self.refresh_logs()
        if name=='Modules': self.refresh_modules()
        if name=='Settings':self.checks['follow_vehicle'].setChecked(self.settings.flag('follow_vehicle'))
    def overview(self,l):
        self.account_label=label('No account connected','heading');l.addWidget(self.account_label);self.balance_label=label('Credits —    Free XP —    Gold —    Bonds —','muted');l.addWidget(self.balance_label); l.addWidget(label('Next action: Application setup. Advisor functionality not installed.'))
        from .playstyles import Selector
        from src.core.playstyles import definitions
        self.playstyle_selector=Selector(definitions(),self.runtime.playstyle_ui)
        l.addWidget(self.playstyle_selector)
        from .battle_performance import PerformanceSummary
        self.overview_performance=PerformanceSummary(lambda **kw:self.tasks.submit('overview-battle-performance',
            lambda cancel:self.data.battle_performance.snapshot(cancel=cancel,**kw),priority=35))
        l.addWidget(self.overview_performance)
        perf=QPushButton('Open Battle Performance')
        perf.clicked.connect(lambda:self.navigate('Performance'))
        l.addWidget(perf)
        l.addWidget(label('Application health','heading')); self.health_label=label('Measuring…'); l.addWidget(self.health_label)
        self.module_health=label(self.runtime.summary(),'muted'); l.addWidget(self.module_health)
        self.db_health=label('Database: checking…','muted'); l.addWidget(self.db_health)
        b=QPushButton('Open diagnostics'); b.clicked.connect(lambda:self.navigate('Data Manager')); l.addWidget(b); l.addStretch()
    def modules_page(self,l):
        l.addWidget(label('Local module management · Alpha API 1','muted'))
        l.addWidget(label('Install, enable, disable and remove modules here. Changes take effect at the next launch. Online updates and automatic restart arrive in A-v0.1.4.'))
        self.module_status=label(''); l.addWidget(self.module_status)
        self.module_list=QListWidget(); l.addWidget(self.module_list,1)
        self.module_list.currentItemChanged.connect(lambda *_:self.module_selection())
        self.module_details=QPlainTextEdit(); self.module_details.setReadOnly(True); self.module_details.setMaximumHeight(130); l.addWidget(self.module_details)
        row=QHBoxLayout()
        for title,fn in [('Install from file',self.install_module),('Install example',self.install_example),('Export example',self.export_example)]:
            b=QPushButton(title); b.clicked.connect(fn); row.addWidget(b)
        l.addLayout(row); row=QHBoxLayout(); self.module_enable=QPushButton('Enable / disable'); self.module_enable.clicked.connect(self.toggle_module); row.addWidget(self.module_enable)
        self.module_remove=QPushButton('Remove'); self.module_remove.clicked.connect(self.remove_module); row.addWidget(self.module_remove); l.addLayout(row)
        self.third_party=QCheckBox('Allow third-party modules (full application permissions)'); self.third_party.setChecked(self.settings.flag('third_party_modules')); self.third_party.toggled.connect(self.change_third_party); l.addWidget(self.third_party)
        self.safe_modules=QCheckBox('Start next session with all external modules disabled'); self.safe_modules.setChecked(self.settings.flag('safe_modules')); self.safe_modules.toggled.connect(self.change_safe_modules); l.addWidget(self.safe_modules)
        row=QHBoxLayout(); row.addWidget(label('Selected module logging (30 min)')); self.module_mode=QComboBox(); self.module_mode.addItems(['Inherit',*MODES]); self.module_mode.currentTextChanged.connect(self.change_module_mode); row.addWidget(self.module_mode); l.addLayout(row)
        self.refresh_modules()
    def selected_module(self):
        item=self.module_list.currentItem(); return item.data(Qt.ItemDataRole.UserRole) if item else None
    def refresh_modules(self):
        if not hasattr(self,'module_list'):return
        rt=self.runtime; store=rt.store; desired=store.entries; selected=self.selected_module(); rows=[]
        for mid in sorted(set(rt.snapshot)|set(desired)):
            current=rt.snapshot.get(mid); next_entry=desired.get(mid); state=rt.status.get(mid,'Not loaded')
            pending=' · Pending removal' if next_entry is None else ' · Pending restart' if current!=next_entry else ''
            p=rt.packages.get(mid); title=p.name if p else mid; ver=p.version if p else ''
            rows.append((mid,f'{title} {ver} — {state}{pending}'))
        key=(tuple(rows),store.error)
        if key!=self.module_rows:
            self.module_rows=key; self.module_list.blockSignals(True); self.module_list.clear()
            for mid,text in rows:
                item=QListWidgetItem(text); item.setData(Qt.ItemDataRole.UserRole,mid); self.module_list.addItem(item)
                if mid==selected:self.module_list.setCurrentItem(item)
            if self.module_list.currentItem() is None and rows:self.module_list.setCurrentRow(0)
            self.module_list.blockSignals(False); self.module_selection()
        pending=rt.pending() or rt.allow_third_party!=self.settings.flag('third_party_modules') or rt.safe!=self.settings.flag('safe_modules')
        self.module_status.setText(rt.summary()+(' · Restart required for policy changes' if pending and not rt.pending() else '')+('\n'+store.error if store.error else ''))
        mid=self.selected_module()
        if mid:
            mode=self.log.component_mode('Module:'+mid); override=self.log.module_modes.get('Module:'+mid)
            self.module_mode.blockSignals(True); self.module_mode.setCurrentText(mode if override else 'Inherit'); self.module_mode.blockSignals(False)
    def module_selection(self):
        mid=self.selected_module(); rt=self.runtime; entry=rt.store.entries.get(mid); active=rt.snapshot.get(mid)
        self.module_enable.setEnabled(entry is not None and not rt.store.error); self.module_remove.setEnabled(entry is not None and not rt.store.error); self.module_mode.setEnabled(mid in rt.packages)
        self.module_enable.setText('Disable on restart' if entry and entry['enabled'] else 'Enable on restart')
        details=[]
        for title,e in [('Running snapshot',active),('Next launch',entry)]:
            if not e:details.append(title+': not installed');continue
            try:
                p=rt.packages.get(mid) if title=='Running snapshot' else rt.store.read(mid,e)
                if p is None:raise ValueError('Package unavailable')
                details.append(f'{title}: {p.name} {p.version} · {"Bundled official" if p.digest in OFFICIAL else "Locally approved third-party"} · {"enabled" if e["enabled"] else "disabled"}\nSHA-256: {p.digest}\nDependencies: {p.dependencies or "None"}')
            except Exception as exc:details.append(title+': '+str(exc))
        self.module_details.setPlainText('\n'.join(details) if mid else 'No installed modules. Install the bundled example to test the engine.')
    def module_action(self,fn):
        if self.update_job is not None or self.update_shutdown:self.statusBar().showMessage('Update maintenance in progress',4000);return
        if self.backup_job is not None and self.backup_action=='Backup Everything':
            self.statusBar().showMessage('Full backup in progress; retry module change afterwards',4000);return
        try:
            if fn() is False:return
            self.module_rows=None; self.refresh_modules(); self.statusBar().showMessage('Module changes saved for next launch',4000)
        except Exception as exc:
            self.log.error('Modules','MANAGEMENT_FAILED','Module operation failed',exception=exc); QMessageBox.warning(self,'Module operation failed',str(exc))
    def install_raw(self,raw):
        p=Package.parse(raw); official=p.digest in OFFICIAL
        if not official:
            if not self.settings.flag('third_party_modules'):raise ValueError('Enable third-party modules first.')
            if QMessageBox.question(self,'Approve third-party code',f'{p.name} {p.version}\nSHA-256: {p.digest}\nThis module runs Python with full application permissions. Only install code you trust. Approve these exact bytes?')!=QMessageBox.StandardButton.Yes:return False
        if p.id in self.runtime.store.entries and self.runtime.store.entries[p.id]['sha256']!=p.digest:
            if QMessageBox.question(self,'Replace module',f'Replace {p.id} with version {p.version} at the next launch?')!=QMessageBox.StandardButton.Yes:return False
        self.runtime.store.install(raw,approved_digest=p.digest,allow_third_party=self.settings.flag('third_party_modules'))
        try:self.runtime.store.prune(e['sha256'] for e in self.runtime.snapshot.values())
        except OSError as exc:self.log.error('Modules','PACKAGE_CLEANUP_FAILED','Unreferenced package cleanup failed',exception=exc)
        self.log.normal('Module:'+p.id,'INSTALL_STAGED','Verified local package staged for next launch',component_version=p.version)
    def install_module(self):
        path,_=QFileDialog.getOpenFileName(self,'Install local module','','Quartermaster module (*.qmodule)')
        if path:self.module_action(lambda:self.install_raw(read_limited(Path(path))))
    def install_example(self):self.module_action(lambda:self.install_raw(EXAMPLE))
    def export_example(self):
        path,_=QFileDialog.getSaveFileName(self,'Export example module','example.qmodule','Quartermaster module (*.qmodule)')
        if path:
            try:atomic_text(Path(path),EXAMPLE.decode('utf-8'))
            except OSError as exc:QMessageBox.warning(self,'Export failed',str(exc))
    def toggle_module(self):
        mid=self.selected_module(); store=self.runtime.store
        if mid in store.entries:
            def action():
                enabled=not store.entries[mid]['enabled']; store.enable(mid,enabled)
                p=self.runtime.packages.get(mid); self.log.normal('Module:'+mid,'ENABLE_STAGED' if enabled else 'DISABLE_STAGED','Module state changed for next launch',component_version=p.version if p else None)
            self.module_action(action)
    def remove_module(self):
        mid=self.selected_module(); store=self.runtime.store
        if mid in store.entries and QMessageBox.question(self,'Remove module',f'Remove {mid} on next launch? Player records will not be deleted.')==QMessageBox.StandardButton.Yes:
            def action():
                store.remove(mid); p=self.runtime.packages.get(mid); self.log.normal('Module:'+mid,'REMOVE_STAGED','Module removal staged; player records retained',component_version=p.version if p else None)
            self.module_action(action)
    def change_third_party(self,checked):
        if checked and QMessageBox.question(self,'Third-party code','Allow locally approved modules to run with full application permissions? These modules are not sandboxed.')!=QMessageBox.StandardButton.Yes:
            self.third_party.blockSignals(True); self.third_party.setChecked(False); self.third_party.blockSignals(False); return
        def action():
            self.settings.update(third_party_modules='yes' if checked else 'no'); self.log.normal('Modules','THIRD_PARTY_POLICY',f'Next-launch third-party modules allowed={checked}')
        self.module_action(action)
        self.third_party.blockSignals(True); self.third_party.setChecked(self.settings.flag('third_party_modules')); self.third_party.blockSignals(False)
    def change_safe_modules(self,checked):
        def action():
            self.settings.update(safe_modules='yes' if checked else 'no'); self.log.normal('Modules','SAFE_MODE_POLICY',f'Next-launch safe mode={checked}')
        self.module_action(action)
        self.safe_modules.blockSignals(True); self.safe_modules.setChecked(self.settings.flag('safe_modules')); self.safe_modules.blockSignals(False)
    def change_module_mode(self,mode):
        mid=self.selected_module()
        if mid in self.runtime.packages:self.log.set_component_mode('Module:'+mid,None if mode=='Inherit' else mode)
    def ensure_module_page(self,name):
        rt=self.runtime; mid,_=rt.pages[name]; layout=self.pages[name].layout(); widget=self.module_widgets.get(name)
        if not rt.active(mid):
            if widget is not None:layout.removeWidget(widget); widget.deleteLater(); self.module_widgets.pop(name,None)
            if not getattr(self.pages[name],'unavailable_label',None):
                error=label('Module unavailable — see Modules and diagnostics.','muted'); layout.addWidget(error); self.pages[name].unavailable_label=error
            return
        if widget is None:
            try:
                widget=rt.page(name)
                if not isinstance(widget,QWidget):raise TypeError('Page factory must return QWidget')
                layout.addWidget(widget); self.module_widgets[name]=widget
                if name=='Performance':self.log.normal('Performance','BATTLE_PERFORMANCE_PAGE_READY','Battle Performance page created')
                if name=='Garage':self.log.normal('Garage','GARAGE_PAGE_READY','Garage page created')
                if name=='Crew':self.log.normal('Crew','CREW_PAGE_READY','Crew Roster, Barracks and Perk Reference page created')
                if name=='Depot':self.log.normal('Inventory','INVENTORY_PAGE_READY','Inventory and depot page created')
                if name=='Research':self.log.normal('Research','RESEARCH_PAGE_READY','Research page created')
            except Exception as exc:
                rt.fault(mid,exc); self.ensure_module_page(name)
    def general_settings(self,l):
        l.addWidget(label('Research and progression calculations','heading'))
        self.free_xp_check=QCheckBox('Include Free XP in calculations');self.free_xp_check.setChecked(self.settings.flag('include_free_xp'));l.addWidget(self.free_xp_check)
        l.addWidget(label('Off by default. Only changes calculations; no XP is spent. Shared with future advisor modules.','muted'))
        self.free_xp_check.toggled.connect(self.change_free_xp);l.addStretch()
    def change_free_xp(self,checked):
        try:
            self.settings.update(include_free_xp='yes' if checked else 'no');self.events.emit('settings_changed',None)
        except (OSError,ValueError) as e:
            self.free_xp_check.blockSignals(True);self.free_xp_check.setChecked(self.settings.flag('include_free_xp'));self.free_xp_check.blockSignals(False);self.log.error('Core','SETTINGS_SAVE_FAILED','Could not save Free XP setting',exception=e);QMessageBox.warning(self,'Settings not saved',str(e))
    def app_settings(self,l):
        l.addWidget(label('World of Tanks installation (optional)')); row=QHBoxLayout(); self.game=QLineEdit(self.settings.values['game_path']); row.addWidget(self.game); browse=QPushButton('Browse…'); row.addWidget(browse); browse.clicked.connect(self.browse); l.addLayout(row)
        self.checks={}
        for key,title,available in [('remember_window','Remember window size and position',True),('always_on_top','Always on top',True),('auto_switch','Follow game state (A-v0.2.x)',False),('follow_vehicle','Follow selected vehicle',True),('update_checks','Automatically check for updates (hourly)',True)]:
            c=QCheckBox(title); c.setChecked(self.settings.flag(key)); c.setEnabled(available); self.checks[key]=c; l.addWidget(c)
        l.addWidget(label('Logging mode')); self.mode=QComboBox(); self.mode.addItems(MODES); self.mode.setCurrentText(self.log.mode); self.mode.currentTextChanged.connect(self.change_mode); l.addWidget(self.mode)
        save=QPushButton('Save application settings'); save.clicked.connect(self.save_settings); l.addWidget(save); l.addStretch()
    def browse(self):
        p=QFileDialog.getExistingDirectory(self,'Select World of Tanks installation',self.game.text());
        if p:self.game.setText(p)
    def change_mode(self,mode):
        try:
            if mode!='Trace': self.settings.update(log_mode=mode)
            self.log.set_mode(mode); self.statusBar().showMessage('Logging mode: '+mode,3000)
        except (OSError,ValueError) as e:self.log.error('Core','SETTINGS_SAVE_FAILED','Could not save log mode',exception=e); QMessageBox.warning(self,'Settings not saved',str(e))
    def save_settings(self):
        p=self.game.text().strip()
        if p and game_candidate(p) is None: QMessageBox.warning(self,'Game folder','Select a folder containing WorldOfTanks.exe and version.xml, or leave empty.'); return
        try:
            self.settings.update(game_path=p,**{k:'yes' if v.isChecked() else 'no' for k,v in self.checks.items() if v.isEnabled()}); self.log.normal('Core','SETTINGS_SAVED','Application settings saved'); self.events.emit('settings_changed',None); self.apply_topmost(); self.statusBar().showMessage('Settings saved',3000)
        except (OSError,ValueError) as e:self.log.error('Core','SETTINGS_SAVE_FAILED','Settings not saved',exception=e); QMessageBox.warning(self,'Settings not saved',str(e))
    def data_manager(self,l):
        tabs=QTabWidget(); self.data_tabs=tabs; l.addWidget(tabs,1)
        databases=QWidget(); dl=QVBoxLayout(databases); tabs.addTab(databases,'Databases')
        backups=QWidget(); self.backup_page(QVBoxLayout(backups)); tabs.addTab(backups,'Backups')
        diagnostics=QWidget(); self.diagnostics(QVBoxLayout(diagnostics)); tabs.addTab(diagnostics,'Diagnostics')
        connector=QWidget(); self.connector_page(QVBoxLayout(connector)); tabs.addTab(connector,'Connector')
        dl.addWidget(label('Game reference database','heading'))
        self.catalogue_label=label('No reference pack installed');dl.addWidget(self.catalogue_label)
        row=QHBoxLayout();self.db_buttons=[]
        for title,fn in [('Import QMPACK',self.import_pack),('Validate',lambda:self.db_start('Validate catalogue',self.data.verify)),('Details',self.pack_details)]:
            b=QPushButton(title);b.clicked.connect(fn);row.addWidget(b);self.db_buttons.append(b)
        dl.addLayout(row)
        dl.addWidget(label('Reference maintenance','heading'))
        self.reference_label=label('Automatic file checks when World of Tanks is closed.');dl.addWidget(self.reference_label)
        self.reconciliation_label=label('Reconciliation: waiting for file comparison');dl.addWidget(self.reconciliation_label)
        self.reference_auto=QCheckBox('Automatically check for game data changes');self.reference_auto.setChecked(self.settings.flag('reference_auto'));self.reference_auto.toggled.connect(self.reference_toggle);dl.addWidget(self.reference_auto)
        rr=QHBoxLayout();self.reference_button=QPushButton('Check for database changes');self.reference_button.clicked.connect(self.reference_request);rr.addWidget(self.reference_button)
        self.reference_history=QPushButton('View maintenance history');self.reference_history.clicked.connect(self.show_reference_history);rr.addWidget(self.reference_history);dl.addLayout(rr)
        dl.addWidget(label('Persistent player database','heading'));self.player_label=label('Checking…');dl.addWidget(self.player_label)
        b=QPushButton('Check database integrity');b.clicked.connect(lambda:self.db_start('Check player database',self.data.check_player));dl.addWidget(b);self.db_buttons.append(b)
        self.db_status=label('Local files only. Connector collection uses the current account.','muted');dl.addWidget(self.db_status);dl.addStretch()
    def reference_toggle(self,enabled):
        try:self.settings.update(reference_auto='yes' if enabled else 'no')
        except (OSError,ValueError):
            self.reference_auto.blockSignals(True);self.reference_auto.setChecked(self.settings.flag('reference_auto'));self.reference_auto.blockSignals(False);return
        self.reference_next=0
        if not enabled and self.db_action=='Reference maintenance' and self.db_job is not None:self.tasks.cancel('database-operation')
    def reference_request(self):
        self.reference_requested=True;self.reference_next=0;self.refresh_reference()
    def show_reference_history(self):
        rows=self.reference_result.get('history',[])
        msg='\n'.join(datetime.fromtimestamp(r['time']).strftime('%Y-%m-%d %H:%M')+' | '+r['status']+' | Changed '+str(r.get('changed',0))+' | Pending '+str(r.get('pending',0)) for r in rows if isinstance(r,dict) and isinstance(r.get('time'),(float,int)) and isinstance(r.get('status'),str))
        QMessageBox.information(self,'Reference maintenance history',msg or 'No completed maintenance checks in the current history.')
    def refresh_reference(self):
        busy=self.update_health_pending or self.db_job is not None or self.backup_job is not None or self.update_job is not None or self.update_shutdown or self.connector_installing or self.backups.pending.exists()
        self.reference_button.setEnabled(not busy and self.data.catalogue.pack is not None)
        self.reference_history.setEnabled(bool(self.reference_result.get('history')))
        rec=self.data.reconciler.status()
        status=rec['status']
        if rec.get('waiting'):
            connected=self.connector_state.get('state','').startswith('Connected')
            try:installed=self.connector.metadata();current_connector=bool(installed and installed.get('version')==CONNECTOR_VERSION)
            except Exception:current_connector=False
            status=('Close World of Tanks and install Connector '+CONNECTOR_VERSION+' in Data Manager > Connector') if not current_connector else 'Collecting missing game information' if connected else 'Open World of Tanks and enter the garage'
        msg='Database maintenance: '+status
        if 'files' in rec:
            msg+=f"\nFile changes processed: {rec['files']} files | {rec.get('changed_fields',0)} changed values"
            total=rec['requests'];done=total-rec['waiting']
            if total:msg+=f"\nGame information: {done} of {total} requests finished ({rec['observed']} successful, {rec['review']} incomplete)"
            if rec.get('waiting'):
                msg+='\nInstall the bundled Connector before resuming.' if not current_connector else '\nKeep Quartermaster open. Collection pauses during battles.' if connected else '\nAction required: enter the garage with Quartermaster open.'
            elif rec.get('review') or rec.get('pending_members'):
                msg+='\nNo more requests running. Some required information could not be updated. See Debug log.'
            elif rec['status']=='Database up to date':msg+='\nNo action required.'
        if rec.get('errors'):msg+='\n'+ '\n'.join(rec['errors'])
        self.reconciliation_label.setText(msg)
        if self.db_action=='Reference maintenance' and self.db_job is not None:
            self.reference_label.setText(self.data.reference.last.get('status','Checking game files'))
        if busy or self.data.catalogue.pack is None:return
        game=self.settings.values['game_path']
        if not game:
            self.reference_label.setText('Select the World of Tanks folder in Settings to enable reference checks.');return
        if not self.reference_requested and (not self.settings.flag('reference_auto') or time.monotonic()<self.reference_next):return
        retry=self.reference_requested;self.reference_requested=False;self.reference_next=time.monotonic()+120
        self.db_start('Reference maintenance',lambda cancel:self.data.check_reference(game,cancel,current=lambda:self.settings.values['game_path']==game,retry=retry))
    def connector_page(self,l):
        l.addWidget(label('Read-only Connector '+CONNECTOR_VERSION,'heading'))
        l.addWidget(label('Set and save the World of Tanks folder in Settings. Select your actual account region. Close the game before installing or updating the Connector.'))
        self.connector_region=QComboBox();self.connector_region.addItems(['Choose region','eu','na','asia']);l.addWidget(self.connector_region)
        try:
            m=self.connector.metadata()
            if m:self.connector_region.setCurrentText(m['region'])
        except Exception:pass
        self.connector_button=QPushButton('Install / repair Connector');self.connector_button.clicked.connect(self.install_connector);l.addWidget(self.connector_button)
        self.connector_label=label('Checking…');l.addWidget(self.connector_label)
        self.connector_coverage=label('Account sections: waiting for connection','muted');l.addWidget(self.connector_coverage)
        self.battle_summary_label=label('Battle collection: waiting for account','muted');l.addWidget(self.battle_summary_label)
        l.addStretch()
    def connector_maintenance_busy(self):
        return self.update_job is not None or self.update_shutdown or self.backup_job is not None or self.backups.pending.exists()
    def install_connector(self):
        if self.connector_installing or self.connector_maintenance_busy():
            self.statusBar().showMessage('Maintenance in progress; retry shortly.',3000);return
        game=self.settings.values['game_path'];region=self.connector_region.currentText()
        if region=='Choose region' or not game:QMessageBox.warning(self,'Connector','Save a valid game folder and select the correct region first.');return
        # Reserve the manual request before opening the nested Qt event loop.
        # A routine poll may finish during confirmation, but cannot be mistaken for an install.
        self.connector_installing=True
        self.connector_button.setEnabled(False)
        if QMessageBox.question(self,'Install read-only Connector','Install into the current game patch? Existing Connector/config files will be backed up. World of Tanks must be closed.')!=QMessageBox.StandardButton.Yes:
            self.connector_installing=False;self.connector_button.setEnabled(not self.connector_maintenance_busy());return
        self.connector_install_request=(game,region)
        self.start_connector_install()
    def start_connector_install(self):
        if self.connector_install_request is None or self.connector_job is not None:return
        game,region=self.connector_install_request
        self.connector_install_request=None
        if self.connector_maintenance_busy():
            self.connector_installing=False
            self.statusBar().showMessage('Maintenance in progress; retry installation.',3000);return
        try:
            self.connector_job=self.tasks.submit('connector-operation',lambda cancel:self.connector.install(game,region,cancel))
            self.connector_job_install=True
            self.connector_label.setText('Installing…')
        except (RuntimeError,Full):
            self.connector_installing=False;self.connector_label.setText('Task unavailable; retry later.')
    def refresh_connector(self):
        if self.connector_job is not None and self.connector_job.done():
            job=self.connector_job;installing=self.connector_job_install
            self.connector_job=None;self.connector_job_install=False;self.connector_next=time.monotonic()+5
            try:
                result=job.result()
                if installing:
                    self.connector_state={'state':'Installed — start World of Tanks'}
                    self.statusBar().showMessage('Connector installed. Start World of Tanks and enter the garage.',10000)
                else:
                    self.connector_state=result
            except Exception as exc:
                self.connector_state={'state':'Installation failed — '+str(exc) if installing else 'Connector task failed'}
                if installing:QMessageBox.warning(self,'Connector installation failed',str(exc))
            finally:
                if installing:self.connector_installing=False
        self.start_connector_install()
        s=self.connector_state;state=s['state'];live_account=(s['region'],s['account']) if 'region' in s and 'account' in s else None
        if live_account!=self.garage_live_account:
            self.garage_live_account=live_account;self.events.emit('core_account_changed',live_account)
        self.connector_header.setText('Connector: '+state)
        self.connector_label.setText(('Installing…' if self.connector_job_install else ('Waiting for connection check…' if self.connector_install_request is not None else state))+('\nRegion: '+s['region'].upper()+'\nGarage vehicles: '+str(s['garage_count'] if s['garage_count'] is not None else 'Unavailable') if 'region' in s else ''))
        coverage=s.get('coverage',{})
        summary='Account sections: '+str(sum(v=='ok' for v in coverage.values()))+'/'+str(len(coverage))+' complete' if coverage else 'Account sections: waiting for connection'
        if coverage:summary+='\n'+'\n'.join(name.replace('_',' ').title()+': '+status for name,status in coverage.items())
        issues=s.get('issues',[])
        if issues:summary+='\n\nMissing fields (see Debug log for details):\n'+'\n'.join(issues[:6])
        optional=s.get('optional_inventory',{})
        if 'LOOT_BOX' in optional:summary+='\nOptional loot-box inventory: '+optional['LOOT_BOX']
        if 'PERSONAL_RESERVE' in optional:summary+='\nPersonal reserve inventory: '+optional['PERSONAL_RESERVE']
        self.connector_coverage.setText(summary)
        b=s.get('battle_summary',{})
        msg='Battle collection: waiting for account'
        if b:
            msg='Battle history: '+str(b.get('total','Unavailable'))+' saved for this account'
            if 'modes' in b:msg+='\n'+('; '.join(k+': '+str(v) for k,v in sorted(b['modes'].items())) or 'No battles recorded')
            if b.get('qualities'):msg+='\nRecord quality: '+', '.join(f'{key} {count}' for key,count in sorted(b['qualities'].items()))
            if b.get('recent'):msg+='\nLatest personal fields: '+(', '.join(b['recent'][0].get('fields',[])) or 'Unavailable')
            if 'awaiting' in b:msg+='\nAwaiting results: '+str(b['awaiting'])+' | Queued: '+str(b['queued'])+' | Quarantined: '+str(b['quarantined'])
            h=b.get('hook_health') or {}
            if h:msg+='\nHooks: '+(', '.join(h.get('hooks',[])) or 'Unavailable')+' | Capture errors: '+str(h.get('errors',0))
            if h.get('recovery'):
                rec=h['recovery'];msg+='\nRecovery: '+str(rec['requests'])+' requested | '+str(rec['success'])+' recovered | last: '+str(rec['last'] or '—')
            if b.get('problem'):msg+='\nBattle collection issue: '+b['problem']
            for row in b.get('recent',[]):
                msg+='\n'+row['mode']+' | Credits: '+str(row['credits'] if row['credits'] is not None else '—')+' | XP: '+str(row['xp'] if row['xp'] is not None else '—')+' | '+row['quality']+' | '+str(row['revisions'])+' revision(s)'
        if 'modes' in b:
            msg+='\nCombined Random Battles: '+str(sum(b['modes'].get(k,0) for k in ('random_pvp','ai_or_mixed')))
        self.battle_summary_label.setText(msg)
        self.account_label.setText('Account connected ('+s['region'].upper()+')' if 'region' in s else 'No live account connected')
        balances=s.get('balances',{})
        self.balance_label.setText('    '.join(title+': '+(f'{balances[k]:,}' if balances.get(k) is not None else '—') for k,title in [('credits','Credits'),('free_xp','Free XP'),('gold','Gold'),('bonds','Bonds')]))
        busy=self.connector_maintenance_busy() or self.connector_installing
        if not busy and self.connector_job is None and time.monotonic()>=self.connector_next:
            game=self.settings.values['game_path']
            if not self.connector.meta.exists():
                self.connector_state={'state':'Not installed'};self.connector_next=time.monotonic()+5
            else:
                def poll(cancel):
                    result=self.connector.poll(game,cancel)
                    if 'region' in result:self.data.player_summary=self.data.player.status()
                    return result
                try:self.connector_job=self.tasks.submit('connector-operation',poll,priority=15)
                except (RuntimeError,Full):pass
        self.connector_button.setEnabled(not busy)
    def db_start(self,title,fn):
        if self.update_job is not None or self.update_shutdown:return
        if self.db_job is not None:return
        if self.backup_job is not None and self.backup_action=='Backup Everything':self.db_status.setText('Full backup in progress; retry later.');return
        try:
            self.db_action=title;self.db_job=self.tasks.submit('database-operation',fn,priority=20);self.db_status.setText(title+'…')
            for b in self.db_buttons:b.setEnabled(False)
        except (RuntimeError,Full) as e:self.db_status.setText('Database task unavailable; retry later.')
    def import_pack(self):
        path,_=QFileDialog.getOpenFileName(self,'Select private QMPACK','','QMPACK (*.qmpack *.bin);;All files (*)')
        if path:self.db_start('Import QMPACK',lambda cancel:self.data.install(path,cancel))
    def pack_details(self):
        info=self.data.catalogue.status()
        QMessageBox.information(self,'Catalogue details','No catalogue installed' if info is None else '\n'.join(f'{k}: {v}' for k,v in info.items())+'\nSHA-256: '+str(self.data.catalogue.sha))
    def refresh_database(self):
        if self.db_job is not None and self.db_job.done():
            try:
                result=self.db_job.result()
                if isinstance(result,dict) and result.get('kind')=='reference-maintenance':
                    if 'history' not in result and 'history' in self.reference_result:result['history']=self.reference_result['history']
                    self.reference_result=result;msg=result['status']
                    if 'reconciliation' in result and 'files' in result['reconciliation']:msg='File comparison complete; saved definitions applied'
                    if 'game_patch' in result:msg+='\nInstalled patch: '+result['game_patch']+' | Definitions observed: '+str(result['observed'])+' | Changed source files: '+str(result['pending'])
                    if result.get('affected'):msg+='\nAffected: '+', '.join(result['affected'])
                    self.reference_label.setText(msg);self.db_status.setText(msg)
                    if msg.startswith('Deferred'):self.reference_next=time.monotonic()+30
                    elif msg.startswith('Check incomplete'):self.reference_next=time.monotonic()+900
                else:self.db_status.setText(self.db_action+(' failed; original files preserved.' if isinstance(result,dict) and result.get('status','').startswith('Unavailable') else ' complete.'))
                if self.db_action=='Import QMPACK':self.reference_next=0;self.reference_result={}
            except Exception:self.db_status.setText(self.db_action+' failed. Existing files preserved; see diagnostics.')
            self.db_job=None
        for i,b in enumerate(self.db_buttons):b.setEnabled(self.db_job is None and (i not in (1,2) or self.data.catalogue.pack is not None))
        p=self.data.player_summary; c=self.data.catalogue.pack
        info=c.info() if c else None
        self.catalogue_label.setText(('Revision '+str(info['revision'])+' · '+f"{info['sections']} sections · {info['indices']} retrieval indexes\n{info['rows']:,} source rows · {info['rules']} protected reference records\nLocal integrity validated at import; game compatibility not checked") if info else ('Catalogue unavailable; files preserved' if self.data.catalogue.error else 'No reference pack installed'))
        self.player_label.setText(f"{p['status']} · Schema {p['schema'] if p['schema'] is not None else '—'}\nStored accounts: {p['accounts'] if p['accounts'] is not None else '—'} · Recorded battles: {p['battles'] if p['battles'] is not None else '—'}\nAccount data collected locally by Connector.")
        self.db_health.setText('Player database: '+p['status']+'\nCatalogue: '+(info['quality'] if info else 'Unavailable')+ '\nConnector: '+self.connector_state['state']+'\nBackups: '+self.backup_health())
    def backup_page(self,l):
        l.addWidget(label('Local backups · automatic every 24 hours · retain latest three verified','muted'))
        self.backup_label=label('Checking backup status…');l.addWidget(self.backup_label)
        self.backup_message=label('Manual and full backups are retained until you delete them.','muted');l.addWidget(self.backup_message)
        row=QHBoxLayout();self.backup_buttons=[]
        for title,fn in [('Backup Now',lambda:self.backup_create('manual')),('Backup Everything',lambda:self.backup_create('full')),('Import Backup',self.backup_import),('Refresh',self.backup_refresh)]:
            b=QPushButton(title);b.clicked.connect(fn);row.addWidget(b);self.backup_buttons.append(b)
        l.addLayout(row);self.backup_list=QListWidget();l.addWidget(self.backup_list,1)
        self.backup_details=QPlainTextEdit();self.backup_details.setReadOnly(True);self.backup_details.setMaximumHeight(120);l.addWidget(self.backup_details)
        self.backup_list.currentItemChanged.connect(lambda *_:self.backup_selection())
        row=QHBoxLayout();self.backup_selected_buttons=[]
        for title,fn in [('Details',self.backup_selection),('Verify',self.backup_verify),('Restore',self.backup_restore),('Delete',self.backup_delete)]:
            b=QPushButton(title);b.clicked.connect(fn);row.addWidget(b);self.backup_selected_buttons.append(b)
        b=QPushButton('Open Folder');b.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.backups.folder))));row.addWidget(b);l.addLayout(row)
        self.restore_controls=QWidget();rr=QHBoxLayout(self.restore_controls);rr.setContentsMargins(0,0,0,0)
        rr.addWidget(label('Restore pending — close and reopen to apply.','muted'))
        b=QPushButton('Close Quartermaster');b.clicked.connect(self.close);rr.addWidget(b)
        self.cancel_restore_button=QPushButton('Cancel pending restore');self.cancel_restore_button.clicked.connect(self.cancel_pending_restore);rr.addWidget(self.cancel_restore_button);l.addWidget(self.restore_controls);self.restore_controls.hide()
    def backup_selected(self):
        item=self.backup_list.currentItem()
        return next((r for r in self.backup_rows if item and r['path']==item.data(Qt.ItemDataRole.UserRole)),None)
    def backup_selection(self):
        r=self.backup_selected()
        self.backup_details.setPlainText('\n'.join(f'{k}: {v}' for k,v in r.items() if k!='path') if r else 'Select an archive to inspect its details.')
    def backup_health(self):
        if self.backups.pending.exists():return 'Restore staged — restart required'
        if self.backup_job is not None:return self.backup_action+'…'
        if self.backup_error:return 'Last operation failed — see diagnostics'
        if not self.backup_scanned:return 'Checking'
        latest=self.backups.latest(self.backup_rows)
        if not latest:return 'No verified backup'
        return ('Overdue' if self.backups.due(self.backup_rows) else 'Protected')+' · '+datetime.fromtimestamp(latest).strftime('%Y-%m-%d %H:%M')
    def backup_start(self,title,fn):
        if self.update_job is not None or self.update_shutdown or self.connector_installing:return
        if self.backup_job is not None:return
        try:
            self.backup_action=title
            self.backup_job=self.tasks.submit('backup-operation',fn,priority=30)
            self.backup_message.setText(title+'…')
        except (RuntimeError,Full):self.backup_message.setText('Backup task unavailable; retry later.')
    def backup_create(self,kind):
        if self.backups.pending.exists():return
        if kind=='full' and self.db_job is not None:
            self.backup_message.setText('Wait for the catalogue operation to finish.');return
        def work(cancel):
            self.backups.create(kind,cancel);return self.backups.inventory(cancel)
        self.backup_start('Backup Everything' if kind=='full' else 'Backup Now',work)
    def backup_refresh(self):
        self.backup_start('Check backups',self.backups.inventory)
    def backup_import(self):
        path,_=QFileDialog.getOpenFileName(self,'Import backup','','Backup archives (*.zip)')
        if path:
            def work(cancel):
                self.backups.import_file(path,cancel);return self.backups.inventory(cancel)
            self.backup_start('Import backup',work)
    def backup_verify(self):
        r=self.backup_selected()
        if r:
            def work(cancel):
                inspect_archive(self.backups.local(r['path']),cancel);return self.backups.inventory(cancel)
            self.backup_start('Verify backup',work)
    def backup_delete(self):
        r=self.backup_selected()
        if r and QMessageBox.question(self,'Delete backup','Permanently delete the selected local archive?')==QMessageBox.StandardButton.Yes:
            def work(cancel):
                self.backups.delete(r['path']);return self.backups.inventory(cancel)
            self.backup_start('Delete backup',work)
    def backup_restore(self):
        r=self.backup_selected()
        if not r or r['status']!='Verified' or r['kind']=='recovery' or self.backups.pending.exists():return
        scope='all included portable data, modules, catalogue and settings' if r['kind']=='full' else 'player records, pending data and settings'
        if QMessageBox.question(self,'Stage restore','Restore '+scope+' from this archive on next launch?\nProgress recorded after the backup may be lost. A separate recovery archive will be kept. Full restore starts with external modules disabled. Close and reopen after staging completes.')!=QMessageBox.StandardButton.Yes:return
        def work(cancel):
            self.backups.stage_restore(r['path'],cancel);return self.backups.inventory(cancel)
        self.restore_prompt_shown=False
        self.backup_start('Stage restore',work)
    def cancel_pending_restore(self):
        if self.backup_job is not None:return
        if QMessageBox.question(self,'Cancel pending restore','Cancel this staged restoration? Existing data will not be changed.')!=QMessageBox.StandardButton.Yes:return
        def work(cancel):
            self.backups.cancel_restore();return self.backups.inventory(cancel)
        self.backup_start('Cancel pending restore',work)
    def show_restart_prompt(self):
        if not self.backups.pending.exists() or not self.isVisible():return
        box=QMessageBox(self);box.setIcon(QMessageBox.Icon.Information);box.setWindowTitle('Restart required to restore backup')
        box.setText('Backup verified. Restoration is ready, but has NOT been applied.')
        box.setInformativeText('Close Quartermaster and open it again to restore the backup. Keep all application and backup files in place.')
        close=box.addButton('Close Quartermaster now',QMessageBox.ButtonRole.AcceptRole)
        later=box.addButton('Restart later',QMessageBox.ButtonRole.RejectRole);box.setDefaultButton(close);box.setEscapeButton(later);box.exec()
        if box.clickedButton()==close:self.close()
    def notify_restore_result(self,status):
        self.navigate('Data Manager');self.data_tabs.setCurrentIndex(1)
        if status=='restored':
            self.backup_message.setText('Restoration completed and verified. A recovery archive was retained.')
            QMessageBox.information(self,'Restoration complete','Your backup was restored and verified. A pre-restore recovery archive has been retained.')
        else:
            msg='Restoration was not completed. Original files were recovered or were not changed. Recovery files are retained. See backups/restore-startup.log.'
            self.backup_message.setText(msg);QMessageBox.warning(self,'Restoration not completed',msg)
    def refresh_backups(self):
        if self.backup_job is not None and self.backup_job.done():
            try:
                rows=self.backup_job.result();self.backup_rows=rows;self.backup_scanned=True;self.backup_error=False
                selected=self.backup_selected();self.backup_list.clear()
                for r in rows:
                    stamp=datetime.fromtimestamp(r['created']).strftime('%Y-%m-%d %H:%M:%S') if r['created'] else 'Unknown date'
                    item=QListWidgetItem(f"{stamp} · {r['kind'].title()} · {r['size']:,} bytes · {r['status']}");item.setData(Qt.ItemDataRole.UserRole,r['path']);self.backup_list.addItem(item)
                    if selected and selected['path']==r['path']:self.backup_list.setCurrentItem(item)
                if self.backup_list.currentRow()<0 and rows:self.backup_list.setCurrentRow(0)
                self.backup_message.setText('Restore staged. Close and reopen Quartermaster to apply.' if self.backups.pending.exists() else self.backup_action+' complete.')
            except Exception:
                self.backup_error=True;self.backup_message.setText(self.backup_action+' failed; existing backups preserved. See diagnostics.')
                self.backup_retry=time.monotonic()+60
                # A failed first attempt must not hang startup or smoke tests.
                self.backup_scanned=True
            completed=self.backup_action;self.backup_job=None;self.backup_next_scan=time.monotonic()+60
            if completed=='Stage restore' and self.backups.pending.exists() and not self.restore_prompt_shown:
                self.restore_prompt_shown=True;QTimer.singleShot(0,self.show_restart_prompt)
        if self.backup_job is None and not self.backups.pending.exists() and time.monotonic()>=self.backup_retry and self.db_job is None and (not self.backup_scanned or (time.monotonic()>=self.backup_next_scan and self.backups.due(self.backup_rows))):
            self.backup_start('Automatic backup',self.backups.maintain)
        r=self.backup_selected();busy=self.backup_job is not None;pending=self.backups.pending.exists()
        self.restore_controls.setVisible(pending);self.cancel_restore_button.setEnabled(not busy)
        for b in self.backup_buttons:b.setEnabled(not busy and not pending)
        for i,b in enumerate(self.backup_selected_buttons):b.setEnabled(not busy and r is not None and not pending and (i!=2 or (r['status']=='Verified' and r['kind']!='recovery')))
        auto=sum(r['status']=='Verified' and r['group']=='automatic' for r in self.backup_rows)
        size=sum(r['size'] for r in self.backup_rows)
        self.backup_label.setText(self.backup_health()+f'\nAutomatic: {auto}/3 · Storage: {size/1024**2:.2f} MiB')
    def diagnostics(self,l):
        l.addWidget(label('Diagnostics · local log viewer','muted'))
        self.history_job=None; self.clear_job=None; self.historical=False; self.history_records=[]; self.rendered_logs=None
        row=QHBoxLayout(); self.filter=QComboBox(); self.filter.addItems(['All',*MODES]); row.addWidget(self.filter)
        self.search=QLineEdit(); self.search.setPlaceholderText('Search event or message…'); row.addWidget(self.search)
        self.pause=QCheckBox('Pause live view'); row.addWidget(self.pause); l.addLayout(row)
        filters=QHBoxLayout()
        self.component=QLineEdit(); self.component.setPlaceholderText('Component (exact)'); filters.addWidget(self.component)
        self.session_filter=QLineEdit(); self.session_filter.setPlaceholderText('Session ID prefix'); filters.addWidget(self.session_filter)
        self.date_start=QLineEdit(); self.date_start.setPlaceholderText('From YYYY-MM-DD'); filters.addWidget(self.date_start)
        self.date_end=QLineEdit(); self.date_end.setPlaceholderText('To YYYY-MM-DD'); filters.addWidget(self.date_end); l.addLayout(filters)
        row=QHBoxLayout(); self.history_button=QPushButton('Search retained logs'); self.history_button.clicked.connect(self.search_history); row.addWidget(self.history_button)
        live=QPushButton('Return to live'); live.clicked.connect(self.live_logs); row.addWidget(live)
        self.clear_button=QPushButton('Clear routine logs'); self.clear_button.clicked.connect(self.clear_logs); row.addWidget(self.clear_button); l.addLayout(row)
        self.log_status=label('Current session · latest 1,000 matching entries','muted'); l.addWidget(self.log_status)
        self.view=QPlainTextEdit(); self.view.setReadOnly(True); self.view.setMaximumBlockCount(4000); l.addWidget(self.view,1)
        row=QHBoxLayout()
        for title,fn in [('Record Problem',self.problem),('Export Diagnostic Report',self.export),('Open log folder',lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.log.root)))),('Refresh',lambda:self.refresh_logs(force=True))]:
            b=QPushButton(title); b.clicked.connect(fn); row.addWidget(b)
        l.addLayout(row)
    def log_filters(self):
        start,end=self.date_start.text().strip(),self.date_end.text().strip()
        try:
            if start: start=date.fromisoformat(start).isoformat()
            if end: end=date.fromisoformat(end).isoformat()
            if start and end and start>end:raise ValueError('Invalid range')
        except ValueError: raise ValueError('Enter a valid UTC date range (YYYY-MM-DD).')
        return dict(level=self.filter.currentText(),component=self.component.text().strip(),session=self.session_filter.text().strip(),start=start,end=end,query=self.search.text().strip())
    def search_history(self):
        if self.history_job is not None or self.clear_job is not None:return
        try:
            filters=self.log_filters()
            self.history_job=self.tasks.submit('log-history',lambda cancel:self.log.read_history(cancel=cancel,**filters),priority=20)
            self.historical=True; self.history_button.setEnabled(False); self.clear_button.setEnabled(False); self.log_status.setText('Searching retained logs…')
        except (ValueError,RuntimeError,Full) as e:self.log_status.setText(str(e))
    def live_logs(self):
        if self.history_job is not None:self.tasks.cancel('log-history')
        self.historical=False; self.history_records=[]; self.rendered_logs=None; self.refresh_logs(force=True)
    def clear_logs(self):
        if self.history_job is not None or self.clear_job is not None:return
        if QMessageBox.question(self,'Clear routine logs','Delete the active and archived routine logs? Crash reports, exported reports and other application data will be retained.')!=QMessageBox.StandardButton.Yes:return
        try:
            self.clear_job=self.log.clear_routine(); self.clear_button.setEnabled(False); self.history_button.setEnabled(False); self.log_status.setText('Clearing routine logs…')
        except (RuntimeError,Full) as e:QMessageBox.warning(self,'Clear unavailable',str(e) or 'Logging queue busy; retry later.')
    def poll_log_jobs(self):
        if self.history_job is not None and self.history_job.done():
            try:
                records=self.history_job.result()
                if self.historical:self.history_records=records; self.refresh_logs(force=True)
            except Exception as e:
                if self.historical:self.log_status.setText('History search failed; see Debug log.'); self.log.error('UI','LOG_HISTORY_FAILED','History search failed',exception=e)
            self.history_job=None; self.history_button.setEnabled(True); self.clear_button.setEnabled(True)
        if self.clear_job is not None and self.clear_job.done():
            try:self.clear_job.result(); self.live_logs(); self.statusBar().showMessage('Routine logs cleared',4000)
            except Exception:QMessageBox.warning(self,'Clear incomplete','Some logs could not be cleared. See diagnostics.')
            self.clear_job=None; self.history_button.setEnabled(True); self.clear_button.setEnabled(True)
    def refresh_logs(self,*_,force=False):
        if not hasattr(self,'view') or (self.pause.isChecked() and not force):return
        if self.clear_job is not None and not self.clear_job.done():return
        if self.historical:
            if self.history_job is not None and not self.history_job.done():return
            records=self.history_records
            self.log_status.setText(f'Retained history · {len(records)} latest matching entries (maximum 1,000); search again to change filters')
        else:
            try:filters=self.log_filters()
            except ValueError as e:self.log_status.setText(str(e));return
            records=[r for r in self.log.records() if self.log.matches(r,**filters)][-1000:]
            self.log_status.setText(f'Current session · {len(records)} latest matching entries (maximum 1,000)')
        lines=[]
        for r in records:
            lines.append(' | '.join(str(r.get(k,'')) for k in ('time','level','component','component_version','session','event','operation','message','exception'))[:2000])
        text='\n'.join(lines)
        if text!=self.rendered_logs:
            sb=self.view.verticalScrollBar(); at_end=sb.value()>=sb.maximum()-2; previous=sb.value(); self.view.setPlainText(text); self.rendered_logs=text; sb.setValue(sb.maximum() if at_end else previous)
    def problem(self):
        desc,ok=QInputDialog.getText(self,'Record Problem','Optional description (avoid personal information):')
        if ok:
            try:self.log.problem(desc); self.statusBar().showMessage('Problem marker and report saved',4000); self.refresh_logs()
            except OSError as e:self.log.error('Core','REPORT_FAILED','Problem report failed',exception=e); QMessageBox.warning(self,'Report failed',str(e))
    def export(self):
        dialog=QDialog(self); dialog.setWindowTitle('Preview diagnostic report'); dialog.resize(760,540); l=QVBoxLayout(dialog); preview=QPlainTextEdit(self.log.report(records=self.history_records if self.historical else None,health=self.health.latest)); preview.setReadOnly(True); l.addWidget(label('Review the local report before sharing.')); l.addWidget(preview); buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); l.addWidget(buttons)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            path,_=QFileDialog.getSaveFileName(self,'Save diagnostic report',str(self.log.root/'reports'/'diagnostic.txt'),'Text files (*.txt)')
            if path:
                try:atomic_text(Path(path),preview.toPlainText()); self.statusBar().showMessage('Report saved',3000)
                except OSError as e:self.log.error('Core','REPORT_FAILED','Report export failed',exception=e); QMessageBox.warning(self,'Report failed',str(e))
    def refresh(self):
        self.log.expire_trace(); self.poll_log_jobs(); self.refresh_database(); self.refresh_backups(); self.refresh_updates(); self.refresh_connector(); self.refresh_reference(); self.playstyle_selector.refresh()
        choice=self.runtime.playstyle_ui.state
        self.overview_performance.select(choice.get('account'), '@selected', (choice.get('choice') or {}).get('primary'))
        self.module_health.setText(self.runtime.summary())
        self.refresh_modules()
        for name in self.module_widgets.copy():self.ensure_module_page(name)
        if self.mode.currentText()!=self.log.mode:
            self.mode.blockSignals(True); self.mode.setCurrentText(self.log.mode); self.mode.blockSignals(False)
        if self.detection is not None and self.detection.done():
            try:
                p=self.detection.result()
                if p and not self.game.text():self.game.setText(str(p)); self.settings.update(game_path=str(p)); self.log.normal('Core','GAME_DETECTED','Game candidate found')
            except Exception as e:self.log.error('Core','GAME_DETECTION_FAILED','Game detection failed',exception=e)
            self.detection=None
        d=self.health.sample(); cpu='Unavailable' if d['cpu_percent'] is None else f"{d['cpu_percent']}%"; ram='Unavailable' if d['ram_mib'] is None else f"{d['ram_mib']} MiB"
        delay='Measuring…' if d['ui_delay_ms'] is None else f"{d['ui_delay_ms']} ms"
        self.health_label.setText(f"Core running · Logging {d['logging']}\nCPU {cpu}    RAM {ram}    UI delay {delay}\nBackground tasks: {d['tasks']}")
        if self.stack.currentWidget()==self.pages['Data Manager']:self.refresh_logs()
    def apply_topmost(self):
        flag=Qt.WindowType.WindowStaysOnTopHint
        desired=self.settings.flag('always_on_top')
        if bool(self.windowFlags() & flag)==desired:return
        state=self.windowState()
        self.setWindowFlag(flag,desired)
        self.setWindowState(state)
        self.show()
    def restore_window(self):
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,self.settings.flag('always_on_top'))
        restored=False
        if self.settings.flag('remember_window'):
            geometry=self.settings.values['geometry']
            if geometry:restored=self.restoreGeometry(QByteArray.fromBase64(geometry.encode('ascii',errors='ignore')))
            if not any(self.frameGeometry().intersects(s.availableGeometry()) for s in QApplication.screens()): self.move(QApplication.primaryScreen().availableGeometry().topLeft())
        self.log.debug('UI','WINDOW_GEOMETRY_RESTORED',f'Geometry restored={restored}')
    def native_maximized(self):
        # Qt's requested state is not proof of the native window placement.
        if sys.platform != 'win32' or QApplication.platformName().lower() != 'windows':return None
        try:
            import ctypes
            from ctypes import wintypes
            is_zoomed=ctypes.windll.user32.IsZoomed
            is_zoomed.argtypes=[wintypes.HWND]; is_zoomed.restype=wintypes.BOOL
            return bool(is_zoomed(int(self.winId())))
        except (OSError,AttributeError,ValueError):return None
    def log_window_state(self,event,requested=None):
        screen=self.screen(); frame=self.frameGeometry(); available=screen.availableGeometry() if screen else None
        rect=lambda r: (r.x(),r.y(),r.width(),r.height()) if r is not None else None
        self.log.debug('UI',event,f'Requested maximized={requested}; Qt maximized={self.isMaximized()}; Windows maximized={self.native_maximized()}; frame={rect(frame)}; screen={rect(available)}')
    def show_restored(self):
        maximized=self.settings.flag('remember_window') and self.settings.flag('maximized')
        if maximized:self.showMaximized()
        else:self.showNormal()
        QTimer.singleShot(0,self,lambda:self.log_window_state('WINDOW_STATE_RESTORED',maximized))
        QTimer.singleShot(500,self,lambda:self.log_window_state('WINDOW_STATE_SETTLED',maximized) if self.isVisible() else None)
    def closeEvent(self,event):
        if self.connector_installing and (self.connector_install_request is not None or (self.connector_job_install and self.connector_job is not None and not self.connector_job.done())):
            self.statusBar().showMessage('Wait for Connector installation to finish.',3000);event.ignore();return
        if self.update_job is not None and not self.update_shutdown:
            self.cancel_update();event.ignore();return
        if self.backup_job is not None and self.backup_action=='Stage restore' and not self.backup_job.done():
            QMessageBox.information(self,'Verification in progress','Wait for restore verification to finish before closing.');event.ignore();return
        phase_started=time.monotonic()
        self.monitor_closed=True; self.latency.stop(); self.timer.stop()
        try:
            if self.settings.flag('remember_window'):
                maximized=bool(self.windowState() & Qt.WindowState.WindowMaximized)
                self.settings.update(geometry=bytes(self.saveGeometry().toBase64()).decode('ascii'),maximized='yes' if maximized else 'no')
                self.log_window_state('WINDOW_STATE_SAVED',maximized)
        except (OSError,ValueError) as e:self.log.error('Core','WINDOW_SAVE_FAILED','Window settings not saved',exception=e)
        self.log.debug('Performance','SHUTDOWN_WINDOW','Window state persistence',duration_ms=round((time.monotonic()-phase_started)*1000,1))
        self.tasks.cancel('connector-operation'); self.tasks.cancel('database-operation'); self.tasks.cancel('backup-operation')
        if self.owns_runtime:self.runtime.shutdown()
        event.accept()
