"""TV Hub adapter for Tailscale Serve and optional paired home TLS. Python standard library only."""
import argparse
import copy
import contextlib
import fcntl
import hashlib
import hmac
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import ssl
import subprocess
import ipaddress
import stat
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import catalogue
import living_room
import youtube

MEDIA = re.compile(r"(?:m-[1-9]\d{0,11}|e-[1-9]\d{0,11}-[1-9]\d{0,2}-[1-9]\d{0,3})",re.ASCII)
LOCK = threading.RLock()
INVITES = ("pair.json", "pair-local.json")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def store(path, data):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as f:
        json.dump(data,f)
    os.replace(f.name,path)


@contextlib.contextmanager
def invite_lock(root):
    with (root/"pair.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def issue(root,*,local=False):
    # The code goes to the local caller, never to server logs.
    code = secrets.token_hex(6).upper()
    name = "pair-local.json" if local else "pair.json"
    with invite_lock(root):
        store(root/name,dict(code=digest(code),expires=time.time()+(60 if local else 600)))
    return code


class Access:
    def __init__(self,root):
        self.root=root
        self.owner=read(root/"owner.json")["owner"]
        self.devices=root/"devices.json"

    @staticmethod
    def _expiry(entry):
        if isinstance(entry, dict):
            value = entry.get("expires", 0)
            return value if isinstance(value, (int, float)) else 0
        return entry if isinstance(entry, (int, float)) else 0

    @staticmethod
    def _record(entry):
        if isinstance(entry, dict):
            return entry
        return dict(expires=float(entry), name="Paired device", lastSeen=None, created=None)

    def trusted(self,login):
        return bool(login) and hmac.compare_digest(self.owner,digest(login.strip().lower()))

    def keys(self):
        return read(self.devices) if self.devices.exists() else {}

    def count(self):
        now = time.time()
        return sum(1 for v in self.keys().values() if self._expiry(v) > now)

    def pair(self,code,device_name=None):
        if not isinstance(code,str):
            return None
        provided=digest(code.strip().upper())
        label = (device_name.strip()[:48]
                 if isinstance(device_name, str) and device_name.strip() else "Paired device")
        with LOCK, invite_lock(self.root):
            for name in INVITES:
                pending=self.root/name
                if not pending.exists():
                    continue
                value=read(pending)
                if value["expires"]>time.time() and hmac.compare_digest(value["code"],provided):
                    pending.unlink()
                    break
            else:
                return None
            token=secrets.token_urlsafe(32)
            now=time.time()
            keys={k:v for k,v in self.keys().items() if self._expiry(v)>now}
            keys[digest(token)]=dict(expires=now+180*86400, name=label, lastSeen=now, created=now)
            store(self.devices,keys)
            return token

    def authenticate(self,header):
        if not header.startswith("Bearer "):
            return None
        key=digest(header[7:])
        now=time.time()
        raw=self.keys()
        entry=raw.get(key)
        if not entry or self._expiry(entry)<=now:
            return None
        if isinstance(entry, dict) and now - (entry.get("lastSeen") or 0) > 60:
            with LOCK:
                latest=self.keys()
                cur=latest.get(key)
                if isinstance(cur, dict) and self._expiry(cur)>now:
                    cur["lastSeen"]=now
                    store(self.devices,latest)
        return key

    def list_devices(self,current_key):
        now=time.time()
        rows=[]
        for key, raw in self.keys().items():
            if self._expiry(raw)<=now:
                continue
            info=self._record(raw)
            rows.append(dict(id=key[:12], name=info.get("name") or "Paired device",
                             expires=self._expiry(raw), lastSeen=info.get("lastSeen"),
                             current=(key==current_key)))
        rows.sort(key=lambda r: (not r["current"], -(r["lastSeen"] or 0)))
        return rows

    def forget(self,key):
        with LOCK:
            keys=self.keys()
            keys.pop(key,None)
            store(self.devices,keys)

    def revoke_id(self,short_id):
        if not isinstance(short_id,str) or not re.fullmatch(r"[a-f0-9]{12}",short_id):
            return []
        removed=[]
        with LOCK:
            keys=self.keys()
            for k in list(keys):
                if k[:12]==short_id:
                    keys.pop(k)
                    removed.append(k)
            if removed:
                store(self.devices,keys)
        return removed

    def revoke_others(self,current_key):
        removed=[]
        with LOCK:
            keys=self.keys()
            for k in list(keys):
                if k!=current_key:
                    keys.pop(k)
                    removed.append(k)
            if removed:
                store(self.devices,keys)
        return removed


def number(value):
    return value if type(value) is int and 0 < value <= 86400 else None


def card(data,identity,status="Unavailable"):
    row=dict(id=identity,name=str(data["name"])[:160],status=status,
             synopsis=str(data.get("summary") or "")[:1200])
    kind=data.get("type") or data.get("kind")
    if kind in ("series","show") or identity.startswith("e-") or data.get("episode"):
        row["type"]="show"
        if data.get("miniseries") is True:
            row["miniseries"]=True
    elif kind=="movie" or identity.startswith("m-"):
        row["type"]="movie"
    for key in ("season","episode","year","runtime"):
        if number(data.get(key)):
            row[key]=data[key]
    if type(data.get("trakt")) is int and data["trakt"] > 0:
        row["trakt"]=data["trakt"]
    if type(data.get("rating")) in (float,int) and 0 < data["rating"] <= 10:
        row["score"]=round(data["rating"],1)
    imdb=data.get("imdb")
    if imdb and re.fullmatch("tt[0-9]{7,10}",str(imdb)):
        row["imdb"]=imdb
    art=data.get("poster") or data.get("art") or data.get("img")
    if isinstance(art,str) and art.startswith("https://media.trakt.tv/"):
        row["poster"]=art
    jpeg=data.get("jpeg")
    if isinstance(jpeg,str) and len(jpeg)<180000 and jpeg.startswith("/9j/"):
        row["jpeg"]=jpeg
    if isinstance(data.get("episodeTitle"),str):
        row["episodeTitle"]=data["episodeTitle"][:120]
    native = data.get("original_language")
    if isinstance(native, str) and re.fullmatch(r"[a-z]{2,3}", native):
        row["original_language"] = native
    if type(data.get("aired")) is bool:
        row["aired"]=data["aired"]
    service=data.get("service")
    if service in living_room.APPS:
        target=data.get("providerId") or data.get(service)
        row["offers"]=[service+(":"+target if isinstance(target,str) and len(target)<=80 else "")]
    return row


class Companion:
    viewer = "jaack"

    def for_viewer(self, viewer):
        if viewer not in ("jaack", "alexa"):
            raise ValueError("Invalid viewer")
        backend = copy.copy(self)
        backend.viewer = viewer
        backend.prefix += "profiles/"+viewer+"/"
        if viewer == "alexa" and self.trakt:
            backend.trakt = catalogue.Trakt(self.base, self.trakt.api, alexa=True)
        return backend

    def owns(self, identity):
        return self.call("state")["items"].get(identity,{}).get("status")=="Ready"

    def __init__(self,base,index=None,trakt=None):
        self.base=base
        self.youtube=youtube.YouTube(base)
        self.rooms=living_room.Rooms(base/"mobile-rooms.json", self.youtube.snapshot)
        self.storage_lock=threading.Lock()
        self.index=index
        self.trakt=trakt
        self.media=base/"media-cache"/"media"
        self.prefix="/"+read(base/"lan-cache.json")["token"]+"/api/"

    def call(self,path,payload=None):
        with contextlib.closing(HTTPConnection("127.0.0.1",19186,timeout=15)) as conn:
            conn.request("GET" if payload is None else "POST",self.prefix+path,
                         None if payload is None else json.dumps(payload),
                         {"Content-Type":"application/json"})
            response=conn.getresponse()
            if response.status!=200:
                raise OSError("Companion unavailable")
            result=json.loads(response.read(12_000_000 if path=="trakt" else 4_000_000))
            if path=="state" and result.get("viewer","jaack")!=self.viewer:
                raise OSError("Unexpected cache viewer")
            return result

    def event(self,identity,session,action):
        return self.call("event",dict(id=identity,session=session,action=action)).get("ok") is True

    def items(self):
        path=self.base/"media-cache"/("alexa-state.json" if self.viewer=="alexa" else "state.json")
        if self.viewer=="alexa" and not path.exists():
            return {}
        return read(path)["items"]

    def availability(self,data):
        kind,identity,name=data.get("type"),data.get("trakt"),data.get("name")
        if kind not in ("movie","show") or type(identity) is not int or identity<=0:
            raise ValueError()
        if not isinstance(name,str) or not 2<=len(name)<=80:
            raise ValueError()
        titles=self.call("search?"+urlencode({"q":name,"availability":1}))["titles"]
        for title in titles:
            if title.get("trakt")==identity and title.get("type")==kind and isinstance(title.get("offers"),list):
                return dict(offers=[s for s in title["offers"] if isinstance(s,str) and len(s)<=90
                                    and s.partition(":")[0] in living_room.APPS],region="IT")
        raise OSError("Listing unavailable")

    def keep(self,identity,desired):
        # The existing cache API toggles. Serialize mobile retries and never
        # report success without a fresh authoritative read of the desired state.
        with self.storage_lock:
            state=self.call("state")["items"].get(identity,{})
            if type(state.get("pinned")) is not bool:
                return False
            if state["pinned"]!=desired:
                if not self.event(identity,secrets.token_hex(16),"pin"):
                    return False
                state=self.call("state")["items"].get(identity,{})
            return state.get("pinned") is desired

    def library(self):
        public=self.call("state")
        feed=({"up":public.get("upNext",[])} if self.viewer=="alexa" else read(self.base/"daily.json"))
        # TV delivery adds the guide in memory. The persisted daily feed on
        # the Mini only contains the shelves, even after a successful refresh.
        guide_feed=feed
        if self.viewer=="alexa":
            with contextlib.suppress(OSError, ValueError):
                guide_feed={"guide": read(self.base/"daily.json").get("guide", {})}
        if (self.base/"extras.enabled").is_file():
            try:
                extras=read(self.base/"extras.json")
                if isinstance(extras,dict) and isinstance(extras.get("guide"),dict):
                    guide_feed=extras
            except (OSError,ValueError):
                pass  # An optional cache must never block the library.
        items=self.items()
        def row(data,identity):
            info={**data,**items.get(identity,{})}
            state=public["items"].get(identity,{})
            result=card(info,identity,state.get("status","Unavailable"))
            if type(state.get("pinned")) is bool:
                result["pinned"]=state["pinned"]
            if type(state.get("prioritized")) is bool:
                result["prioritized"]=state["prioritized"]
            if isinstance(state.get("stage"),str) and state["stage"]:
                result["stage"]=state["stage"]
            if isinstance(state.get("detail"), str) and state["detail"]:
                result["detail"] = state["detail"]
            if state.get("original_language"):
                result["original_language"] = state["original_language"]
            if state.get("subtitles"):
                result["captions"]=[k for k in state["subtitles"] if re.fullmatch(r"[a-z]{3}", k)]
            intro = state.get("intro")
            if isinstance(intro, dict):
                start, end = intro.get("start"), intro.get("end")
                if (type(start) in (int, float) and type(end) in (int, float)
                        and 0 <= start < end <= 86400 and math.isfinite(start) and math.isfinite(end)):
                    result["intro"] = {"start": float(start), "end": float(end)}
            return result
        up=[]
        for item in feed.get("up",[])[:40]:
            key="|".join(str(item.get(k) or "") for k in ("slug","season","episode","name"))
            identity = item["id"] if self.viewer=="alexa" else public["up"].get(key,"up-"+digest(key)[:20])
            up.append(row(item,identity))
        listed=public.get("watchlistShows",[])+public.get("films",[])
        library=[row(i,i["id"]) for i in listed[:100]]
        present={x["id"] for x in up+library}
        ready=[row(items[i],i) for i,v in public["items"].items() if i in items and i not in present
               and v.get("status")=="Ready"]
        rec={}
        groups=[]
        releases=[]
        for group in feed.get("collections",[]):
            seed=(group.get("seed") or "").strip()
            # An empty seed is the release calendar, not a recommendation.
            if "seed" in group and not seed:
                for item in group["cards"][:20]:
                    ident="premiere-"+digest(str([item.get(k) for k in ("name","year","season","episode")]))[:20]
                    releases.append(card({"type":"show",**item},ident))
                continue
            ids=[]
            for item in group["cards"][:20]:
                key=item.get("imdb") or (item["name"].casefold()+"|"+str(item.get("year","")))
                ident="pick-"+digest(key)[:20]
                if ident not in rec:
                    rec[ident]=card({"type":"show",**item},ident)
                    ids.append(ident)
            if ids and seed:
                groups.append(dict(heading="Because you watched "+seed[:120],ids=ids))
            if len(groups)>=10:
                break
        following={}
        for key,value in public.get("next",{}).items():
            if value.get("status")=="Ready" and value["id"] in items:
                following[key]=row(value,value["id"])
        live = []
        if (self.base/'live.enabled').is_file():
            from live_feed import channels
            live = channels(self.base, guide_feed.get('guide', {}))
        inventory = [row(items[i],i) for i,v in public["items"].items()
                     if i in items and v.get("status")=="Ready"]
        streaming = public.get("streaming")
        if streaming:
            for field in ("suggestions","charts","popular","additions"):
                def listing(r):
                    identity = (r["type"]+"-"+str(r["trakt"]) if r.get("trakt") else "netflix-"+str(r["netflix"]))
                    return dict(card(r,identity),offers=r["offers"],rank=r.get("rank"),
                                week=r.get("week"),added=r.get("added"))
                streaming[field]=[listing(r) for r in streaming[field]]
        capabilities = ["guide","providers","retention","captions","prioritize","health","track-preferences","skip-intro"]
        if public.get("miniActions") is True:
            capabilities.append("mini-actions")
        return dict(streaming=streaming,viewer=self.viewer,movies=[i for i in inventory if i["id"].startswith("m-")],
                    episodes=[i for i in inventory if i["id"].startswith("e-")],
                    liveChannels=live,up=up,library=library,ready=ready,discover=list(rec.values()),recommendations=groups,
                    releases=releases,following=following,guide=living_room.guide(guide_feed,time.time()),
                    capabilities=capabilities,
                    health=public.get("health"),
                    trackPreferences=public.get("trackPreferences"),
                    futureLanguageAfter=public.get("futureLanguageAfter"),
                    futureLanguages=public.get("futureLanguages"))

    def catalogue_cards(self,results):
        # Match only trusted IDs. A film and a remake can have the same title.
        by_id={}
        try:
            public=self.call("state")
            items=self.items()
            for identity in dict.fromkeys([*public.get("up",{}).values(),*public["items"]]):
                if identity not in items or public["items"].get(identity,{}).get("status")!="Ready":
                    continue
                item=items[identity]
                kind="movie" if identity.startswith("m-") else "show"
                for field in ("imdb","trakt"):
                    if item.get(field):
                        by_id.setdefault((kind,field,item[field]),(identity,item))
        except (OSError,ValueError,KeyError):
            pass  # Catalogue access still works while the cache service is down.
        cards={}
        for item in results:
            kind=item["type"]
            hit=by_id.get((kind,"imdb",item.get("imdb"))) or by_id.get((kind,"trakt",item.get("trakt")))
            if hit and item.get("imdb") and hit[1].get("imdb") not in (None,item["imdb"]):
                hit=None
            if hit:
                ident,source=hit
                result=card({**item,**source},ident,"Ready")
            else:
                ident="imdb-"+item["imdb"] if item.get("imdb") else f"search-{kind}-{item['trakt']}"
                result=card(item,ident)
            key=result.get("imdb") or ident
            if key not in cards or (result["status"]=="Ready" and cards[key]["status"]!="Ready"):
                cards[key]=result
            elif result.get("miniseries"):
                cards[key]["miniseries"]=True
        return list(cards.values())

    def search_page(self,query,kind,page,source):
        results,more,missing=[],[],[]
        for name in (["trakt","imdb"] if source=="all" else [source]):
            try:
                if name=="trakt" and self.trakt:
                    rows,has_more=self.trakt.search(query,kind,page)
                elif name=="imdb" and self.index:
                    rows,has_more=catalogue.search(self.index,query,kind,page)
                else:
                    raise OSError()
            except (OSError,ValueError,TypeError,sqlite3.Error):
                missing.append(name)
                continue
            results.extend(rows)
            if has_more:
                more.append(name)
        if len(missing)==(2 if source=="all" else 1):
            raise OSError("Catalogue unavailable")
        return dict(titles=self.catalogue_cards(results),missing=missing,
                    next="all" if len(more)==2 else next(iter(more),None))

    def recommendations(self,kind):
        if not self.trakt:
            raise OSError("Trakt unavailable")
        return self.catalogue_cards(self.trakt.recommendations(kind))

    def search(self,query):
        items=self.items()
        results=[]
        for item in self.call("search?"+urlencode({"q":query}))["titles"][:15]:
            cached=item.get("cached") or {}
            identity=cached.get("id")
            if identity and identity in items:
                results.append(card({**item,**items[identity]},identity,"Ready"))
            else:
                results.append(card(item,"search-"+item["type"]+"-"+str(item["trakt"])))
        return results


def span(header,total):
    if not header:
        return 0,total-1
    match=re.fullmatch(r"bytes=([0-9]{0,16})-([0-9]{0,16})",header)
    if not match or not any(match.groups()):
        return None
    a,b=match.groups()
    start=int(a) if a else max(total-int(b),0)
    end=min(total-1,int(b)) if a and b else total-1
    return (start,end) if 0<=start<=end<total else None


class Mobile(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,port,access,backend):
        self.access=access
        self.backend=backend
        self.leases={}
        super().__init__(("127.0.0.1",port),Handler)

    def lease(self,key,identity,session,action,viewer="jaack"):
        if not isinstance(identity,str) or not MEDIA.fullmatch(identity):
            return False
        with LOCK:
            now=time.monotonic()
            self.leases={k:v for k,v in self.leases.items() if v>now}
            entry=(key,identity,session,viewer)
            if action=="start":
                if sum(k[0]==key for k in self.leases)>=6:
                    return False
            elif entry not in self.leases:
                return False
            backend = self.backend.for_viewer(viewer) if viewer=="alexa" else self.backend
            if not backend.event(identity,session,action):
                return False
            if action=="stop":
                self.leases.pop(entry,None)
            else:
                self.leases[entry]=now+135
            return True


class HomeListener(ThreadingHTTPServer):
    """Separate socket, same authorization state as Serve. Never trust proxy headers here."""
    def __init__(self,address,mobile,context):
        self.mobile=mobile
        self.context=context
        self.network=ipaddress.ip_network(address[0]+"/24",strict=False)
        super().__init__(address,Handler)

    def verify_request(self,request,address):
        return ipaddress.ip_address(address[0]) in self.network

    def finish_request(self,request,address):
        # Handshake in the worker, never on the Serve or LAN accept loop.
        request.settimeout(5)
        with contextlib.suppress(OSError):
            with self.context.wrap_socket(request,server_side=True) as tls:
                Handler(tls,address,self.mobile)


def home_listener(root,mobile,port=19191):
    address=ipaddress.IPv4Address((root/"home-ip").read_text().strip())
    if not any(address in ipaddress.ip_network(net) for net in
               ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Expected a private home address")
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version=ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(root/"home.crt",root/"home.key",password=b"")
    return HomeListener((str(address),port),mobile,context)


@contextlib.contextmanager
def advertise_home(root,mobile):
    with contextlib.ExitStack() as stack:
        if (root/"home-ip").exists():
            try:
                home=stack.enter_context(home_listener(root,mobile))
                advert=subprocess.Popen(["/usr/bin/dns-sd","-R","TV Hub","_tvhub._tcp",
                                         "local.",str(home.server_port)],stdout=subprocess.DEVNULL)
                stack.callback(advert.wait)
                stack.callback(advert.terminate)
                threading.Thread(target=home.serve_forever,daemon=True).start()
                stack.callback(home.shutdown)
            except (OSError,ValueError):
                print("Home TLS unavailable. Keeping Serve active.",flush=True)
        yield


class Handler(BaseHTTPRequestHandler):
    def original_subtitle(self, identity, code):
        status = self.backend.call("title-actions?id="+identity)
        title = status.get("title")
        return isinstance(title, dict) and title.get("originalLanguage") == code

    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(25)

    def reply(self,status,data=None,extra=None):
        body=b"" if data is None else json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","private, no-store")
        for k,v in (extra or {}).items():
            self.send_header(k,v)
        self.end_headers()
        if self.command!="HEAD":
            self.wfile.write(body)

    def catalogue(self,payload):
        # Size is a hint for the confirmation UI. The download checks the
        # leased response again in case the cache has changed since browsing.
        for key in ("up","library","ready","discover","titles"):
            for row in payload.get(key,[]) or []:
                if not isinstance(row,dict) or row.get("status")!="Ready":
                    continue
                identity=row.get("id")
                if not isinstance(identity,str) or not MEDIA.fullmatch(identity):
                    continue
                with contextlib.suppress(OSError):
                    metadata=(self.backend.media/(identity+".mp4")).lstat()
                    if stat.S_ISREG(metadata.st_mode) and metadata.st_size>0:
                        row["bytes"]=metadata.st_size
        return self.reply(200,payload)

    def stream(self,key,identity,viewer):
        session=self.headers.get("X-Playback-Session","")
        entry=(key,identity,session,viewer)
        if not MEDIA.fullmatch(identity) or self.server.leases.get(entry,0)<=time.monotonic():
            return self.reply(403)
        if not self.backend.owns(identity):
            return self.reply(403)
        target=self.backend.media/(identity+".mp4")
        try:
            fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except OSError:
            return self.reply(404)
        with os.fdopen(fd,"rb") as f:
            s=os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or not s.st_size:
                return self.reply(404)
            header=self.headers.get("Range")
            bounds=span(header,s.st_size)
            if bounds is None:
                return self.reply(416,extra={"Content-Range":f"bytes */{s.st_size}"})
            start,end=bounds
            remaining=end-start+1
            self.send_response(206 if header else 200)
            self.send_header("Content-Type","video/mp4")
            self.send_header("Accept-Ranges","bytes")
            self.send_header("Cache-Control","private, no-store")
            self.send_header("Content-Length",str(remaining))
            if header:
                self.send_header("Content-Range",f"bytes {start}-{end}/{s.st_size}")
            self.end_headers()
            if self.command=="HEAD":
                return
            f.seek(start)
            while remaining and self.server.leases.get(entry,0)>time.monotonic():
                chunk=f.read(min(remaining,256*1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining-=len(chunk)

    def route(self):
        access=self.server.access
        home=isinstance(self.connection,ssl.SSLSocket)
        if not home and not access.trusted(self.headers.get("Tailscale-User-Login")):
            return self.reply(403)
        # Drain bounded POSTs before an early TLS denial. Closing with unread
        # bytes can reset the connection before the client receives 401/403.
        if self.command=="POST":
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=1024:
                return self.reply(400)
            body=self.rfile.read(size)
        u=urlsplit(self.path)
        key=access.authenticate(self.headers.get("Authorization",""))
        if home:
            if u.path=="/v1/pair":
                return self.reply(403)
            if not key:
                return self.reply(401)
            if self.command=="HEAD" and u.path=="/v1/home":
                return self.reply(200)
        viewer = "jaack"
        self.backend = self.server.backend
        if u.path.startswith("/v1/profiles/"):
            parts = u.path.split("/", 4)
            if len(parts)!=5 or parts[3] not in ("jaack","alexa") or parts[4]=="pair":
                return self.reply(404)
            _, _, _, viewer, route = parts
            self.backend = self.server.backend.for_viewer(viewer)
            u = u._replace(path="/v1/"+route)
        data={}
        if self.command=="POST":
            data=json.loads(body)
            if not isinstance(data,dict):
                return self.reply(400)
            if u.path=="/v1/pair":
                token=access.pair(data.get("code"), data.get("name"))
                return self.reply(200,dict(token=token)) if token else self.reply(401)
        if not key:
            return self.reply(401)
        if self.command=="POST":
            if u.path=="/v1/server/retry":
                identity=data.get("id")
                if not isinstance(identity,str) or not MEDIA.fullmatch(identity):
                    return self.reply(400)
                result=self.backend.call("mini",dict(action="retry",id=identity))
                return self.reply(200,result) if result.get("ok") else self.reply(409,result)
            if u.path=="/v1/server/remove":
                identity=data.get("id")
                if not isinstance(identity,str) or not MEDIA.fullmatch(identity):
                    return self.reply(400)
                result=self.backend.call("mini",dict(action="remove",id=identity))
                return self.reply(200,result) if result.get("ok") else self.reply(409,result)
            if u.path=="/v1/server/refresh":
                result=self.backend.call("mini",dict(action="refresh"))
                return self.reply(200,result)
            if u.path=="/v1/server/picture":
                settings={}
                for field in ("enabled","auto4k","upscale"):
                    if field in data:
                        if type(data[field]) is not bool:
                            return self.reply(400)
                        settings[field]=data[field]
                if "targetMbps" in data:
                    val=data["targetMbps"]
                    if val is not None and (type(val) is not int or not 12<=val<=40):
                        return self.reply(400)
                    settings["targetMbps"]=val
                result=self.backend.call("mini",dict(action="picture",settings=settings))
                return self.reply(200,result) if result.get("ok") else self.reply(409,result)
            if u.path=="/v1/devices/pair":
                host=(self.headers.get("Host") or "").strip().lower()
                origin=("https://"+host
                        if re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:10443",host) else None)
                code=issue(access.root)
                return self.reply(200,dict(code=code,expires=time.time()+600,origin=origin))
            if u.path=="/v1/devices/revoke":
                if data.get("others") is True:
                    removed=access.revoke_others(key)
                elif isinstance(data.get("id"),str):
                    if data["id"]==key[:12]:
                        return self.reply(400)
                    removed=access.revoke_id(data["id"])
                else:
                    return self.reply(400)
                for entry in list(self.server.leases):
                    if entry[0] in removed:
                        with contextlib.suppress(OSError):
                            self.server.lease(*entry[:3],"stop",entry[3])
                return self.reply(200,dict(ok=True,revoked=len(removed)))
            if u.path=="/v1/title-actions":
                return self.reply(200,self.backend.call("title-actions",data))
            if u.path=="/v1/availability":
                return self.reply(200,self.backend.availability(data))
            if u.path=="/v1/keep":
                identity=data.get("id")
                if not isinstance(identity,str) or not MEDIA.fullmatch(identity) or type(data.get("pinned")) is not bool:
                    return self.reply(400)
                if self.backend.keep(identity,data["pinned"]):
                    return self.reply(200,dict(pinned=data["pinned"]))
                return self.reply(409)
            if u.path=="/v1/future-language":
                identity, language = data.get("id"),data.get("language")
                if (not isinstance(identity,str) or not identity.startswith("e-")
                        or not MEDIA.fullmatch(identity) or language not in ("ita","eng","original")):
                    return self.reply(400)
                saved=self.backend.call("event",dict(id=identity,language=language,action="future-language"))
                return self.reply(200,dict(language=language)) if saved.get("ok") is True else self.reply(409)
            if u.path=="/v1/track-preference":
                identity, audio, subtitles = (data.get(key) for key in ("id", "audio", "subtitles"))
                if (not isinstance(identity, str) or not MEDIA.fullmatch(identity)
                        or audio is None and subtitles is None
                        or audio is not None and (not isinstance(audio, str)
                                                  or not re.fullmatch(r"[a-z]{3}|original", audio))
                        or subtitles is not None and (not isinstance(subtitles, str) or not re.fullmatch(r"[a-z]{3}|off", subtitles))):
                    return self.reply(400)
                if (subtitles not in (None, "ita", "eng", "spa", "off")
                        and not self.original_subtitle(identity, subtitles)):
                    return self.reply(400)
                saved = self.backend.call("event", dict(
                    id=identity, action="track-preference", audio=audio, subtitles=subtitles))
                return self.reply(200, dict(ok=True)) if saved.get("ok") is True else self.reply(409)
            if u.path=="/v1/prioritize":
                identity=data.get("id")
                if not isinstance(identity,str) or not MEDIA.fullmatch(identity):
                    return self.reply(400)
                saved=self.backend.call("event",dict(id=identity,action="prioritize"))
                return self.reply(200,dict(ok=True,prioritized=True)) if saved.get("ok") is True else self.reply(409)
            if u.path=="/v1/youtube":
                action=data.get("action")
                if action not in ("start","poll","cancel","disconnect"):
                    return self.reply(400)
                return self.reply(200,self.backend.youtube.command(key,action))
            if u.path=="/v1/television":
                result=self.backend.rooms.command(key,data)
                return self.reply(200,result) if result else self.reply(409)
            if u.path=="/v1/trakt":
                data["source"]="iPhone"
                return self.reply(200,self.backend.call("trakt",data))
            if u.path=="/v1/disconnect":
                for entry in list(self.server.leases):
                    if entry[0]==key:
                        with contextlib.suppress(OSError):
                            self.server.lease(*entry[:3],"stop",entry[3])
                access.forget(key)
                return self.reply(200,dict(ok=True))
            if u.path=="/v1/lease":
                action=data.get("action")
                session=data.get("session")
                if action not in ("start","heartbeat","stop") or not isinstance(session,str) or not re.fullmatch("[a-f0-9-]{32,40}",session):
                    return self.reply(400)
                identity=data.get("id")
                if action=="start" and isinstance(identity,str) and MEDIA.fullmatch(identity) and not self.backend.owns(identity):
                    return self.reply(403)
                if self.server.lease(key,identity,session,action,viewer):
                    return self.reply(200,dict(ok=True))
                if action=="start" and isinstance(identity,str) and MEDIA.fullmatch(identity):
                    try:
                        metadata=(self.backend.media/(identity+".mp4")).lstat()
                    except FileNotFoundError:
                        return self.reply(404)
                    except OSError:
                        return self.reply(503)
                    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size<=0:
                        return self.reply(404)
                return self.reply(409)
        elif u.path=="/v1/server":
            snapshot=self.backend.call("mini")
            snapshot["devicesCount"]=access.count()
            snapshot["tailscale"]=True
            return self.reply(200,snapshot)
        elif u.path=="/v1/devices":
            return self.reply(200,dict(devices=access.list_devices(key)))
        elif u.path=="/v1/youtube":
            return self.reply(200,self.backend.youtube.snapshot())
        elif u.path=="/v1/rooms":
            return self.reply(200,dict(rooms=self.backend.rooms.list()))
        elif u.path=="/v1/title-actions":
            args=parse_qs(u.query)
            identity=args.get("id",[""])[0]
            if not MEDIA.fullmatch(identity):
                return self.reply(400)
            include_next="&next=1" if args.get("next")==["1"] else ""
            return self.reply(200,self.backend.call("title-actions?id="+identity+include_next))
        elif u.path=="/v1/captions":
            args=parse_qs(u.query)
            identity=args.get("id",[""])[0]
            code=args.get("language",[""])[0]
            if not MEDIA.fullmatch(identity) or not re.fullmatch(r"[a-z]{3}", code):
                return self.reply(400)
            if code not in ("ita", "eng", "spa") and not self.original_subtitle(identity, code):
                return self.reply(400)
            if not self.backend.owns(identity):
                return self.reply(403)
            media=self.backend.media
            video=media/(identity+".mp4")
            path=media/(identity+"."+code+".vtt")
            if not stat.S_ISREG(video.lstat().st_mode) or not stat.S_ISREG(path.lstat().st_mode):
                return self.reply(404)
            with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),"rb") as f:
                raw=f.read(750001)
            if len(raw)>750000 or not raw.startswith(b"WEBVTT"):
                return self.reply(404)
            return self.reply(200,dict(text=raw.decode()))
        elif u.path.startswith("/v1/media/"):
            return self.stream(key,u.path[len("/v1/media/"):],viewer)
        elif u.path=="/v1/trakt":
            return self.reply(200,self.backend.call("trakt"))
        elif u.path=="/v1/library":
            return self.catalogue(self.backend.library())
        elif u.path=="/v1/recommendations":
            kind=parse_qs(u.query).get("type",[""])[0]
            if kind not in ("movie","show"):
                return self.reply(400)
            return self.catalogue(dict(titles=self.backend.recommendations(kind)))
        elif u.path=="/v1/search":
            params=parse_qs(u.query,keep_blank_values=True)
            query=" ".join(params.get("q",[""])[0].split())
            if "page" in params:
                page=params["page"][0]
                kind=params.get("type",["all"])[0]
                source=params.get("source",["all"])[0]
                if (not 1<=len(query)<=80 or not re.fullmatch("[1-9][0-9]{0,6}",page)
                    or kind not in ("all","movie","show") or source not in ("all","imdb","trakt")):
                    return self.reply(400)
                return self.catalogue(self.backend.search_page(query,kind,int(page),source))
            if not 2<=len(query)<=80:
                return self.reply(400)
            return self.catalogue(dict(titles=self.backend.search(query)))
        self.reply(404)

    def dispatch(self):
        try:
            self.route()
        except (BrokenPipeError,ConnectionResetError):
            return
        except (ValueError,TypeError,KeyError,OSError):
            with contextlib.suppress(OSError):
                self.reply(503)

    do_GET=do_POST=do_HEAD=dispatch


def cache_dashboard(base, identity=None, action="retry"):
    request = dict(action="status") if identity is None else dict(action=action, id=identity)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(4)
        client.connect(str(base/"media-cache/operator/control.sock"))
        client.sendall(json.dumps(request).encode() + b"\n")
        with client.makefile("rb") as stream:
            reply = stream.readline(1_048_577)
    if len(reply) > 1_048_576 or not reply.endswith(b"\n"):
        raise ValueError("Invalid cache dashboard response")
    return json.loads(reply)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=["serve","issue","issue-local","revoke-all","configure","cache-dashboard"])
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parent)
    parser.add_argument("--base",type=Path,default=Path.home()/"Library/Application Support/Letto")
    parser.add_argument("--retry")
    parser.add_argument("--prioritize")
    args=parser.parse_args()
    os.umask(0o077)
    if args.command=="cache-dashboard":
        if args.retry is not None and args.prioritize is not None:
            parser.error("choose either --retry or --prioritize")
        target = args.prioritize if args.prioritize is not None else args.retry
        action = "prioritize" if args.prioritize is not None else "retry"
        if target is not None and not MEDIA.fullmatch(target):
            parser.error("invalid cache item identifier")
        try:
            print(json.dumps(cache_dashboard(args.base,target,action=action)))
        except (OSError, ValueError):
            raise SystemExit("Local cache worker is unavailable.")
    elif args.command=="configure":
        import sys
        status=json.load(sys.stdin)
        login=status["User"][str(status["Self"]["UserID"])]["LoginName"].strip().lower()
        if not login:
            raise SystemExit("A personal Tailscale owner is required.")
        store(args.root/"owner.json",dict(owner=digest(login)))
    elif args.command in ("issue","issue-local"):
        print(issue(args.root,local=args.command=="issue-local"))
    elif args.command=="revoke-all":
        with invite_lock(args.root):
            store(args.root/"devices.json",{})
            for name in INVITES:
                (args.root/name).unlink(missing_ok=True)
    else:
        import sys
        # Bundled scripts come first. A standalone companion finds them in the cache folder.
        sys.path.append(str(args.base.resolve()))
        try:
            import trakt_api
            provider=catalogue.Trakt(args.base,trakt_api)
        except ImportError:
            provider=None
        backend=Companion(args.base,args.root/"catalogue.db",provider)
        server=Mobile(19189,Access(args.root),backend)
        threading.Thread(target=backend.youtube.run,daemon=True).start()
        with advertise_home(args.root,server):
            server.serve_forever()


if __name__=="__main__":
    main()
