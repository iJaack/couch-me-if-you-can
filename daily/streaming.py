"""Read only profile-confirmed service rows. Native labels require progress evidence."""
import json,re,subprocess,time
from pathlib import Path
import temporary,visual
from source import key
import paths
READER=paths.helper('LettoStreamingReader',Path.home()/'Applications/Letto Streaming Reader.app/Contents/MacOS/LettoStreamingReader')
EPISODE=re.compile(r'\bS(?:eason|tagione)?\s*(\d{1,3})[\s.:,·•-]*E(?:pisode|pisodio|p)?\s*(\d{1,4})\b',re.I)
def cards(site,items,native=False):
    found={}
    for item in items[:12]:
        name=item['name'].strip()
        progress=item.get('progress','').strip()
        if native:
            name=re.sub(r'^(?:resume|watch|play|riproduci|riprendi|guarda)\s*[: ]\s*','',name,flags=re.I)
            mark=EPISODE.search(name) or re.search(r'\b\d+\s*(?:min(?:utes?)?|minuti)\s+(?:remaining|rimanenti)\b',name,re.I)
            if not mark:continue
            progress=mark[0]
            name=name[:mark.start()].rstrip(' ,.-:·•|')
        k=key(name)
        if not k or len(name)>85 or any(ord(x)<32 for x in name) or k in found:continue
        row=dict(name=name,provider=site,slug='provider-'+site,progress=progress[:60])
        m=EPISODE.search(progress)
        if m and int(m[2])>0:row.update(season=int(m[1]),episode=int(m[2]))
        match=re.search(r'/(?:title|watch)/(\d{7,9})(?:/|$)',item.get('path',''))
        if site=='netflix' and match:row['netflix']=match[1]
        found[k]=row
    return list(found.values())[:8]

def native(site,url):
    if not READER.is_file() or subprocess.run([str(READER),'--ready'],timeout=5).returncode:
        return 'reader unavailable',[]
    with temporary.temporary(url,True) as check:
        state='no row'
        confirmed=False
        for delay in (4,3,4,5,6):
            time.sleep(delay)
            if not temporary.idle():return 'busy',[]
            if check()['loading']:continue
            try:data=json.loads(temporary.run(str(READER),site))
            except subprocess.CalledProcessError as e:
                if e.returncode in (3,4):
                    state='page unavailable'
                    continue
                return 'reader unavailable',[]
            check()
            state=data['state']
            if state=='login or picker':return state,[]
            confirmed=state in ('ok','no row')
            if state=='unconfirmed profile' and delay>=5:break
            if state=='ok':
                rows=cards(site,[{'name':s} for s in data['links']],True)
                if rows:return 'ok',rows
                state='no readable progress'
        if state in ('no row','unconfirmed profile','no readable progress') and temporary.idle():
            result,items=visual.capture(site,check,confirmed)
            if result=='ok':
                rows=cards(site,items)
                if rows:return 'ok',rows
        return state,[]
