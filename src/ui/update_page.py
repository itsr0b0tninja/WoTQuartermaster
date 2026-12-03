"""Updates page; all network and hashing work uses the shared task queue."""
import sys,time
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel,QPushButton,QListWidget,QListWidgetItem,QHBoxLayout,QMessageBox,QPlainTextEdit
from ..core import updater as u

class UpdatePage:
    def updates_page(self,l):
        self.update_manifest={};self.update_rows=[];self.update_job=None;self.update_action='';self.update_next=0;self.update_shutdown=False;self.update_cancelled=False;self.update_auto_enabled=True;self.staging_cleanup_pending=True;self.staging_cleanup_next=0
        self.update_status=QLabel('No update check yet.');self.update_status.setWordWrap(True);l.addWidget(self.update_status)
        self.update_notice=QLabel('Single development stream · Game database distribution awaiting permission.');self.update_notice.setWordWrap(True);l.addWidget(self.update_notice)
        self.update_list=QListWidget();l.addWidget(self.update_list,1)
        self.update_notes=QPlainTextEdit();self.update_notes.setReadOnly(True);self.update_notes.setMaximumHeight(125);l.addWidget(self.update_notes)
        self.update_list.currentItemChanged.connect(self.update_selection)
        row=QHBoxLayout();self.update_controls=[]
        for title,fn in [('Check for updates',self.check_updates),('Update Selected',lambda:self.request_updates(False)),('Update All',lambda:self.request_updates(True)),('Hold / release module',self.hold_module),('Repair selected',lambda:self.request_updates(False,True)),('Rollback',self.request_rollback),('History',self.update_history)]:
            b=QPushButton(title);b.clicked.connect(fn);row.addWidget(b);self.update_controls.append(b)
        l.addLayout(row);self.update_cancel=QPushButton('Cancel download / check');self.update_cancel.clicked.connect(self.cancel_update);l.addWidget(self.update_cancel);self.update_cancel.setEnabled(False)
    def update_idle(self):
        return self.update_job is None and self.db_job is None and self.backup_job is None and not self.backups.pending.exists() and not self.update_shutdown and not self.connector_installing
    def update_start(self,title,fn):
        if not self.update_idle():self.update_status.setText('Another maintenance operation is running; retry after it finishes.');return
        self.update_action=title;self.update_cancelled=False
        try:self.update_job=self.tasks.submit('update-operation',fn,priority=25);self.update_status.setText(title+'…')
        except Exception:self.update_status.setText('Update task unavailable; retry later.')
    def check_updates(self):
        def work(cancel):
            u.ensure_backup(self.backups,cancel);m=u.fetch_manifest(cancel)
            return m,u.local_versions(self.paths.root,m,self.data.catalogue),u.hold_set(self.paths.root)
        self.update_start('Checking GitHub',work)
    def update_selection(self,*_):
        item=self.update_list.currentItem()
        key=item.data(Qt.ItemDataRole.UserRole) if item else None
        self.update_notes.setPlainText(self.update_manifest.get(key,{}).get('notes','Select an offered component.'))
    def update_show(self,rows,holds):
        self.update_rows=rows;self.update_list.clear()
        for r in rows:
            key=r['key'];held=key in holds
            name='Core application' if key=='desktop' else 'Game Database / Reference Rules' if key=='database' else key[7:]
            status='Held' if held else 'Repair available' if r['repair'] else 'Update available' if r['available'] else 'Up to date'
            item=QListWidgetItem(f"{name}: {r['installed']} → {r['offered']} · {status}");item.setData(Qt.ItemDataRole.UserRole,key)
            if r['available'] and not held:item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable);item.setCheckState(Qt.CheckState.Checked)
            self.update_list.addItem(item)
        if rows:self.update_list.setCurrentRow(0)
        self.nav['Updates'].setText('Updates •' if any(r['available'] and r['key'] not in holds for r in rows) else 'Updates')
    def request_updates(self,all_items=False,repair=False):
        if not self.update_idle():return
        if not u.can_install(self.paths.root):self.update_status.setText('Self-update requires the portable Windows executable.');return
        holds=u.hold_set(self.paths.root)
        keys=[]
        for i in range(self.update_list.count()):
            item=self.update_list.item(i);r=self.update_rows[i]
            if r['key'] in holds:continue
            if repair:
                if item==self.update_list.currentItem() and r['repair']:keys.append(r['key'])
            elif r['available'] and (all_items or item.checkState()==Qt.CheckState.Checked):keys.append(r['key'])
        if not keys:self.update_status.setText('No eligible selected updates.');return
        details='\n'.join(k+' → '+self.update_manifest[k]['version'] for k in keys)
        if QMessageBox.question(self,'Approve update and restart','Download and verify these components, then close, install and reopen Quartermaster automatically?\n\n'+details+'\n\nOfficial GitHub module bytes will be approved to execute. Close World of Tanks first. Player history will not be replaced.')!=QMessageBox.StandardButton.Yes:return
        self.update_start('Preparing approved update',lambda c:u.prepare(self.paths.root,self.backups,self.update_manifest,keys,c,holds))
    def hold_module(self):
        item=self.update_list.currentItem()
        if item and self.update_idle():
            key=item.data(Qt.ItemDataRole.UserRole)
            try:u.toggle_hold(self.paths.root,key);self.update_show(self.update_rows,u.hold_set(self.paths.root))
            except Exception as e:self.update_status.setText(str(e))
    def request_rollback(self):
        if not self.update_idle() or not u.can_install(self.paths.root):return
        if QMessageBox.question(self,'Rollback software','Restore the previous verified software set and restart? Player history will not be rolled back.')==QMessageBox.StandardButton.Yes:
            self.update_start('Preparing rollback',lambda c:u.prepare_rollback(self.paths.root,self.backups,c))
    def update_history(self):
        try:a=u.read_json(u.updates_dir(self.paths.root)/'history.json');text='\n'.join(str(x) for x in a[-20:])
        except Exception:text='No update history available.'
        self.update_notes.setPlainText(text)
    def cancel_update(self):
        if self.update_job is not None and not self.update_shutdown:
            self.update_cancelled=True;self.tasks.cancel('update-operation');self.update_status.setText('Cancellation requested; installed components unchanged.')
    def refresh_updates(self):
        if self.update_job is not None and self.update_job.done():
            try:
                v=self.update_job.result()
                if self.update_cancelled:self.update_status.setText('Cancelled; installed components unchanged.')
                elif self.update_action=='Cleaning old update files':
                    if v is None:self.staging_cleanup_next=time.monotonic()+5
                    else:
                        removed,reclaimed,deferred=v;self.staging_cleanup_pending=False
                        self.log.normal('Updater','STAGING_CLEANUP',f'Removed={removed}; reclaimed bytes={reclaimed}; retained uncertain={deferred}')
                    self.update_status.setText('Old update file cleanup complete.' if v is not None else 'Update file cleanup deferred.')
                elif self.update_action=='Checking GitHub':
                    self.update_manifest,rows,holds=v;self.update_show(rows,holds)
                    self.update_status.setText('Checked GitHub. Select updates to install.' if rows else 'Checked GitHub. No components advertised yet.')
                    self.log.normal('Updater','CHECK_COMPLETE','Manifest checked')
                else:
                    u.start_helper(self.paths.root,v);self.update_shutdown=True;self.update_job=None
                    self.update_status.setText('Verified. Closing and restarting automatically…')
                    self.log.normal('Updater','INSTALL_HANDOFF','Approved transaction handed to updater')
                    self.close();return
            except Exception as e:
                if self.update_action=='Cleaning old update files':self.staging_cleanup_pending=False
                self.update_status.setText('Update deferred: '+str(e));self.log.error('Updater','UPDATE_DEFERRED','Update operation failed; installed files retained',exception=e)
            if self.update_action!='Cleaning old update files':self.update_next=time.monotonic()+3600
            else:self.staging_cleanup_next=time.monotonic()+5
            self.update_job=None
        if self.staging_cleanup_pending and not self.update_health_pending and getattr(sys,'frozen',False) and self.backup_scanned and self.update_idle() and time.monotonic()>=self.staging_cleanup_next:
            self.update_start('Cleaning old update files',lambda c:u.cleanup_staging(self.paths.root,c,self.log))
        if self.update_auto_enabled and getattr(sys,'frozen',False) and self.settings.flag('update_checks') and self.backup_scanned and self.update_idle() and time.monotonic()>=self.update_next and not u.active_token(self.paths.root):
            self.check_updates()
        for b in self.update_controls:b.setEnabled(self.update_idle())
        self.update_cancel.setEnabled(self.update_job is not None and not self.update_shutdown)
