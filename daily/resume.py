"""Receive visible, user-authorized Continue Watching rows from the Mac UI."""
import json,sys,datetime as dt,re
from refresh import save,now,read
from source import key
from providers import sites
def record(site,items):
    if site not in sites or not isinstance(items,list) or not 1<=len(items)<=12:raise ValueError('invalid source')
    result=[]
    for item in items:
        name=item['name'].strip()
        if not name or len(name)>85 or any(ord(c)<32 for c in name):raise ValueError('invalid name')
        r={'provider':site,'name':name,'slug':'provider-'+site,'progress':''}
        if site=='max' and key(name)=='thebigbangtheory':r['slug']='the-big-bang-theory'
        if 'episode' in item:
            s,e=int(item['season']),int(item['episode'])
            if not (0<=s<1000 and 1<=e<10000):raise ValueError('invalid episode')
            r.update(season=s,episode=e,progress='S%d E%d'%(s,e))
        if type(item.get('minutes')) is int and 0<=item['minutes']<600:
            r['progress']+=' '+str(item['minutes'])+'m'
        result.append(r)
    save('visible-'+site+'.json',{'at':now().timestamp(),'rows':result})
    print('Saved',len(result),'resume cards')
if __name__=='__main__':record(sys.argv[1],json.load(sys.stdin))
