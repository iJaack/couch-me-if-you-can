"""Public Italian catalog lookups. Keep episode identifiers separate from URLs."""
import json,re,subprocess,unicodedata

NETFLIX={'lupin':'80994082','ranma1-2':'81171925','minimum-wage-2026':'82193667'}
RINGS='the-lord-of-the-rings-the-rings-of-power'

def fetch(url):
    return subprocess.check_output(['/usr/bin/curl','-q','-fsS','--max-time','7',
        '--max-filesize','5000000',url],timeout=9,stderr=subprocess.DEVNULL).decode()

def normal(s):
    return ''.join(c for c in unicodedata.normalize('NFKD',s.casefold()) if c.isalnum())

def netflix(page,slug,s,e,title):
    # Trakt groups the first two parts of Lupin together. Ranma uses absolute numbers.
    if slug=='lupin':
        part={1:1,2:3,3:4}.get(s)
        if s==1 and e>5:part,e=2,e-5
        if not part:return
    elif s!=1:return
    matches=set()
    for block in page.split('"__typename":"Season",')[1:]:
        data,sep,labels=block.partition('"numberLabelV2":"')
        if not sep:continue
        label=labels.split('"')[0].replace(r'\x20',' ')
        if slug=='lupin' and label!='Part '+str(part):continue
        if slug=='minimum-wage-2026' and label!='Season 1':continue
        for node in data.split('"__typename":"Episode",')[1:]:
            item=json.JSONDecoder().raw_decode('{'+re.sub(r'\\x([a-fA-F0-9]{2})',r'\\u00\1',node))[0]
            if item['number']==e and normal(title) and normal(item['title'])==normal(title):
                matches.add(str(item['videoId']))
    if len(matches)==1:return matches.pop()

def prime(page,e):
    data=json.JSONDecoder().raw_decode(page[page.index('"detail":{"amzn1.dv.gti.')+9:])[0]
    season=data.get('amzn1.dv.gti.8c43a805-f19b-4642-b474-7494b7759e80',{})
    if season.get('seasonNumber')!=3:return
    ids=[k for k,v in data.items() if v.get('titleType')=='episode' and v.get('episodeNumber')==e]
    if len(ids)==1:return ids[0]

def resolve(queue):
    for row in queue:
        title=row.pop('episodeTitle',None)
        row.pop('target',None)
        slug=row.get('slug')
        if row.get('provider') or not row.get('episode'):continue
        try:
            s,e=row['season'],row['episode']
            if slug in NETFLIX and title:
                page=fetch('https://www.netflix.com/it-en/title/'+NETFLIX[slug])
                video=netflix(page,slug,s,e,title)
            elif slug==RINGS and s==3:
                video=prime(fetch('https://www.primevideo.com/-/it/detail/0NGJWN4I3V9O8AY50RRY31MQV4'),e)
            else:continue
            if video:row['target']=[slug,s,e,video]
        except (OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError,IndexError,AttributeError):
            continue
