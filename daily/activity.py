"""Resolve a current queue from provider progress and changes since the last sync."""
import hashlib
from source import key

def signature(t):
    return hashlib.sha256((key(t['name'])+'|'+str(t.get('season'))+'|'+str(t.get('episode'))+'|'+str(t.get('progress',''))).encode()).hexdigest()

def sort_activity(trakt,provider,observations,prior,today):
    # Manual tracking wins. Keep provider-only rewatches, never stale alternates.
    queue={}
    for t in trakt+provider:
        k=key(t['name'])
        if k and k not in queue:queue[k]=t.copy()
    changed=[t for t in queue.values() if prior and signature(t) not in prior]
    positions={v:i for i,v in enumerate(prior)}
    rest=sorted((t for t in queue.values() if t not in changed),key=lambda t:positions.get(signature(t),999))
    recent=[t for t in observations if t['date']<=today<t['until'] and key(t['name']) not in queue]
    # Persist order so a change still outranks an older observation on the next day.
    current=changed+recent+rest
    ordered=sorted(current,key=lambda t: -1 if t in changed else positions.get(signature(t),999))
    return ordered[:12],[signature(t) for t in ordered]
