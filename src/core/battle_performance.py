"""Read-only personal performance calculations over logical PlayerDB battle rows."""
from collections import Counter, defaultdict
from .playstyles import PROFILES

RANDOM = frozenset(('random_pvp', 'ai_or_mixed'))
FIELDS = dict(damage='damageDealt', received='damageReceived', radio='damageAssistedRadio',
              track='damageAssistedTrack', stun='damageAssistedStun', blocked='damageBlockedByArmor',
              kills='kills', spotted='spotted', life='lifeTime', shots='shots', hits='directHits',
              penetrations='piercings', deaths='deathCount', base_xp='originalXP', mileage='mileage', capture='capturePoints', defence='droppedCapturePoints',
              credits='credits', original_credits='originalCredits', factual_credits='factualCredits',
              xp='xp', free_xp='freeXP', crew_xp='tmenXP')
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
    common = data.get('common', {})
    personal = data['personal']
    own = next(iter(personal.values())) if len(personal) == 1 else {}
    descriptor = own.get('typeCompDescr')
    vehicle = str(descriptor) if type(descriptor) is int and descriptor > 0 else None
    metrics = {key: nonnegative(own.get(native)) for key, native in FIELDS.items()}
    metrics['duration'] = nonnegative(common.get('duration'))
    winner, team = common.get('winnerTeam'), own.get('team')
    if type(winner) is int and type(team) is int and winner in (0, 1, 2) and team in (1, 2):
        metrics.update(win=int(winner == team), draw=int(winner == 0))
    if metrics['deaths'] is not None:
        metrics['survival'] = int(metrics['deaths'] == 0)
    assists = [metrics[key] for key in ('radio', 'track', 'stun') if metrics[key] is not None]
    if assists:
        metrics['recorded_assistance'] = sum(assists)
        if metrics['damage'] is not None:
            metrics['combined_damage'] = metrics['damage'] + sum(assists)
    economy={}
    for name in set(own) | set(data.get('avatar',{})):
        if not any(part in name.lower() for part in ('credit','xp','repair','autoload','autoequip')):
            continue
        source=[r[name] for r in (own,data.get('avatar',{})) if name in r]
        if len(source)==2 and source[0]!=source[1]:
            economy[name]={'status':'conflict','values':source}
            for key,native in FIELDS.items():
                if native==name:metrics[key]=None
            continue
        value=source[0]
        economy[name]=value
        if type(value) in (int,float):
            metrics['economy.'+name]=value
        elif isinstance(value,dict):
            for currency,amount in value.items():
                if type(amount) in (int,float):metrics['economy.'+name+'.'+currency]=amount
    row['economy']=economy
    row['outcome']=('Victory' if metrics.get('win') else 'Draw' if metrics.get('draw') else 'Defeat') if 'win' in metrics else 'Unknown'
    row['team']=team if type(team) is int and team in (1,2) else None
    row.update(vehicle=vehicle, metrics=metrics, date=nonnegative(common.get('arenaCreateTime')) or None,
               map=common.get('arenaTypeID'), raw=data, quality=latest['quality'], source=latest.get('source'),
               observed_at=latest.get('observed_at'), game_version=latest.get('game_version'),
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
        self.queries = {}
        self.defer = lambda: False

    def snapshot(self, mode='random', vehicle=None, primary=None, period=None, map_id=None, nation=None, vehicle_class=None, tier=None, cancel=None, account_guard=None, remember=None, trend_page=1):
        import json
        filters = (mode, vehicle, primary, period, map_id, nation, vehicle_class, tier)
        if remember:
            import time
            with self.player.lock, self.player.connect(write=True) as db:
                ident=self.preferences._identity(db)[0]
                if ident and tuple(remember)==ident:
                    previous=db.execute("SELECT payload FROM records WHERE region=? AND account=? AND kind='preferences' AND key='performance_filters'",ident).fetchone()
                    encoded=json.dumps(filters)
                    if not previous or previous[0]!=encoded:
                        db.execute('UPDATE accounts SET revision=revision+1 WHERE region=? AND account=?',ident)
                        revision=db.execute('SELECT revision FROM accounts WHERE region=? AND account=?',ident).fetchone()[0]
                        db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?,?,?,?,?,?)",(*ident,'preferences','performance_filters',revision,'verified',time.time(),encoded))
        with self.player.connect() as db:
            db.execute('BEGIN')
            account = self.preferences._identity(db)[0]
            if not account or (account_guard and tuple(account_guard) != account):
                return dict(account=None, count=0, rows=[], stats={}, assessment=None, groups={})
            pref = db.execute("SELECT payload FROM records WHERE region=? AND account=? AND kind='preferences' AND key='performance_filters'",account).fetchone()
            saved = json.loads(pref[0]) if pref else ['random',None,None,None,None,None,None,None]
            metadata = {}
            garage_records = dict(db.execute("SELECT key,payload FROM records WHERE region=? AND account=? AND kind='garage' AND key IN ('inventory','configurations')",account))
            from .garage import CLASSES, NATIONS, config_row
            configs = {r.get('inventory_id'):r for r in json.loads(garage_records.get('configurations','[]')) if isinstance(r,dict)}
            for item in json.loads(garage_records.get('inventory','[]')):
                if not isinstance(item,dict):
                    continue
                nation_id=item.get('nation_id')
                conf=configs.get(item.get('inventory_id'),{})
                metadata[str(item.get('tank_id'))] = (NATIONS[nation_id] if type(nation_id) is int and 0<=nation_id<len(NATIONS) else None,
                                                     CLASSES.get(config_row(conf,item.get('inventory_id'),item.get('tank_id')).get('type')), item.get('tier'))
            if vehicle == '@selected':
                selection = db.execute("SELECT payload FROM records WHERE region=? AND account=? AND kind='garage' AND key='selected' AND quality='verified'",account).fetchone()
                vehicle = str(json.loads(selection[0]).get('tank_id')) if selection else '@unavailable'
            # Writers update observed on insertion and every accepted revision.
            generation = db.execute('SELECT count(*),max(observed) FROM battles WHERE region=? AND account=?',
                                    account).fetchone()
            key = (account, generation)
            with self.lock:
                rows = self.cached[1] if self.cached and self.cached[0] == key else None
            if rows is None:
                if self.defer():
                    return dict(error="Analysis deferred during gameplay")
                rows = []
                for battle, raw in db.execute('SELECT battle,payload FROM battles WHERE region=? AND account=?', account):
                    if cancel and cancel.is_set():
                        return None
                    rows.append(project(battle, json.loads(raw)))
                rows.sort(key=lambda r: (r['date'] or 0, int(r['battle']) if r['battle'].isdigit() else 0), reverse=True)
                with self.lock:
                    self.cached = key, rows
                    self.queries.clear()
        query = (key, mode, vehicle, primary, period, map_id, nation, vehicle_class, tier, tuple(sorted(metadata.items())),tuple(saved),trend_page)
        with self.lock:
            if query in self.queries:
                return self.queries[query]
        selected = [r for r in rows if matches_mode(r, mode) and
                    (vehicle is None or r['vehicle'] == vehicle) and
                    (primary is None or r['primary'] == primary) and
                    (map_id is None or r.get('map') == map_id) and
                    all(v is None or v == actual for v,actual in zip((nation,vehicle_class,tier), metadata.get(r['vehicle'],(None,None,None))))]
        visible = selected[:period]
        groups = {}
        for field in ('mode','vehicle','primary','map','team'):
            groups[field] = dict(Counter(r.get(field) for r in visible))
        result = dict(account=account, count=len(visible), rows=visible, groups=groups,
                    vehicles=sorted({r['vehicle'] for r in rows if r['vehicle']}),
                    maps=sorted({r['map'] for r in rows if r.get('map') is not None}),
                    stats=statistics(visible) if mode != 'all' else {},
                    assessment=assessment(selected, vehicle, primary, mode))

        for i,field in enumerate(('nation','vehicle_class','tier')):
            result[field] = sorted({v[i] for v in metadata.values() if v[i] is not None})
            groups[field] = dict(Counter(metadata.get(r['vehicle'],(None,None,None))[i] for r in visible))
        result['breakdown'] = {}
        buckets = defaultdict(list)
        for r in selected:
            if r['vehicle'] and r['primary'] in PROFILES:
                buckets[(r['vehicle'],r['primary'])].append(r)
        for (tank,style),items in buckets.items():
            if cancel and cancel.is_set():
                return None
            comparison=assessment(items,tank,style,mode)
            result['breakdown'][(tank,style)] = (len(items),comparison['index'] if comparison else None)
        result['recent_stats']=statistics(dated_rows[:20]) if (dated_rows:=[r for r in selected if r['date']]) and mode!='all' else {}
        result['quality']=dict(Counter(r['quality'] for r in visible))
        result['mode_stats'] = {k:statistics([r for r in visible if r['mode']==k])
                                for k in groups['mode']} if mode == 'all' else {}
        result['saved_filters'] = saved
        result['maturity'] = maturity(len(selected))
        dated = [r for r in selected if r['date']]
        result['dated_count']=min(period or len(dated),len(dated))
        start=max(0,trend_page-1)*100
        trend = []
        if mode != 'all':
            for offset in range(start,min(result['dated_count'],start+100)):
                if cancel and cancel.is_set():
                    return None
                recent = dated[offset:offset+20]
                comparison = assessment(dated[offset:offset+40], vehicle, primary, mode)
                trend.append(dict(battle=dated[offset]['battle'], stats=statistics(recent) if len(recent)==20 else {},
                                  index=comparison['index'] if comparison else None))
        result['trend'] = trend
        with self.lock:
            if self.cached and self.cached[0] == key:
                if len(self.queries) >= 12:
                    self.queries.pop(next(iter(self.queries)))
                self.queries[query] = result
        return result


def maturity(count):
    for threshold, label in [(100,'Extended history'),(50,'More reliable history'),(40,'Comparative history'),
                             (20,'Established personal baseline'),(10,'Early assessment'),(5,'Preliminary'),
                             (1,'Insufficient')]:
        if count >= threshold:
            return label
    return 'No data'
