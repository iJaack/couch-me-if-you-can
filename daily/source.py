from pathlib import Path
from urllib.parse import quote
from local_settings import setting
import subprocess,json,re,io,base64,unicodedata,concurrent.futures,hashlib
from PIL import Image,ImageOps
import paths
ROOT=paths.DATA
def browse(*args,code=None):
    return subprocess.run(['ardia','browse',*args],cwd=ROOT,input=code,check=True,text=True,capture_output=True,timeout=105).stdout
def read_trakt():
    if (ROOT/'trakt-api.enabled').is_file():
        import trakt_api
        return trakt_api.read()
    return read_browser()

def read_browser():
    username=setting('trakt_username')
    display=setting('trakt_display_name')
    if not username or not display:raise ValueError('Configure the Trakt username and display name before reading browser progress')
    progress='users/'+quote(username,safe='')+'/progress'
    prefix='const lettoTraktProfile='+json.dumps(dict(path='/'+progress,display=display))+';\n'
    def read(path,script,prefix=''):
        browse('open','https://app.trakt.tv/'+path,'--read')
        result=browse('script',code=prefix+(paths.CODE/script).read_text())
        return json.loads(next(l for l in result.splitlines() if l.startswith(('[{','{'))))
    try:
        queue=read(progress,'progress.js',prefix)
        history=read('history','history.js')
        if not queue or not history:raise ValueError('incomplete history')
        return queue,history
    finally:
        browse('close')
def key(name):
    text=unicodedata.normalize('NFKD',name.lower()).encode('ascii','ignore').decode()
    text=re.sub(r'[- (](19|20)\d\d\)?$','',text)
    return re.sub('[^a-z0-9]','',text)
def digest(name):return hashlib.sha256(key(name).encode()).hexdigest()
def get(url):
    return subprocess.check_output(['curl','--proto','=https','--max-time','15','-fsS','--max-filesize','4000000',url],stderr=subprocess.DEVNULL)
def art(row):
    url=row.pop('img',None)
    if not url or not re.fullmatch(r'https://(media\.trakt\.tv/shows/\d+/(?:medium|thumb)/fanart\.webp|dnm\.nflximg\.net/api/[\w./?=%&-]+)',url):return
    try:
        im=Image.open(io.BytesIO(get(url)))
        if im.width*im.height>8000000:return
        out=io.BytesIO()
        frame=ImageOps.fit(im.convert('RGB'),(768,432))
        if row.get('netflix') and row.get('rank'):
            # Both Top 10s share the TV's 600k state budget with the rest of the library.
            for size in ((320,180),(224,126)):
                thumb=io.BytesIO()
                frame.resize(size,Image.Resampling.LANCZOS).save(thumb,'JPEG',quality=72,optimize=True)
                if thumb.tell()<=13500:
                    row['chart_jpeg']=base64.b64encode(thumb.getvalue()).decode()
                    break
        frame.save(out,'JPEG',quality=74,optimize=True)
        if out.tell()<110000:row['jpeg']=base64.b64encode(out.getvalue()).decode()
    except Exception:pass
def discovery():
    decoder=json.JSONDecoder()
    def parse(part):return decoder.raw_decode(part.replace(chr(92)+"'","'"))[0]
    found={}
    for path in ['/tv','']:
        try:html=get('https://www.netflix.com/tudum/top10/italy'+path).decode()
        except Exception:continue
        for part in html.split('"top10":')[1:]:
            try:
                meta=parse(part)
                video=parse(part.split('"top10Video":',1)[1])
                target=part.split('"displayVideo":',1)[1].split('"promoVideo',1)[0]
                ids=re.findall('"videoId":([0-9]{7,9})',target)
                if '"isAvailable":true' not in target or not ids:continue
                name=(video.get('parentShow') or video)['title']
                if not name or len(name)>85:continue
                image=re.findall(r'"url":"(https://dnm.nflximg.net/[^"]+?\.jpg[^"]*)"',part.split('"top10Video":')[0])
                rank=meta.get('rank', meta.get('weeklyRank'))
                if type(rank) is not int or not 1<=rank<=10:continue
                kind='show' if path else 'movie'
                found.setdefault((kind,meta['weekEndDate'],rank),{'rank':rank,'type':kind,'name':name,'netflix':ids[-1],'year':video.get('releaseYear'),'week':meta['weekEndDate'],'img':image[-1] if image else None})
            except (AttributeError,TypeError,KeyError,ValueError,IndexError):continue
    return list(found.values())
def images(rows):
    with concurrent.futures.ThreadPoolExecutor(4) as pool:list(pool.map(art,rows))
