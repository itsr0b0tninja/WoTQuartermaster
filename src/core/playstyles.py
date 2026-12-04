"""Shared, versioned playstyle definitions. No player or catalogue data embedded."""
from __future__ import annotations
from copy import deepcopy

PROFILE_VERSION = 1
CATEGORIES = ('Reconnaissance','Concealment','Mobility','Firepower','Gun handling','Protection','Flexibility')
GROUPS = (
    (('view',100),),
    (('still',50),('moving',35),('firecamo',15)),
    (('power',30),('speed',25),('terrain',20),('traverse',15),('reverse',10)),
    (('dpm',30),('pen',35),('alpha',25),('burst',10)),
    (('accuracy',35),('aim',25),('bloom',25),('velocity',15)),
    (('hp',30),('hull',35),('turret',25),('side',10)),
    (('depression',35),('arc',40),('guntraverse',25)),
)
ARTILLERY = (('dpm',15),('alpha',10),('pen',5),('explosion',15),('stun',15),('accuracy',10),('aim',10),('travel',5),('arc',5),('range',5),('mobility',5))
PROFILES = {
    'scout': dict(name='Scout', description='Reconnaissance first: spot enemies for teammates; fire selectively when useful.', weights=(35,35,20,0,0,5,5), performance={'damage':10,'radio':45,'track':10,'life_fraction':20,'spotted':15}, specialisations={
        'passive_scout': ('Passive Scout','Find and hold effective concealed observation positions; relocate when unsafe, ineffective or the battle demands it.'),
        'active_scout': ('Active Scout','Proactively reposition to improve reconnaissance and sightlines; remain stationary when effective.') }),
    'mobile_fighter': dict(name='Mobile Fighter', description='Exploit mobility to create combat opportunities and disengage when needed.', weights=(15,10,35,20,15,5,0), performance={'damage':40,'radio':20,'track':10,'life_fraction':20,'kills':10}, specialisations={
        'combat_scout': ('Combat Scout','Combine reconnaissance with opportunistic direct combat.'),
        'flanker': ('Flanker','Create firing opportunities through movement and attack exposed weaknesses.') }),
    'fire_support': dict(name='Fire Support', description='Deliver reliable supporting fire from appropriate positions.', weights=(0,20,5,35,30,5,5), performance={'damage':50,'radio':5,'track':10,'life_fraction':15,'accuracy':20}, specialisations={
        'general_support': ('General Support','Adapt firing positions to teammates and developments.'),
        'concealed_sniper': ('Concealed Sniper','Prioritise concealed long-range firing positions and controlled engagements.') }),
    'frontline_fighter': dict(name='Frontline Fighter', description='Contest territory under pressure with sustained combat and protection.', weights=(0,0,5,30,15,40,10), performance={'damage':40,'track':10,'life_fraction':15,'blocked':25,'trade':10}, specialisations={
        'brawler': ('Brawler','Favour close-range engagements and advancing when appropriate.'),
        'defensive_fighter': ('Defensive Fighter','Favour holding positions and resisting advances.') }),
    'artillery_support': dict(name='Artillery Support', description='Use indirect fire to damage and disrupt enemies; reposition for coverage and safety.', weights=None, performance={'damage':35,'track':15,'life_fraction':10,'stun':40}, specialisations={
        'bombardment': ('Bombardment','Prioritise destruction and damage, including eliminating vulnerable targets.'),
        'suppression': ('Suppression','Prioritise stun and disruption, weakening or finishing enemies and enabling teammates.') }),
}

def choice(primary, specialisation):
    if not isinstance(primary,str) or primary not in PROFILES or not isinstance(specialisation,str) or specialisation not in PROFILES[primary]['specialisations']:
        raise ValueError('Select a valid primary playstyle and specialisation')
    return dict(primary=primary,specialisation=specialisation,profile_version=PROFILE_VERSION)

def valid_choice(value):
    if not isinstance(value,dict) or type(value.get('profile_version')) is not int or value.get('profile_version')!=PROFILE_VERSION:return None
    try:return choice(value.get('primary'),value.get('specialisation'))
    except ValueError:return None

def battle_intent(value):
    if isinstance(value,dict) and isinstance(value.get('primary'),str) and value.get('primary') in PROFILES and type(value.get('profile_version')) is int and value['profile_version']==PROFILE_VERSION:
        return dict(primary=value['primary'],profile_version=PROFILE_VERSION)
    return None

def definitions():
    return dict(version=PROFILE_VERSION, profiles=deepcopy(PROFILES), categories=CATEGORIES, groups=GROUPS, artillery=ARTILLERY)

class PlaystyleData:
    """Preferences are in the existing player DB; the Connector receives a
    small account-scoped durable mirror, never a live gameplay command.
    """
    def __init__(self,root,player,log):
        from pathlib import Path
        self.root=Path(root);self.player=player;self.log=log
        self.selected_account=None
    def _identity(self,db,account=None):
        accounts=[(r,a) for r,a in db.execute('SELECT region,account FROM accounts ORDER BY region,account')]
        live=self.player.active
        if live is not None:ident=(live.region,live.account)
        elif account is not None:ident=tuple(account)
        elif self.selected_account in accounts:ident=self.selected_account
        elif self.player.last_garage_account in accounts:ident=self.player.last_garage_account
        else:ident=accounts[0] if len(accounts)==1 else None
        return (ident if ident in accounts else None),accounts,bool(live)
    def _read(self,db,ident):
        import json
        if ident is None:return None
        row=db.execute("SELECT payload FROM records WHERE region=? AND account=? AND kind='preferences' AND key='playstyle'",ident).fetchone()
        return valid_choice(json.loads(row[0])) if row else None
    def snapshot(self,account=None):
        import json
        if self.player.error:return dict(account=None,accounts=[],live=False,choice=None,recent=[],error='Player database unavailable')
        with self.player.lock,self.player.connect() as db:
            ident,accounts,live=self._identity(db,account)
            recent=[]
            if ident:
                for battle,raw in db.execute('SELECT battle,payload FROM battles WHERE region=? AND account=? ORDER BY sequence DESC LIMIT 8',ident):
                    v=json.loads(raw);intent=battle_intent(v.get('playstyle')) if isinstance(v,dict) else None
                    recent.append(dict(battle=battle,primary=intent['primary'] if intent else None,mode=v.get('mode','unknown') if isinstance(v,dict) else 'unknown'))
            return dict(account=ident,accounts=accounts,live=live,choice=self._read(db,ident),recent=recent)
    def select_account(self,account):
        if not isinstance(account,(list,tuple)) or len(account)!=2 or not all(isinstance(x,str) for x in account):raise ValueError('Invalid account')
        with self.player.lock,self.player.connect() as db:
            ident,_,_=self._identity(db,account)
            if ident!=tuple(account):raise ValueError('Account changed')
            self.selected_account=ident
        return self.snapshot(ident)
    def _mirror(self,ident,value):
        import json,re
        from .foundation import atomic_text
        from .backups import inside
        region,account=ident
        if region not in ('eu','na','asia') or re.fullmatch(r'[a-f0-9]{24}',account) is None:return False
        path=None
        data=dict(schema=1,region=region,account=account,choice=value)
        encoded=json.dumps(data,sort_keys=True,separators=(',',':'),ensure_ascii=True)
        try:
            path=inside(self.root,'database/pending/playstyles/'+region+'/'+account+'.json')
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.is_file() and path.stat().st_size<=8192 and path.read_text(encoding='utf-8')==encoded:return True
            atomic_text(path,encoded);return True
        except (OSError,ValueError):
            # Never knowingly leave an older choice available after a failed
            # update. Player preference is still safely stored in SQLite.
            try:
                if path is not None:path.unlink(missing_ok=True)
            except OSError:pass
            self.log.error('Playstyles','PLAYSTYLE_MIRROR_FAILED','Preference saved; battle-start choice mirror unavailable')
            return False
    def sync(self,account=None):
        if self.player.error:return False
        with self.player.lock,self.player.connect() as db:
            ident,_,_=self._identity(db,account)
            if ident is None:return False
            return self._mirror(ident,self._read(db,ident))
    def set(self,account,primary,specialisation):
        import json,time
        value=choice(primary,specialisation)
        if not isinstance(account,(list,tuple)) or len(account)!=2:raise ValueError('Choose a saved account')
        with self.player.lock:
            with self.player.connect(write=True) as db:
                ident,_,_=self._identity(db,account)
                if ident!=tuple(account):raise ValueError('Account changed; selection not saved')
                if self._read(db,ident)!=value:
                    db.execute('UPDATE accounts SET revision=revision+1 WHERE region=? AND account=?',ident)
                    revision=db.execute('SELECT revision FROM accounts WHERE region=? AND account=?',ident).fetchone()[0]
                    db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(region,account,kind,key) DO UPDATE SET revision=excluded.revision,quality=excluded.quality,observed=excluded.observed,payload=excluded.payload",(*ident,'preferences','playstyle',revision,'verified',time.time(),json.dumps(value,sort_keys=True,separators=(',',':'))))
            self.selected_account=ident;mirrored=self._mirror(ident,value)
        self.log.debug('Playstyles','PLAYSTYLE_SAVED','Primary and specialisation saved: '+primary+' / '+specialisation)
        return dict(self.snapshot(ident),battle_capture_ready=mirrored)
