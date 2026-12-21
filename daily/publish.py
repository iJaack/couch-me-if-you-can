"""Render provider metadata for Home 1.2.4 without altering Trakt progress."""
import json,base64,ipaddress,re
from pathlib import Path
from source import key,ROOT
def render(data):
    payload=dict(data,up=[])
    config=ROOT/'lan-cache.json'
    if config.is_file():
        try:
            c=json.loads(config.read_text())
            host=ipaddress.IPv4Address(c['lan'])
            if host.is_private and re.fullmatch(r'[0-9a-f]{48}',c['token']):
                payload['cacheBase']=f"http://{host}:19187/{c['token']}"
        except (OSError,ValueError,TypeError,KeyError):
            pass
    for item in data['up']:
        t=item.copy()
        t.pop('imdb',None)
        if payload.get('cacheBase'):
            t['cacheLookup']='|'.join(str(item.get(k) or '') for k in ('slug','season','episode','name'))
        if key(t['name'])=='thegildedage' and (ROOT/'gilded.jpg').exists():
            t['jpeg']=base64.b64encode((ROOT/'gilded.jpg').read_bytes()).decode()
        if t.get('provider') and t.get('episode'):
            name=t['name']
            info='S%d E%d'%(int(t['season']),int(t['episode']))
            if t.get('alternate'):info+=' · Trakt '+t['alternate']
            t['name']=name+' · '+info if len(name)+len(info)<100 else name
        t.pop('alternate',None)
        payload['up'].append(t)
    from live_feed import channels
    live = channels(ROOT, data.get('guide', {}))
    if live:
        raw = json.dumps(dict(payload, liveChannels=live), separators=(',', ':'), ensure_ascii=False).encode()
        if len(raw) <= 2800000:
            return raw
    return json.dumps(payload,separators=(',',':'),ensure_ascii=False).encode()
