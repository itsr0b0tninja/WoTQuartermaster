"""Bounded local personal battle inbox; independent of account section quality."""
from __future__ import annotations
import hashlib, json, math, os, re, time
from itertools import islice
from pathlib import Path
from .backups import unsafe

ARENA=re.compile(r'[1-9][0-9]{0,19}\Z')
TOKEN=re.compile(r'[a-f0-9]{32}\Z')
ACCOUNT=re.compile(r'[a-f0-9]{24}\Z')
PATCH=re.compile(r'\d+\.\d+\.\d+\.\d+\Z')
DIGEST=re.compile(r'[a-f0-9]{64}\Z')
FILENAME=re.compile(r'([1-9][0-9]{0,19})\.([a-f0-9]{64})\.json\Z')
COMMON=set('arenaTypeID duration winnerTeam bonusType gameplayType guiType finishReason arenaCreateTime'.split())
PERSONAL=set(('credits originalCredits factualCredits subtotalCredits eventCredits eventCreditsList premiumCredits creditsToDraw creditsPenalty creditsContribution creditsContributionIn creditsContributionOut creditsReplay originalPremSquadCredits premiumCreditsFactor100 premiumPlusCreditsFactor100 appliedPremiumCreditsFactor100 wotPlusProBoostCreditsFactor100 orderCreditsFactor100 xp originalXP factualXP subtotalXP premiumXP eventXP eventXPList dailyXPFactor10 premiumXPFactor100 premiumPlusXPFactor100 appliedPremiumXPFactor100 additionalXPFactor10 orderXPFactor100 freeXP originalFreeXP factualFreeXP subtotalFreeXP premiumFreeXP eventFreeXP eventFreeXPList orderFreeXPFactor100 tmenXP originalTmenXP originalTMenXP factualTMenXP subtotalTMenXP premiumTmenXPFactor100 appliedPremiumTmenXPFactor100 damageDealt damageReceived damageBlockedByArmor damageAssistedRadio damageAssistedTrack damageAssistedStun kills shots directHits directEnemyHits piercings piercingEnemyHits spotted deathReason deathCount mileage lifeTime team typeCompDescr repair autoRepairCost autoLoadCost autoEquipCost autoEquipBoostersCost autoRepair autoLoad autoEquip capturePoints droppedCapturePoints isPrematureLeave').split())
MONEY=set('credits gold crystal eventCoin bpcoin equipCoin'.split())
ENVELOPE={'schema','account','region','installation','game_version','session','battle_id','observed_at','source','digest','mode','data'}

def matches(pattern,value):
    return isinstance(value,str) and pattern.fullmatch(value) is not None

def value_ok(v,depth=0):
    if depth>4:return False
    if v is None or type(v) is bool:return True
    if type(v) is int:return -2**63<=v<2**64
    if type(v) is float:return math.isfinite(v) and abs(v)<=2**64
    if type(v) is list:return len(v)<=128 and all(value_ok(x,depth+1) for x in v)
    if type(v) is dict:return set(v)<=MONEY and all(value_ok(x,depth+1) for x in v.values())
    return False

def row_ok(row,fields):
    return type(row) is dict and set(row)<=fields and all(value_ok(v) for v in row.values())

def mode_of(d):
    code=d['common'].get('bonusType')
    if code==46 or d['bots_present'] is True:return 'ai_or_mixed'
    if code==1 and d['bots_present'] is False:return 'random_pvp'
    if code==1:return 'random_unverified'
    if code in (0,None):return 'unknown'
    return 'other_mode'

def quality_of(d):
    # Completeness of essential result fields, not proof of economic semantics.
    required=('credits','xp','damageDealt')
    return 'complete' if not d['field_errors'] and type(d['common'].get('bonusType')) is int and all(all(type(row.get(k)) is int for k in required) for row in d['personal'].values()) else 'partial'

def validated(raw,name,scope,origins,now):
    from .connector import obj
    r=obj(raw)
    if type(r) is not dict or set(r)!=ENVELOPE or type(r['schema']) is not int or r['schema']!=1:raise ValueError('Invalid battle envelope')
    if r['region']!=scope.region or r['account']!=scope.account or not matches(ACCOUNT,r['account']):raise ValueError('Wrong battle account')
    token=r['installation']
    if not matches(TOKEN,token) or origins.get(token)!=r['game_version'] or not matches(PATCH,r['game_version']):raise ValueError('Unknown battle installation')
    if not matches(TOKEN,r['session']) or not matches(ARENA,r['battle_id']) or int(r['battle_id'])>=2**64 or not matches(DIGEST,r['digest']):raise ValueError('Invalid battle identity')
    if name!=r['battle_id']+'.'+r['digest']+'.json':raise ValueError('Battle filename mismatch')
    ts=r['observed_at']
    if type(ts) not in (int,float) or not math.isfinite(ts) or not 0<ts<=now+300 or r['source'] not in ('notice','posted','recovery'):raise ValueError('Invalid battle observation')
    d=r['data']
    if type(d) is not dict or set(d)!={'common','personal','avatar','bots_present','field_errors'}:raise ValueError('Invalid battle projection')
    if not row_ok(d['common'],COMMON) or not row_ok(d['avatar'],PERSONAL):raise ValueError('Invalid result fields')
    if d['bots_present'] is not None and type(d['bots_present']) is not bool:raise ValueError('Invalid bot indicator')
    if type(d['personal']) is not dict or not 1<=len(d['personal'])<=16 or any(not matches(ARENA,k) or int(k)>=2**32 or not v or not row_ok(v,PERSONAL) for k,v in d['personal'].items()):raise ValueError('Invalid personal results')
    for name2,fields in [('common',COMMON),('avatar',PERSONAL)]:
        if 'bonusType' in d[name2] and type(d[name2]['bonusType']) is not int:raise ValueError('Invalid battle mode field')
    errors=d['field_errors']
    if type(errors) is not dict or len(errors)>256:raise ValueError('Invalid battle errors')
    for k,v in errors.items():
        prefix,_,field=k.partition('.')
        if prefix not in ('common','avatar','vehicle') or field not in (COMMON if prefix=='common' else PERSONAL) or not isinstance(v,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,63}',v):raise ValueError('Invalid result error')
    canonical=json.dumps(d,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')
    if len(canonical)>65536 or hashlib.sha256(canonical).hexdigest()!=r['digest']:raise ValueError('Result digest mismatch')
    mode=mode_of(d)
    if r['mode']!=mode:raise ValueError('Result mode mismatch')
    return r['battle_id'],dict(digest=r['digest'],source=r['source'],observed_at=ts,game_version=r['game_version'],mode=mode,quality=quality_of(d),data=d)

class BattleInbox:
    def __init__(self,root,player,log):
        self.root=Path(root);self.player=player;self.log=log
        self.cache_key=None;self.origins={};self.summary=None;self.summary_scope=None
        self.health=None;self.last_problem=None;self.last_queue=None
    def permitted_origins(self,m):
        key=(m['game'],m['region'],m['installation'],m['patch'])
        if key!=self.cache_key:
            self.origins={m['installation']:m['patch']}
            backups=self.root/'backups'
            # Install/repair retains earlier installation metadata. Permit
            # unconsumed observations from those known installations only.
            if not unsafe(backups) and backups.is_dir():
                from .connector import obj,read_bytes
                with os.scandir(backups) as entries:
                    for e in islice((e for e in entries if e.name.startswith('connector-')),4096):
                        try:
                            p=Path(e.path)
                            if unsafe(p) or not p.is_dir():continue
                            old=obj(read_bytes(p/'previous-installation.json',16384))
                            if old['game']==m['game'] and old['region']==m['region'] and matches(TOKEN,old['installation']) and matches(PATCH,old['patch']):
                                self.origins[old['installation']]=old['patch']
                        except (OSError,ValueError,KeyError,TypeError):continue
            self.cache_key=key
        return self.origins
    def safe_folder(self,scope,kind):
        p=self.root/'database'/'pending'/'battle-results'/scope.region/scope.account/kind
        for q in (p,*p.parents):
            if unsafe(q):raise ValueError('Unsafe battle inbox path')
            if q==self.root:break
        return p
    def collect(self,scope,m,health,cancel,now):
        from .connector import read_bytes
        # A malformed or inaccessible battle inbox cannot disable the accepted
        # ten ordinary account collectors.
        problem=None;imported=0;revised=0;duplicates=0;rejected=0
        try:
            if health is not None:
                if type(health) is not dict or set(health)-{'hooks','events','saved','recovered','errors','last_error','recovery'} or not {'hooks','events','saved','recovered','errors','last_error'}<=set(health) or type(health['hooks']) is not list or len(health['hooks'])>4 or not all(x in ('notice','posted','arena','completion') for x in health['hooks']) or any(type(health[k]) is not int or health[k]<0 for k in ('events','saved','recovered','errors')) or (health['last_error'] is not None and (not isinstance(health['last_error'],str) or not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,63}',health['last_error']))):
                    raise ValueError('Invalid battle hook diagnostics')
                recovery=health.get('recovery')
                if recovery is not None:
                    keys={'requests','success','native_failure','timeout','discard','projection_error','request_error','exhausted','expired','rearmed'}
                    if type(recovery) is dict and {'notification_seen','cache_success'}<=set(recovery):keys|={'notification_seen','cache_success'}
                    if type(recovery) is not dict or set(recovery)!=keys|{'last','code'} or any(type(recovery[k]) is not int or recovery[k]<0 for k in keys) or (recovery['last'] is not None and (not isinstance(recovery['last'],str) or recovery['last'] not in keys)) or (recovery['code'] is not None and (type(recovery['code']) is not int or not -2**31<=recovery['code']<2**31)):
                        raise ValueError('Invalid recovery diagnostics')
                    if self.health is None or recovery!=self.health.get('recovery'):
                        self.log.debug('Connector','BATTLE_RECOVERY','; '.join(k+'='+str(recovery[k]) for k in sorted(recovery)))
                if health!=self.health:
                    self.log.debug('Connector','BATTLE_HOOKS','; '.join(health['hooks'])+'; events='+str(health['events'])+'; saved='+str(health['saved'])+'; recovered='+str(health['recovered'])+'; errors='+str(health['errors'])+(('; last='+health['last_error']) if health['last_error'] else ''))
                    self.health=health
            folder=self.safe_folder(scope,'results')
            pending=self.safe_folder(scope,'awaiting')
            quarantine=self.safe_folder(scope,'quarantine')
            origins=self.permitted_origins(m)
            if folder.is_dir():
                # At most 16 complete files per poll. Files are immutable and
                # removed only after successful durable SQLite commit.
                with os.scandir(folder) as entries:
                    batch=list(islice((Path(e.path) for e in entries if e.name.endswith('.json')),16))
                for p in batch:
                    if cancel.is_set():break
                    try:
                        if unsafe(p):raise ValueError('Unsafe battle file')
                        battle,obs=validated(read_bytes(p,262144),p.name,scope,origins,now)
                    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError) as exc:
                        # Retain rejected or conflicting evidence, never erase it.
                        rejected+=1;problem=type(exc).__name__
                        if unsafe(p):continue
                        quarantine.mkdir(parents=True,exist_ok=True)
                        dest=quarantine/p.name
                        if not dest.exists() and not unsafe(dest):os.replace(p,dest)
                        continue
                    # Fence DB commit and acknowledgement against backup.
                    # DB failures retain the valid observation for retry.
                    with self.player.lock:
                        marker=pending/(battle+'.json')
                        intent=None
                        try:
                            from .connector import obj
                            from .playstyles import battle_intent
                            if not unsafe(marker):
                                data=obj(read_bytes(marker,8192))
                                if (data.get('schema')==1 and data.get('account')==scope.account and data.get('region')==scope.region and str(data.get('battle_id'))==str(battle) and origins.get(data.get('installation'))==data.get('game_version') and type(data.get('started_at')) in (float,int) and 0<=data['started_at']<=obs['observed_at']+300):intent=battle_intent(data.get('playstyle'))
                        except (OSError,ValueError,TypeError,KeyError,AttributeError):pass
                        result=self.player.observe_battle(scope,battle,obs,intent=intent)
                        if result=='new':imported+=1
                        elif result=='revision':revised+=1
                        else:duplicates+=1
                        marker=pending/(battle+'.json')
                        if not unsafe(marker):marker.unlink(missing_ok=True)
                        p.unlink(missing_ok=True)
            if imported or revised or duplicates or rejected:
                self.log.debug('Connector','BATTLE_IMPORT',f'New={imported}; revisions={revised}; duplicates={duplicates}; rejected={rejected}')
            def count(folder):
                if not folder.is_dir():return 0
                with os.scandir(folder) as entries:return sum(1 for _ in islice((e for e in entries if e.name.endswith('.json')),10001))
            queue=dict(awaiting=count(pending),queued=count(folder),quarantined=count(quarantine))
            if queue!=self.last_queue:
                self.log.debug('Connector','BATTLE_QUEUE','; '.join(k+'='+str(v) for k,v in queue.items()))
                self.last_queue=queue
            ident=(scope.region,scope.account)
            if self.summary_scope!=ident or self.summary is None or imported or revised:
                self.summary=self.player.battle_summary(scope);self.summary_scope=ident
            self.last_problem=problem
            return dict(self.summary,**queue,hook_health=health,problem=problem)
        except Exception as exc:
            problem=type(exc).__name__
            if problem!=self.last_problem:self.log.error('Connector','BATTLE_INBOX_ERROR','Battle inbox unavailable; account sync continues',exception=exc)
            self.last_problem=problem
            self.summary=None
            return dict(problem=problem,hook_health=health)
