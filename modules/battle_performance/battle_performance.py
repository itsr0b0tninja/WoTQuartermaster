"""Battle Performance 0.1.0."""
from src.ui.battle_performance import PerformancePage, PerformanceSummary


def register(ctx):
    page=None
    def create():
        nonlocal page
        page=PerformancePage(ctx)
        return page
    def changed(_):
        if page is not None:page.account_changed()
    def summary():
        from PySide6.QtWidgets import QWidget,QVBoxLayout,QPushButton
        from src.ui.battle_performance import TrendChart
        view=QWidget()
        layout=QVBoxLayout(view)
        panel=PerformanceSummary(lambda **kw:ctx.data_task('garage_performance','core_data_battle_performance',**kw))
        layout.addWidget(panel)
        chart=TrendChart()
        layout.addWidget(chart)
        button=QPushButton('Open vehicle battle history')
        layout.addWidget(button)
        def update():
            chart.values=[r['stats'].get('damage',{}).get('value') for r in getattr(panel,'latest_trend',[])][::-1]
            chart.update()
        panel.timer.timeout.connect(update)
        view.select=panel.select
        button.clicked.connect(lambda:ctx.emit('open_history',panel.selection[:2]) if panel.selection and panel.selection[0] else None)
        return view
    return {'services':{'battle_performance_summary':summary},'events':{'core_account_changed':changed},'pages': {'Performance':create}}
