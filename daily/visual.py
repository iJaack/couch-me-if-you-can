"""Local fallback for muted, temporary Ardia service tabs. No captured text logs."""
import json,re,subprocess
from pathlib import Path
from local_settings import setting
import paths
APP=paths.helper('LettoVision',Path.home()/'Applications/Letto Vision.app/Contents/MacOS/LettoVision')
HEADING=re.compile(r'^(?:continue watching|keep watching|resume watching|continua a guardare|continua la visione|riprendi a guardare|riprendi la visione|continua a vedere|prosegui la visione)(?: (?:for|per) (.+))?$',re.I)
BLOCK=re.compile(r"^(?:accedi|sign in|log in|chi guarda|chi sta guardando|who.s watching|seleziona (?:un |il )?profilo|choose a profile)[?!. ]*$",re.I)
MARK=re.compile(r'\b(?:S(?:eason|tagione)?\s*\d{1,3}[\s.:,·•-]*E(?:pisode|pisodio|p)?\s*\d{1,4}|\d+\s*(?:min(?:utes?)?|minuti)\s+(?:remaining|rimanenti))\b',re.I)
STOP=re.compile(r'^(?:popular|trending|top 10|recommend|because you|more like|my list|new releases|novità|consigliati|la mia lista|i più|perché hai|scelti per)',re.I)

def parse(lines,confirmed=False):
    lines=sorted((dict(l,text=' '.join(l['text'].split()).strip(' ›>')) for l in lines if l['confidence']>=.65),key=lambda l:l['y'])
    viewer=setting('streaming_profile').casefold()
    blocked=setting('blocked_streaming_profile').casefold()
    if not viewer:return 'unconfirmed profile',[]
    if any(BLOCK.fullmatch(l['text']) or (blocked and l['text'].rstrip('?!. ').casefold()==blocked) for l in lines):return 'login or picker',[]
    shelf=next((l for l in lines if HEADING.fullmatch(l['text']) and l['x']<.38),None)
    if not shelf:return 'no visible shelf',[]
    name=HEADING.fullmatch(shelf['text'])[1]
    if name and name.casefold()!=viewer:return 'other viewer',[]
    if not (confirmed or name or any(l['text'].casefold()==viewer and l['y']<min(.16,shelf['y']) and l['x']>.5 for l in lines)):
        return 'unconfirmed profile',[]
    start=shelf['y']+shelf['h']*.7
    end=start+.36
    band=[]
    for l in lines:
        if l['y']<start:continue
        if l['y']>end or (l['x']<.32 and STOP.match(l['text'])):break
        if l['confidence']>=.8:band.append(l)
    result=[]
    for l in sorted(band,key=lambda a:a['x']):
        mark=MARK.search(l['text'])
        if not mark:continue
        title=l['text'][:mark.start()].rstrip(' ,.:·|-')
        if not title:
            above=[a for a in band if .008<l['y']-a['y']<.087 and abs(a['x']-l['x'])<.035 and not MARK.search(a['text']) and a['w']<.35]
            if len(above)!=1:continue
            title=above[0]['text']
        if not 2<=len(title)<=85 or not any(c.isalpha() for c in title):continue
        if re.fullmatch(r'play|resume|watch|riproduci|riprendi|guarda|details|info|episode|episodio',title,re.I):continue
        result.append(dict(name=title,progress=mark[0]))
    return ('ok' if result else 'no readable progress'),result

def capture(site,check,confirmed):
    if site not in ('prime','apple','netflix','disney') or not APP.is_file():return 'unavailable',[]
    tab=check()
    if not tab.get('muted') or not tab['active'] or tab['profile']!='default' or tab['loading']:return 'busy',[]
    try:
        proc=subprocess.run([APP,site,tab['id']],capture_output=True,timeout=22)
        if proc.returncode:return {2:'screen permission',3:'changed',4:'window unavailable'}.get(proc.returncode,'unavailable'),[]
        if check()['id']!=tab['id']:return 'changed',[]
        return parse(json.loads(proc.stdout),confirmed)
    except (OSError,ValueError,subprocess.TimeoutExpired):return 'unavailable',[]
