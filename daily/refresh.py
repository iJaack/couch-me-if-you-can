from pathlib import Path
from local_settings import setting
import tempfile,os,datetime as dt,json,subprocess,sys,fcntl,hashlib
from zoneinfo import ZoneInfo
from source import ROOT,read_trakt,key,digest,discovery,images
from catalog import shows
from rank import refresh,viewing_profile
from activity import sort_activity
import discover
os.umask(0o077)
def save(file,value):
    raw=json.dumps(value,separators=(',',':'),ensure_ascii=False)
    tmp=ROOT/(file+'.tmp')
    tmp.write_text(raw)
    tmp.replace(ROOT/file)
def read(file,default):
    path=ROOT/file
    return json.loads(path.read_text()) if path.exists() else default
def now():return dt.datetime.now(ZoneInfo('Europe/Rome'))
def topics(history):
    groups={'ensemble sitcoms':'georgie-mandy|ted-lasso|nobody-wants-this|the-big-bang|abbott-elementary|young-sheldon|the-paper|derry-girls','sci-fi and speculative comedy':'futurama|for-all-mankind|stuart-fails|upload|fallout|severance','comedy mysteries':'only-murders|gentlemen|lidia-poet|bodkin|murderville|the-residence','animation and anime':'simpsons|ranma|futurama|family-guy|strip-law|dandadan','strategy and competition':'devil-s-plan|physical-100|the-mole|taskmaster','Italian comedy':'lol-chi|camera-cafe|lidia-poet','sports documentaries':'mourinho|ronaldinho|rafa-','workplace drama':'the-bear|the-pitt|minimum-wage'}
    scores={k:sum(min(8,v) for slug,v in history.items() if any(token in slug for token in terms.split('|'))) for k,terms in groups.items()}
    return [k for k in sorted(scores,key=scores.get,reverse=True) if scores[k]] or ['warm comedies','mystery','science fiction']
def refresh_charts():
    charts=discovery()
    if charts:
        images(charts)
        # Keep the original ranking and small thumbnails separate from full-size picks.
        official=[]
        for row in charts:
            thumb=row.pop('chart_jpeg',None)
            card={k:v for k,v in row.items() if k not in ('img','jpeg')}
            if thumb:card['jpeg']=thumb
            official.append(card)
        save('netflix-italy.json',official)
    return charts

def make(activity_only=False):
    previous_feed=read('daily.json',{})
    api=(ROOT/'trakt-api.enabled').is_file()
    stremio=read('stremio-up.json',None) if api else None
    # Let failures propagate so the last valid feed stays intact.
    queue,history=read_trakt()
    if not history:raise ValueError('missing Trakt history')
    previous={key(x['name']):x for x in previous_feed.get('up',[])}
    for row in queue:
        old=previous.get(key(row['name']),{})
        if old.get('jpeg') and not row.get('img'):row['jpeg']=old['jpeg']
    save('trakt-status.json',dict(source='api' if api else 'browser',count=len(queue),at=now().isoformat()))
    today=now().date()
    excluded={}
    if api:
        import trakt_api
        get=trakt_api.reader()
        excluded=trakt_api.exclusions(get)
    queue,progress=sort_activity(queue,[] if api else read('progress.json',[]))
    if api:
        from episodes import resolve
        resolve(queue)
    seen=set(read('seen.json',[]))
    seen.update(digest(slug) for slug in history)
    collections=[]
    if api:
        watched=trakt_api.watched_catalog(trakt_api.reader(pagination=True))
        seen.update(discover.watched(watched))
        for show in excluded.values():
            seen.update(digest(x) for x in (show['title'], show['ids'].get('slug')) if x)
        cached=read('listings.json',{})
        cache=cached.get('offers',{}) if cached.get('date')==today.isoformat() else {}
        collections=discover.build(get,queue,seen,now(),previous_feed.get('collections',[]),cache,
            activity_only,hidden=excluded,stremio=stremio)
        save('listings.json',dict(date=today.isoformat(),offers=cache))
    save('seen.json',sorted(seen))
    active={digest(row['name']) for row in queue}
    def eligible(name):return digest(name) not in seen|active
    if activity_only:
        images(queue)
        for row in queue:
            row.pop('imdb',None)
            row.pop('progress',None)
            if row.get('episode'):
                row['season']=int(row['season']);row['episode']=int(row['episode'])
        data=discover.fit(dict(previous_feed,up=queue,upSource='trakt',collections=collections,picks=[r for r in previous_feed['picks'] if eligible(r['name'])]))
        if not data['picks']:raise ValueError('incomplete')
        save('daily.json',data)
        save('progress.json',progress)
        return data
    charts=refresh_charts()
    fresh=[r for r in charts if eligible(r['name']) and key(r['name']) not in {key(t[0]) for t in shows}]
    if not fresh:
        fresh=[r.copy() for r in previous_feed.get('picks',[]) if 'netflix' in r and eligible(r['name'])]
    pool=[{'name':s[0],'fixed':i} for i,s in enumerate(shows) if eligible(s[0])]
    pool+=[{'name':s,'fixed':i+len(shows)} for i,s in enumerate(['Klaus','Uno Rosso']) if eligible(s)]
    for r in fresh:
        pool.append(r)
    desc=[(r['name'],shows[r['fixed']][4] if r.get('fixed',99)<len(shows) else str(r.get('year',''))) for r in pool]
    related=[c for g in collections if g['seed'] for c in g['cards']]
    titles={k[0] for k in desc}
    desc.extend((c['name'],c['summary']) for c in related if c['name'] not in titles)
    focus={r['slug']:8 for r in queue[:5] if 'slug' in r}
    interests=viewing_profile(watched,queue,now().timestamp()) if api else topics({**history,**focus})
    save('topics.json',interests)
    try: order=refresh(interests,desc)
    except (RuntimeError,ValueError,subprocess.TimeoutExpired,OSError):
        if not read('daily.json',{}):raise
        previous={key(t['name']):i for i,t in enumerate(read('daily.json',{})['picks'])}
        order=sorted(range(len(pool)),key=lambda i:previous.get(key(pool[i]['name']),999))
    positions={desc[i][0]:pos for pos,i in enumerate(order)}
    for group in collections:
        if group['seed']:group['cards'].sort(key=lambda c:positions.get(c['name'],999))
    ranked=[pool[i] for i in order if i<len(pool)]
    # Keep provider breadth and bring one new Italian chart title near the front.
    new=[r for r in ranked if 'netflix' in r][:5]
    ranked=[r for r in ranked if 'fixed' in r]
    for i,r in enumerate(new):ranked.insert(1+4*i,r)
    up=[]
    for row in queue:
        row.pop('imdb',None)
        if row.get('episode'):
            row['season']=int(row['season']);row['episode']=int(row['episode'])
        row.pop('providerProgress',None)
        row.pop('progress',None)
        up.append(row)
    images(up+ranked)
    data=discover.fit({'date':now().date().isoformat(),'up':up,'upSource':'trakt','picks':ranked,'collections':collections})
    if not ranked or len(json.dumps(data).encode())>2800000:raise ValueError('invalid feed')
    save('daily.json',data)
    save('progress.json',progress)
    return data
def deliver(enrich=True):
    from publish import render
    data=read('daily.json',{})
    if (ROOT/'extras.enabled').exists():
        from extras import supplement
        try:data=supplement(data,now(),read,save,refresh=enrich)
        except Exception as exc:save('extras-error.json',dict(at=now().isoformat(),error=type(exc).__name__))
    raw=render(data)
    h=hashlib.sha256(raw).hexdigest()
    if read('delivered.json','')==h:return
    hosts=['-o','UserKnownHostsFile=tv_hosts'] if (ROOT/'tv_hosts').exists() else []
    target=setting('tv_ssh_target')
    if not target:raise ValueError('Configure the TV SSH target before delivering a feed')
    alias=setting('tv_ssh_host_key_alias')
    if alias:hosts.extend(['-o','HostKeyAlias='+alias])
    cmd=['ssh','-F','/dev/null','-4',*hosts,'-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=5','-i',str(ROOT/'delivery'),'--',target,'letto-feed']
    r=subprocess.run(cmd,cwd=ROOT,input=raw,capture_output=True,timeout=35)
    if r.returncode or r.stdout.strip()!=h.encode():raise RuntimeError('delivery pending')
    save('delivered.json',h)

def activity_marker(get):
    activities=get('/sync/last_activities')
    marker={k:activities[k].get('watched_at') for k in ('episodes','movies')}
    marker['paused']=activities['episodes'].get('paused_at')
    for name in ('hidden_at','dropped_at'):
        value=activities.get('shows',{}).get(name)
        if value:marker[name]=value
    try:
        from trakt_api import stamp
        current = now()
        yesterday = current.date() - dt.timedelta(days=1)
        calendar = get(f'/calendars/my/shows/{yesterday.isoformat()}/3')
        aired = sorted({row['episode']['ids']['trakt'] for row in calendar
                        if row.get('first_aired') and stamp(row['first_aired']) <= current.timestamp()})
        marker['aired'] = hashlib.sha256(json.dumps(aired).encode()).hexdigest()
    except Exception:
        pass
    return marker

def event_refresh(force=False):
    """Publish the current queue on player and Home events without reranking."""
    import trakt_api
    from episodes import resolve
    with (ROOT/'job.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not (ROOT/'trakt-api.enabled').is_file():return False
        data=read('daily.json',{})
        if not data.get('picks'):return False
        get=trakt_api.reader()
        marker=activity_marker(get)
        prior=read('last-trakt.json',{}).copy()
        prior.pop('stremioWindow',None)
        if 'aired' not in marker and 'aired' in prior:
            marker['aired'] = prior['aired']
        if not force and marker in (read('event-trakt.json',{}),prior):return False
        current=now()
        previous={key(x['name']):x for x in data.get('up',[])}
        queue,_=trakt_api.collect(get,current.timestamp(),{x['slug'] for x in previous.values() if x.get('slug')})
        queue,progress=sort_activity(queue,read('progress.json',[]))
        changed=[]
        for row in queue:
            old=previous.get(key(row['name']),{})
            if old.get('jpeg'):row['jpeg']=old['jpeg']
            if (old.get('slug'),old.get('season'),old.get('episode'))==(row.get('slug'),row.get('season'),row.get('episode')):
                for field in ('target','fresh','watchSource'):
                    if field in old:row[field]=old[field]
                if not row.get('episodeTitle') and old.get('episodeTitle'):
                    row['episodeTitle']=old['episodeTitle']
            else:changed.append(row)
        resolve(changed)
        for row in queue:
            for field in ('imdb','progress','providerProgress'):row.pop(field,None)
        data=discover.fit(dict(data,up=queue,upSource='trakt'))
        save('daily.json',data)
        save('progress.json',progress)
        if (ROOT/'delivery').exists() and (ROOT/'enabled').exists():deliver(enrich=False)
        save('event-trakt.json',marker)
        return True
def main():
    with open(ROOT/'job.lock','a') as lock:
        run_locked(lock)
def run_locked(lock):
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:return
    current=now()
    today=current.date().isoformat()
    status=read('status.json',{})
    data=read('daily.json',{})
    if status.get('day')!=today:status={'day':today,'attempts':0}
    if '--activity' in sys.argv:
        data=make(True);status.update(up=len(data['up']),picks=len(data['picks']))
    if ('--generate' in sys.argv or (current.hour>=7 and data.get('date')!=today and status['attempts']<4 and current.timestamp()-status.get('attempt',0)>=3500)):
        status.update(attempt=current.timestamp(),attempts=status['attempts']+1)
        save('status.json',status)
        try:
            data=make()
            status.update(generated=data['date'],up=len(data['up']),picks=len(data['picks']),error=None)
        except Exception as e:
            status['error']=type(e).__name__
        save('status.json',status)
    if data and data.get('date')==today and (ROOT/'trakt-api.enabled').is_file() and '--generate' not in sys.argv and '--activity' not in sys.argv:
        try:
            import trakt_api
            marker=activity_marker(trakt_api.reader())
            if (ROOT/'stremio-up.json').is_file():
                marker['stremioWindow']=int(current.timestamp())//10800
            prior=read('last-trakt.json',{})
            if 'aired' not in marker and 'aired' in prior:
                marker['aired'] = prior['aired']
            if marker!=prior:
                data=make(True)
                status.update(up=len(data['up']),picks=len(data['picks']))
                save('last-trakt.json',marker)
            status['activity']='ok'
        except Exception as e:status['activity']=type(e).__name__
    if data and (ROOT/'delivery').exists() and (ROOT/'enabled').exists():
        try:deliver();status['delivered']=data['date']
        except Exception:status['delivered']='pending'
    save('status.json',status)
    print(json.dumps(status))
if __name__=='__main__':main()
