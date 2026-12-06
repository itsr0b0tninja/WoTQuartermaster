"""Read-only personal performance calculations over logical PlayerDB battle rows."""
from collections import Counter
from .playstyles import PROFILES

RANDOM = frozenset(('random_pvp', 'ai_or_mixed'))
FIELDS = dict(damage='damageDealt', received='damageReceived', radio='damageAssistedRadio',
              track='damageAssistedTrack', stun='damageAssistedStun', blocked='damageBlockedByArmor',
              kills='kills', spotted='spotted', life='lifeTime', shots='shots', hits='directHits',
              penetrations='piercings', deaths='deathCount', base_xp='originalXP')
RATIOS = dict(accuracy=('hits', 'shots'), penetration=('penetrations', 'hits'),
              trade=('damage', 'received'), kill_ratio=('kills', 'deaths'), life_fraction=('life', 'duration'))


def matches_mode(record, mode='random'):
    return mode == 'all' or (record['mode'] in RANDOM if mode == 'random' else record['mode'] == mode)


def nonnegative(value):
    return value if type(value) in (float, int) and value >= 0 else None


def project(battle, value):
    observations = value.get('observations', [])
    row = dict(battle=battle, mode='conflict' if value.get('mode_conflict') else value.get('mode', 'unknown'),
               primary=(value.get('playstyle') or {}).get('primary', 'unclassified'),
               revisions=len(observations), date=None, vehicle=None, quality='pending', metrics={})
    if not observations:
        return row
    latest = observations[value['latest']]
    data = latest['data']
    common = data['common']
    personal = data['personal']
    vehicle, own = next(iter(personal.items())) if len(personal) == 1 else (None, {})
    metrics = {key: nonnegative(own.get(native)) for key, native in FIELDS.items()}
    metrics['duration'] = nonnegative(common.get('duration'))
    winner, team = common.get('winnerTeam'), own.get('team')
    if winner in (0, 1, 2) and team in (1, 2):
        metrics.update(win=int(winner == team), draw=int(winner == 0))
    if metrics['deaths'] is not None:
        metrics['survival'] = int(metrics['deaths'] == 0)
    assists = [metrics[key] for key in ('radio', 'track', 'stun') if metrics[key] is not None]
    if assists:
        metrics['recorded_assistance'] = sum(assists)
        if metrics['damage'] is not None:
            metrics['combined_damage'] = metrics['damage'] + sum(assists)
    row.update(vehicle=vehicle, metrics=metrics, date=nonnegative(common.get('arenaCreateTime')) or None,
               map=common.get('arenaTypeID'), raw=data, quality=latest['quality'],
               assistance_fields=len(assists), digest=latest['digest'])
    return row


def statistics(rows):
    totals, counts = Counter(), Counter()
    for row in rows:
        metrics = row['metrics']
        for key, value in metrics.items():
            if value is not None:
                totals[key] += value
                counts[key] += 1
        for key, (num, den) in RATIOS.items():
            a, b = metrics.get(num), metrics.get(den)
            if a is None or b is None or (key in ('life_fraction', 'accuracy', 'penetration') and a > b):
                continue
            totals[key] += a
            totals[key + '_den'] += b
            counts[key] += 1
    result = {}
    for key in set(FIELDS) | set(RATIOS) | set(counts):
        denominator = totals[key + '_den'] if key in RATIOS else counts[key]
        result[key] = dict(value=totals[key] / denominator if denominator else None,
                           reporting=counts[key], denominator=denominator)
    return result


def assessment(rows, vehicle, primary, mode='random'):
    if vehicle is None or primary not in PROFILES or mode not in ('random', *RANDOM):
        return None
    eligible = sorted((r for r in rows if r['date'] and r['vehicle'] == vehicle
                       and r['primary'] == primary and matches_mode(r, mode)),
                      key=lambda r: (r['date'], int(r['battle'])))
    result = dict(count=len(eligible), index=None, components={}, usable_weight=0)
    if len(eligible) < 40:
        return result
    prior, recent = statistics(eligible[-40:-20]), statistics(eligible[-20:])
    weighted = 0
    for key, weight in PROFILES[primary]['performance'].items():
        a, b = prior[key], recent[key]
        before, after = a['value'], b['value']
        raw = after / before * 100 if before and after is not None else None
        usable = raw is not None and min(a['reporting'], b['reporting']) >= 15
        contribution = weight * min(200, raw) if usable else None
        result['components'][key] = dict(previous=a, recent=b, raw=raw, contribution=contribution,
                                         difference=after-before if before is not None and after is not None else None)
        if usable:
            result['usable_weight'] += weight
            weighted += contribution
    if result['usable_weight'] >= 75:
        result['index'] = weighted / result['usable_weight']
    return result


class BattlePerformance:
    def __init__(self, player, preferences):
        from threading import Lock
        self.player = player
        self.preferences = preferences
        self.lock = Lock()
        self.cached = None

    def snapshot(self, mode='random', vehicle=None, primary=None, period=None, map_id=None, cancel=None):
        import json
        with self.player.connect() as db:
            db.execute('BEGIN')
            account = self.preferences._identity(db)[0]
            if not account:
                return dict(account=None, count=0, rows=[], stats={}, assessment=None, groups={})
            # Writers update observed on insertion and every accepted revision.
            generation = db.execute('SELECT count(*),max(observed) FROM battles WHERE region=? AND account=?',
                                    account).fetchone()
            key = (account, generation)
            with self.lock:
                rows = self.cached[1] if self.cached and self.cached[0] == key else None
            if rows is None:
                rows = []
                for battle, raw in db.execute('SELECT battle,payload FROM battles WHERE region=? AND account=?', account):
                    if cancel and cancel.is_set():
                        return None
                    rows.append(project(battle, json.loads(raw)))
                rows.sort(key=lambda r: (r['date'] or 0, r['battle']), reverse=True)
                with self.lock:
                    self.cached = key, rows
        selected = [r for r in rows if matches_mode(r, mode) and
                    (vehicle is None or r['vehicle'] == vehicle) and
                    (primary is None or r['primary'] == primary) and
                    (map_id is None or r['map'] == map_id)]
        visible = selected[:period]
        groups = {}
        for field in ('mode','vehicle','primary','map'):
            groups[field] = dict(Counter(r.get(field) for r in visible))
        return dict(account=account, count=len(visible), rows=visible, groups=groups,
                    vehicles=sorted({r['vehicle'] for r in rows if r['vehicle']}),
                    maps=sorted({r['map'] for r in rows if r.get('map') is not None}),
                    stats=statistics(visible) if mode != 'all' else {},
                    assessment=assessment(selected, vehicle, primary, mode))
