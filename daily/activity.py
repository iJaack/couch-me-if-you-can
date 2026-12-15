"""Order Trakt progress by changes since the last sync."""
import hashlib
from source import key

def signature(t):
    return hashlib.sha256((key(t['name'])+'|'+str(t.get('season'))+'|'+str(t.get('episode'))+'|'+str(t.get('progress',''))).encode()).hexdigest()

def sort_activity(trakt,prior):
    queue={}
    for t in trakt:
        k=key(t['name'])
        if k and k not in queue:queue[k]=t.copy()
    positions={v:i for i,v in enumerate(prior)}
    ordered=sorted(queue.values(),key=lambda t:positions.get(signature(t),-1))
    return ordered[:12],[signature(t) for t in ordered]
