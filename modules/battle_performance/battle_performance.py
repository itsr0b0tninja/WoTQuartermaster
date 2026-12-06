"""Battle Performance 0.1.0."""
from src.ui.battle_performance import PerformancePage, PerformanceSummary


def register(ctx):
    def summary():
        return PerformanceSummary(lambda **kw:ctx.data_task('garage_performance','core_data_battle_performance',**kw))
    return {'services':{'battle_performance_summary':summary},'pages': {'Performance': lambda: PerformancePage(ctx)}}
