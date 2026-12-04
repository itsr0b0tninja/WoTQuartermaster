"""Table styling and incremental fill from the accepted Garage module."""
from PySide6.QtCore import QTimer
from PySide6.QtGui import QPalette,QColor
from PySide6.QtWidgets import QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView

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

