"""One temporary Ardia tab at a time. Never navigate an existing tab."""
import json,re,subprocess,time
from pathlib import Path
from contextlib import contextmanager
import paths
ROOT=paths.DATA
# The bundled reader replaces the slower swift script when the Mac app provides it.
READER=paths.helper('LettoReader',paths.CODE.parent/'ios/Server/Helpers/LettoReader/main.swift')
def reader(*args):
    return [str(READER),*args] if READER.suffix!='.swift' else ['/usr/bin/swift',str(READER),*args]
def run(*args):
    return subprocess.run(args,capture_output=True,text=True,timeout=12,check=True).stdout
def tabs():
    return json.loads(run('ardia','call','tabs.list','--json'))
def idle():
    data=run('ioreg','-c','IOHIDSystem','-d','1','-r')
    match=re.search(r'"HIDIdleTime" = (\d+)',data)
    return bool(match and int(match[1])>60*10**9 and
                run('osascript','-l','JavaScript','-e','ObjC.import("AppKit"); $.NSWorkspace.sharedWorkspace.frontmostApplication.localizedName.js').strip()!='Ardia')
@contextmanager
def temporary(url,show=False):
    before=tabs()
    original=[t for t in before if t['active'] and t['profile']=='default']
    if len(original)!=1 or any(t['playingAudio'] for t in before) or (show and not idle()):
        raise RuntimeError('busy')
    prior=original[0]['id']
    response=json.loads(run('ardia','tabs','open','--profile','default','--json',url))
    tid,=response['results'][0]['tabs']
    if tid in {t['id'] for t in before} or not tid.startswith('tab-'):raise RuntimeError('ownership')
    silent=show and url!='https://www.hbomax.com/'
    def check():
        t=next(t for t in tabs() if t['id']==tid)
        if t['profile']!='default' or t['active']!=show or (t['playingAudio'] and not t.get('muted')) or t['url'].rstrip('/')!=url.rstrip('/'):
            raise RuntimeError('changed')
        return t
    try:
        if silent:
            run('ardia','tabs','mute',tid)
            if not any(t['id']==tid and t.get('muted') for t in tabs()):raise RuntimeError('mute failed')
        if show:
            if not idle() or not any(t['id']==prior and t['active'] for t in tabs()):raise RuntimeError('busy')
            run('ardia','tabs','activate',tid)
        yield check
    finally:
        current=tabs()
        own=next((t for t in current if t['id']==tid),None)
        if own and not own['pinned'] and (not own['playingAudio'] or own.get('url')==url) and (show or not own['active']):
            if show and own['active'] and any(t['id']==prior for t in current):
                run('ardia','tabs','activate',prior)
            run('ardia','tabs','close',tid)
            if any(t['id']==tid for t in tabs()):raise RuntimeError('cleanup')
def parse(links):
    rows=[]
    for label in links[:12]:
        m=re.match(r'Watch (.+?)\. Season (\d+), Episode (\d+)(?:[.:]|$)',label)
        movie=re.match(r'Watch (.+?)\. \d+ of \d+\.',label)
        if m:row=dict(name=m[1],season=int(m[2]),episode=int(m[3]))
        elif movie:row=dict(name=movie[1])
        else:continue
        left=re.search(r'(?:(\d+) h )?(\d+) min remaining',label)
        if left:row['minutes']=60*int(left[1] or 0)+int(left[2])
        rows.append(row)
    return rows
def capture():
    with temporary('https://www.hbomax.com/',True) as check:
        for i in range(10):
            time.sleep(1)
            if check()['loading']:continue
            if not idle():raise RuntimeError('busy')
            try:
                cmd=reader()
                rows=parse(json.loads(run(*cmd)))
                check()
                if rows:return rows
                if i>=2:run(*cmd,'--scroll')
            except subprocess.CalledProcessError as e:
                if e.returncode not in (4,6,7,8):raise
    return []

def personal(rows,previous):
    # WebKit hides the profile name. Require continuity with the confirmed row.
    known={x['name'].casefold() for x in previous}
    return bool(known.intersection(x['name'].casefold() for x in rows))

def preflight(force=False):
    import fcntl
    from refresh import read,now
    from resume import record
    with open(ROOT/'capture.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=read('visible-max.json',{})
        if not force and now().timestamp()-old.get('at',0)<6*3600:return 'recent'
        if not idle():return 'busy'
        run(*reader('--ready'))
        rows=capture()
        previous=old.get('rows',[]) or read('resume.json',{}).get('max',[])
        if not rows or not personal(rows,previous):return 'unconfirmed'
        record('max',rows)
        return 'saved'
if __name__=='__main__':
    try:print(preflight())
    except Exception as e:print('skipped',type(e).__name__)
