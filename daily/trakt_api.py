"""Trakt progress, discovery and exact episode history."""
import base64,collections,datetime as dt,hashlib,http.client,json,os,secrets,ssl,tempfile,time
from pathlib import Path
from local_settings import setting
from urllib.parse import urlencode,parse_qs,urlsplit
from http.server import BaseHTTPRequestHandler,HTTPServer
import paths
ROOT=paths.DATA
REDIRECT='http://127.0.0.1:43827/callback'
SESSION=ROOT/'trakt-session.json'
class Unavailable(Exception):pass

def request(path,client,token=None,body=None,*,pagination=False):
    auth=path=='/oauth/token'
    write=body is not None and not auth
    allowed = {'/sync/history', '/sync/history/remove', '/sync/ratings', '/sync/ratings/remove',
               '/sync/watchlist', '/sync/watchlist/remove', '/scrobble/start', '/scrobble/pause'}
    if write and (path not in allowed or not token):raise ValueError('invalid route')
    conn=http.client.HTTPSConnection('auth.trakt.tv' if auth else 'api.trakt.tv',timeout=12,context=ssl.create_default_context())
    headers={'Content-Type':'application/json','User-Agent':'LettoOS/1.0'}
    if not auth:headers.update({'trakt-api-key':client,'trakt-api-version':'2'})
    if token:headers.update({'Authorization':'Bearer '+token,'trakt-api-key':client,'trakt-api-version':'2'})
    try:
        conn.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,headers)
        response=conn.getresponse()
        if response.status not in ((200,201) if write else (200,)):raise Unavailable('HTTP '+str(response.status))
        data=json.loads(response.read(16*1024*1024))
        if pagination:
            return data,{field:response.getheader('X-Pagination-'+header) for field,header in
                         (('page','Page'),('pages','Page-Count'),('items','Item-Count'))}
        return data
    finally:conn.close()

def persist(client,auth,*,session=None):
    data=dict(client=client,access=auth['access_token'],refresh=auth['refresh_token'],
              expires=int(auth.get('created_at',time.time()))+int(auth['expires_in']))
    with tempfile.NamedTemporaryFile('w',dir=ROOT,delete=False) as f:
        json.dump(data,f)
    os.replace(f.name,session or SESSION)
    return data

def expected_username(alexa=False):
    owner = setting('trakt_username')
    if not alexa:
        return owner
    second = setting('alexa_trakt_username')
    return second if owner and second.casefold() != owner.casefold() else ''


def verify(client,token,*,alexa=False):
    username=expected_username(alexa)
    if not username:raise Unavailable('Configure the expected Trakt username first')
    user=request('/users/settings',client,token)['user']
    if user['username'].casefold()!=username.casefold():raise Unavailable('Unexpected account')

def connect(client,*,alexa=False):
    verifier=secrets.token_urlsafe(64)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    state=secrets.token_urlsafe(32)
    url='https://auth.trakt.tv/oauth/authorize?'+urlencode(dict(response_type='code',client_id=client,redirect_uri=REDIRECT,state=state,code_challenge=challenge,code_challenge_method='S256'))
    class Callback(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            target=urlsplit(self.path)
            params=parse_qs(target.query)
            if self.headers.get('Host')!='127.0.0.1:43827' or target.path!='/callback' or params.get('state')!=[state]:
                self.send_error(400);return
            self.server.code=params.get('code',[None])[0]
            self.send_response(200)
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Type','text/plain')
            self.end_headers()
            self.wfile.write(b'Letto received the Trakt response. You can close this tab.')
    with HTTPServer(('127.0.0.1',43827),Callback) as server:
        server.timeout=2
        print(url,flush=True)
        end=time.monotonic()+480
        while not hasattr(server,'code') and time.monotonic()<end:server.handle_request()
        if not getattr(server,'code',None):raise Unavailable('No approval')
        auth=request('/oauth/token',client,body=dict(grant_type='authorization_code',code=server.code,client_id=client,code_verifier=verifier,redirect_uri=REDIRECT))
        verify(client,auth['access_token'],alexa=alexa)
        persist(client,auth,session=ROOT/'alexa-trakt-session.json' if alexa else SESSION)
        print('Trakt authorized')

def reader(*,pagination=False,alexa=False):
    session=ROOT/'alexa-trakt-session.json' if alexa else SESSION
    auth=json.loads(session.read_text())
    client=auth['client']
    if auth['expires']<time.time()+300:
        auth=persist(client,request('/oauth/token',client,body=dict(grant_type='refresh_token',client_id=client,refresh_token=auth['refresh'],redirect_uri=REDIRECT)),session=session)
    if alexa:
        verify(client,auth['access'],alexa=True)
    if pagination:
        return lambda path:request(path,client,auth['access'],pagination=True)
    return lambda path,body=None:request(path,client,auth['access'],body) if body is not None else request(path,client,auth['access'])


def watched_catalog(get_page):
    """Read one complete Trakt snapshot of watched titles and play totals."""
    catalog={}
    for kind in ('show','movie'):
        titles={}
        page=1
        expected=None
        while True:
            rows,headers=get_page(f'/sync/watched/{kind}s?extended=full&limit=250&page={page}')
            try:
                number,pages,items=(int(headers[field]) for field in ('page','pages','items'))
            except (TypeError,ValueError,KeyError) as error:
                raise Unavailable('Missing Trakt history pagination') from error
            if (not isinstance(rows,list) or number!=page or items<0 or pages<0 or
                    (pages<page and (page!=1 or items or rows)) or
                    (expected is not None and expected!=(pages,items))):
                raise Unavailable('Changed or incomplete Trakt history')
            expected=(pages,items)
            for row in rows:
                try:
                    identity=row[kind]['ids']['trakt']
                except (TypeError,KeyError) as error:
                    raise Unavailable('Invalid Trakt history title') from error
                if type(identity) is not int or identity<1 or identity in titles:
                    raise Unavailable('Invalid or repeated Trakt history title')
                titles[identity]=row
            if page>=pages:
                if len(titles)!=items:
                    raise Unavailable('Incomplete Trakt history')
                break
            page+=1
        catalog[kind]=list(titles.values())
    return catalog

def record_episode(get,show,season,episode,at):
    detail=get(f'/shows/{show}/seasons/{season}/episodes/{episode}')
    ident=detail['ids']['trakt']
    if type(ident) is not int or ident<=0 or number(detail)!=(season,episode):
        raise Unavailable('Unexpected episode')
    date=dt.datetime.fromtimestamp(at,dt.timezone.utc)
    iso=lambda when:when.isoformat().replace('+00:00','Z')
    query=urlencode(dict(start_at=iso(date-dt.timedelta(seconds=1)),end_at=iso(date+dt.timedelta(seconds=1)),limit=100))
    history=get(f'/sync/history/episodes/{ident}?'+query)
    if not isinstance(history,list) or len(history)>=100:raise Unavailable('Incomplete episode history')
    if any(entry['episode']['ids']['trakt']==ident and int(stamp(entry['watched_at']))==at for entry in history):
        return
    result=get('/sync/history',{'episodes':[{'ids':{'trakt':ident},'watched_at':iso(date)}]})
    if result.get('added',{}).get('episodes')!=1:raise Unavailable('Episode history not confirmed')

def stamp(value):
    return dt.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp() if value else 0

def number(ep):return (int(ep['season']),int(ep['number']))

def exclusion_sections(get):
    sections={}
    for section in ('progress_watched','dropped'):
        shows={}
        for page in range(1,11):
            entries=get(f'/users/hidden/{section}?type=show&limit=100&page={page}')
            if not isinstance(entries,list) or len(entries)>100:
                raise Unavailable('Invalid show exclusions page')
            for entry in entries:
                try:
                    show=entry['show']
                    identity=show['ids']['trakt']
                except (KeyError,TypeError) as error:
                    raise Unavailable('Invalid show exclusion') from error
                if type(identity) is not int or identity<=0 or identity in shows:
                    raise Unavailable('Invalid or repeated show exclusion')
                shows[identity]=show
            if len(entries)<100:
                break
        else:
            raise Unavailable('Incomplete show exclusions')
        sections[section]=shows
    return sections


def exclusions(get):
    sections=exclusion_sections(get)
    return sections['progress_watched'] | sections['dropped']


def completed(progress,episode):
    season,number_=number(episode)
    return any(s['number']==season and any(
        e['number']==number_ and e.get('completed')
        for e in s.get('episodes',[])) for s in progress.get('seasons',[]))

def rewatch(progress,last,previous):
    # A second play of the same episode is evidence. Use the actual aired list.
    seasons=progress.get('seasons',[])
    episodes={(int(s['number']),int(e['number'])):e for s in seasons if s['number']>0 for e in s.get('episodes',[]) if e['number']>0}
    current=number(last)
    if current not in episodes or not (previous or episodes[current].get('stats',{}).get('play_count',0)>1):return None
    after=sorted(k for k in episodes if k>current)
    if not after:return None
    return dict(season=after[0][0],number=after[0][1])

def collect(get,now,prior=(),*,allow_empty=False):
    events=get('/users/me/history?limit=100')
    if not isinstance(events,list) or (not events and not allow_empty):raise Unavailable('Missing watch history')
    counts=collections.Counter()
    shows={};played={};repeats=set()
    for event in events:
        item=event.get('show') or event.get('movie')
        if not item:continue
        slug=item['ids'].get('slug')
        if slug:counts[slug]+=1
        if not event.get('episode'):continue
        sid=int(item['ids']['trakt'])
        key=(sid,number(event['episode']))
        if key in played:repeats.add(key)
        played[key]=max(played.get(key,0),stamp(event['watched_at']))
        if sid not in shows or stamp(event['watched_at'])>stamp(shows[sid]['watched_at']):shows[sid]=event
    hidden=exclusions(get)
    supplemental=set()
    # A bulk log may fill the history page with one show. Consider other watched
    # series too. Play totals include rewatches, so use episode progress below.
    for record in get('/sync/watched/shows?limit=250'):
        show=record['show'];sid=int(show['ids']['trakt'])
        slug=show['ids'].get('slug')
        if slug and sid not in hidden and stamp(record['last_watched_at'])>now-180*86400:
            counts[slug]=max(counts[slug],min(int(record['plays']),5))
        if sid in shows or sid in hidden:continue
        shows[sid]=dict(show=show,watched_at=record['last_watched_at'])
        if record['plays']>=(show.get('aired_episodes') or 0):
            supplemental.add(sid)
    paused={}
    for x in get('/sync/playback?limit=100'):
        if not x.get('episode') or not 0<float(x['progress'])<100:continue
        sid=x['show']['ids']['trakt'];at=stamp(x['paused_at'])
        if at<=max(now-30*86400,played.get((sid,number(x['episode'])),0)):continue
        if sid not in paused or at>paused[sid][0]:paused[sid]=(at,x)
    # Leave room for the original candidates before checking ambiguous play totals.
    ranked=sorted((set(shows)|set(paused))-hidden.keys(),key=lambda sid:(
        sid not in supplemental or sid in paused,
        max(paused.get(sid,(0,))[0],stamp(shows.get(sid,{}).get('watched_at')))),reverse=True)
    result=[]
    for sid in ranked[:20]:
        event=shows.get(sid,{})
        at=stamp(event.get('watched_at'))
        pause=paused[sid][1] if sid in paused and paused[sid][0]>at else None
        show=event['show'] if event else pause['show']
        progress=get('/shows/%d/progress/watched?last_activity=watched&specials=false&count_specials=false&extended=full'%sid)
        if pause and not completed(progress,pause['episode']):
            ep=pause['episode']
        else:
            ep=progress.get('next_episode')
            if now-at<30*86400 and event.get('episode') and event['episode']['season']>0:
                again=rewatch(progress,event['episode'],(sid,number(event['episode'])) in repeats)
                if again and (not ep or number(again)!=number(ep)):
                    detail=get('/shows/%d/seasons/%d/episodes/%d?extended=full'%(sid,*number(again)))
                    if detail.get('first_aired') and stamp(detail['first_aired'])<=now:ep=detail
            if ep and 'first_aired' in ep and (not ep['first_aired'] or stamp(ep['first_aired'])>now):continue
            if ep and now-at>90*86400 and show['ids'].get('slug') not in prior:
                if stamp(ep.get('first_aired'))<now-60*86400:continue
        if not ep:continue
        season,episode=number(ep)
        if episode<1 or season<0 or not show['ids'].get('slug') or not 0<len(show['title'])<=100:continue
        result.append(dict(name=show['title'],slug=show['ids']['slug'],trakt=sid,season=season,episode=episode))
        if show['ids'].get('imdb'):result[-1]['imdb']=show['ids']['imdb']
        if ep.get("title"):result[-1]["episodeTitle"]=ep["title"]
        if len(result)==12:break
    return result,dict(counts)

def read():
    feed=ROOT/'daily.json'
    previous=json.loads(feed.read_text()).get('up',[]) if feed.exists() else []
    return collect(reader(),time.time(),{x['slug'] for x in previous if x.get('slug')})

if __name__=='__main__':
    import sys
    if sys.argv[1:]==['connect']:connect(sys.stdin.readline().strip())
    elif sys.argv[1:]==['connect','alexa']:connect(sys.stdin.readline().strip(),alexa=True)
    elif sys.argv[1:]==['check']:
        q,h=read();print('Up next',len(q),'history titles',len(h))
