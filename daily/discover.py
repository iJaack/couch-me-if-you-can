"""Build discovery pages without sharing viewing history with listing sites."""
import datetime as dt,html,json,re,subprocess,time
from urllib.parse import urlsplit,parse_qs
from source import key,digest,images
from trakt_api import stamp,number,Unavailable,exclusions

SERVICES={'disneyplus.com':'disney','netflix.com':'netflix','primevideo.com':'prime',
          'hbomax.com':'max','max.com':'max','tv.apple.com':'apple','nowtv.it':'now',
          'raiplay.it':'rai','mediasetinfinity.mediaset.it':'mediaset'}

def watched(catalog):
    seen=set()
    for kind,rows in catalog.items():
        for row in rows:
            title=row[kind]
            for name in (title['title'],title['ids'].get('slug')):
                if name:seen.add(digest(name))
    return seen

def offers(page):
    if 'justwatch.com/it/' not in page:return []
    found=[]
    for block in re.findall(r'<h3>(?:Stream|Free|Ads)</h3>.*?</ul>',page,re.S):
        for link in re.findall(r'href="([^"]+)"',block):
            query=parse_qs(urlsplit(html.unescape(link)).query)
            if query.get('uct_country')!=['it']:continue
            dest=query.get('r',[''])[0]
            for _ in range(3):
                parsed=urlsplit(dest)
                host=parsed.hostname or ''
                service=next((v for k,v in SERVICES.items() if host==k or host.endswith('.'+k)),None)
                if service:
                    match=re.fullmatch(r'/title/([0-9]{7,9})/?',parsed.path)
                    if service=='netflix' and match:service+=':'+match.group(1)
                    params=parse_qs(parsed.query)
                    if service=='prime':
                        gti=params.get('gti',[''])[0]
                        if re.fullmatch(r'amzn1\.dv\.gti\.[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}',gti):service+=':'+gti
                    if service=='apple':
                        show=params.get('showId',[''])[0]
                        if '/show/' in parsed.path:show=parsed.path.rstrip('/').split('/')[-1]
                        if re.fullmatch(r'umc\.cmc\.[a-z0-9]{16,32}',show):service+=':'+show
                    if service not in found:found.append(service)
                    break
                dest=parse_qs(parsed.query).get('u',[''])[0]
                if not dest:break
    return found

def lookup(tmdb,kind='tv'):
    if kind not in ('tv','movie'):return None
    try:
        page=subprocess.check_output(['/usr/bin/curl','-q','-fsSL','--proto','=https','--max-time','7',
          '--max-filesize','2000000','https://www.themoviedb.org/%s/%d/watch?locale=IT'%(kind,int(tmdb))],
          stderr=subprocess.DEVNULL,timeout=9).decode()
        return offers(page)
    except (ValueError,OSError,subprocess.SubprocessError):return None

def trakt_art(item,kind,role):
    images=(item.get('images') or {}) if isinstance(item,dict) else {}
    paths=images.get(role) or []
    pattern=rf'media\.trakt\.tv/{kind}s/\d+/(?:medium|thumb)/{role}\.webp'
    return next(('https://'+path for path in paths if isinstance(path,str) and re.fullmatch(pattern,path)),None)


def picture(show):
    return trakt_art(show,'show','fanart')

def search_titles(rows):
    if not isinstance(rows,list):raise ValueError('Invalid search results')
    seen=set()
    result=[]
    for row in rows:
        kind=row.get('type')
        item=row.get(kind) if kind in ('movie','show') else None
        if not isinstance(item,dict):continue
        title=item.get('title')
        ids=item.get('ids') or {}
        ident=ids.get('trakt')
        if not isinstance(title,str) or not 0<len(title.strip())<=110 or type(ident) is not int or ident<=0:continue
        if (kind,ident) in seen:continue
        seen.add((kind,ident))
        tmdb=ids.get('tmdb')
        result.append(dict(name=title,type=kind,trakt=ident,year=item.get('year'),
                           tmdb=tmdb if type(tmdb) is int and tmdb>0 else None,
                           poster=trakt_art(item,kind,'poster')))
        if type(item.get('rating')) in (int,float) and 0 < item['rating'] <= 10:
            result[-1]['score'] = round(item['rating'],1)
        if len(result)==15:break
    return result

def cover_queue(get,queue):
    for row in queue:
        slug=row.get('slug','')
        if row.get('jpeg') or row.get('img') or row.get('provider') or slug=='the-big-bang-theory':continue
        if not re.fullmatch('[a-z0-9-]+',slug):continue
        try:row['img']=picture(get('/shows/'+slug+'?extended=images'))
        except (Unavailable,OSError,ValueError,TypeError):continue

def releases(get,queue,now,hidden=None):
    start=(now.date()-dt.timedelta(days=13)).isoformat()
    recent=get('/calendars/my/shows/'+start+'/14')
    byid={r.get('slug'):r for r in queue}
    if hidden is None:
        hidden=exclusions(get)
    found=[];checked=set()
    for event in sorted(recent,key=lambda x:x['first_aired'],reverse=True):
        show=event['show'];slug=show['ids']['slug'];ep=event['episode']
        if show['ids']['trakt'] in hidden or not slug or not ep['season'] or not ep['number'] or not 0<stamp(event['first_aired'])<=now.timestamp():continue
        row=byid.get(slug)
        if row:
            if (row.get('season'),row.get('episode'))==number(ep):row['fresh']=event['first_aired'][:10]
            continue
        if slug in checked or len(checked)>=8:continue
        checked.add(slug)
        nxt=get('/shows/%d/progress/watched?specials=false&extended=full'%show['ids']['trakt']).get('next_episode')
        if not nxt or number(nxt)!=number(ep):continue
        detail=get('/shows/%d?extended=full,images'%show['ids']['trakt'])
        found.append((detail,{'fresh':event['first_aired'][:10],'season':ep['season'],'episode':ep['number']}))
    return found

def build(get,queue,seen,now,previous,cache,activity=False,hidden=None,stremio=None):
    seeds=[r for r in queue if r.get('slug') and not r.get('provider') and re.fullmatch('[a-z0-9-]+',r['slug'])]
    # Sample the front and middle of the queue, rotating the fourth seed.
    tail=seeds[5:]
    seeds=seeds[:5:2]+(tail[now.toordinal()%len(tail):][:1] if tail else [])
    cover_queue(get,queue)
    used={key(r['name']) for r in queue}
    groups=[]
    try:
        new=releases(get,queue,now,hidden)
    except (Unavailable,OSError,ValueError,KeyError,TypeError):new=[]
    if stremio is not None:
        from stremio_sources import add_sources
        # Playback availability can enrich a Trakt card. Calendar releases stay in Discovery.
        add_sources(queue,[],stremio)
    if new:groups.append(('',new))
    for seed in seeds:
        try: related=get('/shows/'+seed['slug']+'/related?extended=full,images&limit=20')
        except (Unavailable,OSError,ValueError):continue
        candidates=[]
        for t in related:
            if not t.get('title') or not t.get('aired_episodes') or len(t['title'])>50:continue
            if digest(t['title']) in seen or digest(t['ids'].get('slug') or '') in seen:continue
            if key(t['title']) not in used:candidates.append((t,{}))
        groups.append((seed['name'],candidates[:18]))
    # Bound public lookups and avoid rechecking the same listings on every play.
    deadline=time.monotonic()+70
    checked=set()
    result=[];counts={}
    for seed,items in groups:
        cards=[]
        for t,extra in items:
            ident=str(t['ids'].get('tmdb') or '')
            if not ident.isdigit() or key(t['title']) in used:continue
            if ident not in cache and ident not in checked and time.monotonic()<deadline:
                checked.add(ident)
                services=lookup(ident)
                if services is not None:cache[ident]=services
                time.sleep(.28)
            services=cache.get(ident,[])
            if not services or key(t['title']) in used:continue
            offer=min(services,key=lambda s:counts.get(s.split(':')[0],0))
            service,_,title_id=offer.partition(':')
            if seed and sum(c['service']==service for c in cards)>=3:continue
            desc=' '.join((t.get('overview') or '').split())
            if len(desc)>118:desc=desc[:115].rsplit(' ',1)[0]+'…'
            cards.append(dict(name=t['title'],service=service,summary=desc,img=picture(t),**extra))
            if t['ids'].get('trakt'):
                cards[-1].update(trakt=t['ids']['trakt'],type='show',score=t.get('rating'))
            if title_id and service in ('netflix','prime','apple'):cards[-1][service]=title_id
            counts[service]=counts.get(service,0)+1
            used.add(key(t['title']))
            if len(cards)==5:break
        if cards:result.append(dict(seed=seed,cards=cards))
    if activity:
        prior={g['seed']:{c['name']:n for n,c in enumerate(g['cards'])} for g in previous}
        for g in result:
            order=prior.get(g['seed'],{})
            g['cards'].sort(key=lambda c:order.get(c['name'],99))
    if not result:
        for group in previous:
            if group['seed'] not in [s['name'] for s in seeds]:continue
            cards=[c for c in group['cards'] if digest(c['name']) not in seen and key(c['name']) not in used]
            if cards:result.append(dict(seed=group['seed'],cards=cards))
    images([c for g in result for c in g['cards']])
    return result

def fit(data):
    # The TV accepts 2.8 MB. Preserve all titles and launch metadata first.
    cards=[c for g in data.get('collections',[]) for c in g['cards']]
    size=len(json.dumps(data).encode())
    for row in reversed(data['picks']+cards):
        if size<2670000:break
        size-=len(row.pop('jpeg',''))
    return data


def streaming(services, charts, suggestions, popular, additions, today):
    """Build shelves only from confirmed IT offers. A release year is never an addition date."""
    enabled=list(dict.fromkeys(s for s in services if s in SERVICES.values()))
    def recent(value, days):
        try:
            return 0 <= (today-dt.date.fromisoformat(value)).days <= days
        except (ValueError,TypeError):
            return False

    def named(row):
        return (isinstance(row, dict) and row.get('type') in ('movie','show')
                and isinstance(row.get('name'),str) and 0 < len(row['name'].strip()) <= 160)

    def unique(rows):
        result={}
        for row in rows:
            if not named(row) or type(row.get('trakt')) is not int or row['trakt'] <= 0:
                continue
            identity=(row['type'],row['trakt'])
            offers=[s for s in row.get('offers') or [] if isinstance(s,str) and s.split(':')[0] in enabled]
            if offers:
                card=result.setdefault(identity,dict(row,offers=[]))
                card['offers']=list(dict.fromkeys(card['offers']+offers))
        return list(result.values())

    official=[]
    if 'netflix' in enabled:
        for kind in ('movie','show'):
            rows=[r for r in charts if named(r) and r['type']==kind and recent(r.get('week'),14)
                  and type(r.get('rank')) is int and 1<=r['rank']<=10
                  and re.fullmatch('[0-9]{7,9}',str(r.get('netflix',''))) and r.get('name')]
            week=max((r['week'] for r in rows),default=None)
            seen=set()
            for row in sorted(rows,key=lambda r:r['rank']):
                if row['week']==week and row['rank'] not in seen:
                    seen.add(row['rank'])
                    official.append(dict(row,offers=['netflix:'+str(row['netflix'])]))
    # Only the named provider's dated addition counts, even on multi-service titles.
    releases={}
    for row in additions:
        if (not named(row) or not recent(row.get('added'),30)
                or not isinstance(row.get('source'),str) or not row['source'].strip()):
            continue
        for card in unique([row]):
            card['offers']=[s for s in card['offers'] if s.split(':')[0]==row.get('provider')]
            if card['offers']:
                identity=(card['type'],card['trakt'],card['provider'])
                if identity not in releases or releases[identity]['added'] < card['added']:
                    releases[identity]=card
    return dict(services=enabled, charts=official, suggestions=unique(suggestions),
                popular=unique(popular), additions=sorted(releases.values(),key=lambda r:r['added'],reverse=True))
