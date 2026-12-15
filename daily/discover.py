"""Build discovery pages without sharing viewing history with listing sites."""
import datetime as dt,html,json,re,subprocess,time
from urllib.parse import urlsplit,parse_qs
from source import key,digest,images
from trakt_api import stamp,number,Unavailable,exclusions

SERVICES={'disneyplus.com':'disney','netflix.com':'netflix','primevideo.com':'prime',
          'hbomax.com':'max','max.com':'max','tv.apple.com':'apple','nowtv.it':'now',
          'raiplay.it':'rai','mediasetinfinity.mediaset.it':'mediaset'}

def watched(get):
    seen=set()
    for kind in ('show','movie'):
        for page in range(1,41):
            rows=get('/sync/watched/%ss?extended=noseasons&limit=250&page=%d'%(kind,page))
            for row in rows:
                t=row[kind]
                for v in (t['title'],t['ids'].get('slug')):
                    if v:seen.add(digest(v))
            if len(rows)<250:break
        else:raise ValueError('incomplete watched catalog')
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

def picture(show):
    if not isinstance(show,dict):return None
    art=(show.get('images') or {}).get('fanart') or []
    if art and re.fullmatch(r'media\.trakt\.tv/shows/\d+/(?:medium|thumb)/fanart\.webp',art[0]):
        return 'https://'+art[0]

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
        posters=(item.get('images') or {}).get('poster') or []
        poster=next((x for x in posters if isinstance(x,str) and re.fullmatch(
            r'media\.trakt\.tv/(?:movies|shows)/\d+/(?:medium|thumb)/poster\.webp',x)),None)
        tmdb=ids.get('tmdb')
        result.append(dict(name=title,type=kind,trakt=ident,year=item.get('year'),
                           tmdb=tmdb if type(tmdb) is int and tmdb>0 else None,
                           poster='https://'+poster if poster else None))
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
        previous_size=len(queue)
        add_sources(queue,new,stremio)
        art={show['ids']['slug']:picture(show) for show,_ in new}
        for row in queue[previous_size:]:
            if art.get(row['slug']):
                row['img']=art[row['slug']]
        used.update(key(row['name']) for row in queue)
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
