"""Playstyles 0.1.2: shared core suitability and account preferences."""
from src.ui.playstyles import PlaystylesPage

def register(ctx):
    return {'pages':{'Playstyles':lambda:PlaystylesPage(ctx)}}
