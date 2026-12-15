"""Public listings only. No account data, add-ons or stream URLs."""
import base64,datetime as dt,io,json,re,subprocess
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo
from PIL import Image,ImageOps
from source import digest
ROME=ZoneInfo('Europe/Rome')
# Local LCN -> Tivù La Guida channel, keyed by station name in their directory.
CHANNELS={1:42,2:43,3:44,4:155,5:145,6:148,7:149,8:279,9:140,21:89,24:106,34:273,35:253,39:25,54:132,58:88}
def fetch(url):
    return subprocess.check_output(['/usr/bin/curl','-q','--proto','=https','--proto-redir','=https','-fsSL','--max-time','8','--max-filesize','3500000',url],timeout=10,stderr=subprocess.DEVNULL)
def epoch(s):
    return int(dt.datetime.strptime(s,'%d-%m-%Y %H:%M').replace(tzinfo=ROME).timestamp())
def events(data,now):
    rows=[]
    for e in data['events']:
        try:
            a,b=epoch(e['date_start']),epoch(e['date_end'])
            title=' '.join(e['program']['title'].split())[:110]
            if title and a<b and b>now and a<now+36*3600:rows.append([a,b,title])
        except (ValueError,TypeError,KeyError,AttributeError):continue
    return rows
def guide(now,old):
    stamp=int(now.timestamp())
    day=now.astimezone(ROME).date()
    def one(pair):
        number,channel=pair
        known={x[0]:x for x in old.get(str(number),[]) if x[1]>stamp}
        for offset in ((-1,0) if now.astimezone(ROME).hour<6 else (0,1)):
            date=day+dt.timedelta(days=offset)
            try:
                raw=fetch('https://services.tivulaguida.it/api/epg/channels/%s/date/%s'%(channel,date))
                for row in events(json.loads(raw),stamp):known[row[0]]=row
            except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):continue
        return str(number),sorted(known.values())[:80]
    with ThreadPoolExecutor(4) as pool:return dict(pool.map(one,CHANNELS.items()))
def cinema(seen):
    rows=[]
    for kind in ('movie','series'):
        try:items=json.loads(fetch('https://v3-cinemeta.strem.io/catalog/'+kind+'/top.json'))['metas']
        except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):continue
        for item in items:
            title=item.get('name','')
            ident=item.get('imdb_id','')
            if not title or len(title)>48 or digest(title) in seen or not re.fullmatch('tt[0-9]{7,10}',ident):continue
            if 'adult' in str(item.get('genres',[])).lower():continue
            row=dict(name=title,kind=kind,summary=' '.join((item.get('description') or '').split())[:116])
            try:
                raw=fetch('https://images.metahub.space/background/medium/'+ident+'/img')
                im=Image.open(io.BytesIO(raw))
                if im.width*im.height>8000000:continue
                buf=io.BytesIO()
                ImageOps.fit(im.convert('RGB'),(560,315)).save(buf,'JPEG',quality=69)
                if buf.tell()<75000:row['jpeg']=base64.b64encode(buf.getvalue()).decode()
            except (OSError,ValueError,subprocess.SubprocessError):pass
            rows.append(row);seen.add(digest(title))
            if sum(c['kind']==kind for c in rows)>=3:break
    return rows
def supplement(data,now,read,save,refresh=True):
    cache=read('extras.json',{})
    stamp=int(now.timestamp())
    if refresh and stamp-cache.get('at',0)>=6*3600:
        cache['guide']=guide(now,cache.get('guide',{}))
        cache['at']=stamp
    used={digest(c['name']) for c in data['up']+data['picks']}
    used.update(digest(c['name']) for g in data.get('collections',[]) for c in g['cards'])
    used.update(read('seen.json',[]))
    day=now.date().isoformat()
    if refresh and cache.get('day')!=day:
        cards=cinema(used.copy())
        if cards:cache.update(day=day,cinema=cards)
    if refresh:save('extras.json',cache)
    data['guide']=cache.get('guide',{})
    data['cinema']=[dict(c) for c in cache.get('cinema',[]) if digest(c['name']) not in used]
    size=len(json.dumps(data).encode())
    cards=[c for g in data.get('collections',[]) for c in g['cards']]
    for c in reversed(cards+data['picks']+data['cinema']):
        if size<2660000:break
        size-=len(c.pop('jpeg',''))
    return data
