"""Battle Performance 0.1.0."""
from src.ui.battle_performance import PerformancePage


def register(ctx):
    return {'pages': {'Performance': lambda: PerformancePage(ctx)}}
