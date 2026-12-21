from source import browse,ROOT
import streaming
import json,re,time
from local_settings import setting
import temporary
from urllib.parse import urlparse
import paths
sites={'max':'https://play.hbomax.com/home','netflix':'https://www.netflix.com/browse','disney':'https://www.disneyplus.com/it-it/home','prime':'https://www.primevideo.com/','apple':'https://tv.apple.com/it','now':'https://www.nowtv.it/','rai':'https://www.raiplay.it/','mediaset':'https://mediasetinfinity.mediaset.it/','dazn':'https://www.dazn.com/it-IT/home','stremio':'https://web.stremio.com/','youtube':'https://www.youtube.com/','twitch':'https://www.twitch.tv/'}
def scan(site):
    url=sites[site]
    if site=='max':return 'native reader',[]
    if not temporary.idle():return 'busy',[]
    try:
        # Ardia on the mini uses WebKit for these four signed-in homepages.
        if site in ('netflix','disney','prime','apple'):
            return streaming.native(site,url)
        with temporary.temporary(url) as check:
            for _ in range(12):
                time.sleep(.5)
                tab=check()
                if tab.get('page')=='loaded' and not tab['loading']:break
            else:return 'timeout',[]
            state,rows=extract(site,url,tab)
            check()
        return state,rows
    except RuntimeError as err:
        if str(err)=='changed':return 'redirect or login',[]
        raise

def extract(site,url,tab):
    try:
        browse('tab',tab['id'])
        script=(paths.CODE/'rows.js').read_text()
        profiles={'LETTO_EXPECTED_VIEWER':setting('streaming_profile'),'LETTO_BLOCKED_VIEWER':setting('blocked_streaming_profile')}
        script=re.sub(r'LETTO_(?:EXPECTED|BLOCKED)_VIEWER',
                      lambda marker:re.escape(profiles[marker[0]]).replace('/','\\/') or '(?!)',script)
        value=browse('script',code=script)
        data=json.loads(next(l for l in value.splitlines() if l.startswith('{')))
        domain=urlparse(url).hostname
        if data['origin']!=domain:return 'redirect',[]
        if data['state']!='ok':return data['state'],[]
        rows=streaming.cards(site,data.get('rows',[]))
        return ('ok' if rows else 'unreadable'),rows
    except Exception:return 'unavailable',[]
    finally:
        try:browse('close')
        except Exception:pass
def collect():
    states={};rows=[]
    # Manual Trakt mode needs only the already captured HBO fallback.
    for site in ('max',):
        state,items='unavailable',[]
        file=ROOT/('visible-'+site+'.json')
        if file.exists():
            captured=json.loads(file.read_text())
            if time.time()-captured['at']<24*3600 and not items:
                state,items='ok',captured['rows']
            elif time.time()-captured['at']>3*86400:file.unlink()
        states[site]=state
        rows+=items
        if __name__=='__main__':print(site,state,len(items),flush=True)
    return states,rows
if __name__=='__main__':collect()
