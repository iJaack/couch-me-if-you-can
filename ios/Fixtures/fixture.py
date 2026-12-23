"""Local debug server with a synthetic video. Never use a real TV library here."""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"Companion"))
from mobile import Access, Handler, Mobile, digest, store
import catalogue
from living_room import Rooms
from youtube import YouTube


class FixtureRooms(Rooms):
    def targets(self):
        choices={"channel-1":("Rai 1","tuner",None),"netflix":("Netflix","app",None),
                 "hdmi-1":("HDMI 1","input",None)}
        if self.subscriptions:
            choices["youtube"]=("YouTube","youtube.leanback.v4",None)
        return {"study":("Study",["fake"],choices),"lounge":("Lounge",["offline"],choices)}

    @staticmethod
    def run(command):
        if command[0]!="fake":
            raise OSError("Unreachable fixture")




class FixtureHandler(Handler):
    def route(self):
        if self.server.backend.live and self.path == "/live-fixture.mp4" and self.command in ("HEAD","GET"):
            session = self.headers.get("X-Playback-Session", "")
            self.backend = self.server.backend
            self.server.leases[("fixture", "m-1", session, "jaack")] = time.monotonic() + 60
            return self.stream("fixture", "m-1", "jaack")
        return super().route()


class DownloadFixture(FixtureHandler):
    """Slow full transfers for interaction tests. Keep streaming ranges fast."""
    def stream(self,key,identity,viewer):
        if identity=="m-8":
            return self.reply(404)
        if identity=="m-6":
            return self.reply(409)
        if identity=="e-5-1-1":
            return self.reply(403)
        if self.command=="HEAD" or self.headers.get("Range"):
            return super().stream(key,identity,viewer)
        original=self.wfile
        class Paced:
            def write(self,chunk):
                if len(chunk)>65536:
                    time.sleep(0.055)
                return original.write(chunk)
            def flush(self):
                original.flush()
        self.wfile=Paced()
        try:
            print("download",identity,flush=True)
            return super().stream(key,identity,viewer)
        finally:
            self.wfile=original


class FixtureAccess(Access):
    # This fixture has no personal data and is isolated from the real server.
    def trusted(self,login):
        return True

    def pair(self,code):
        store(self.root/"pair.json",dict(code=digest("012345ABCDEF"),expires=time.time()+300))
        return super().pair(code)


class YouTubeFixture(YouTube):
    """Sample consent stays in the fixture. The app still exercises the same routes."""
    def command(self, owner, action):
        if action=="start":
            self.pending=owner
            return dict(status="authorizing", userCode="TEST-CODE",
                        verificationURL="https://www.google.com/device", retryAfter=5)
        if action=="poll" and self.pending==owner:
            self.pending=None
            return self.publish("connected", [
                dict(id="aqz-KE-bpKQ", title="Big Buck Bunny", channel="Blender"),
                dict(id="wE4gWB1yF3A", title="Inside the workshop", channel="Fixture Studio"),
            ], time.time(), linked=True)
        if action=="cancel":
            if self.pending==owner:
                self.pending=None
            return self.snapshot()
        return super().command(owner, action)


class Fixture:
    live = False
    viewer = "jaack"
    def __init__(self,media):
        self.media=media
        def row(index,name,imdb,year,minutes,episode=None,status="Ready",synopsis=""):
            card=dict(id=f"m-{index}",name=name,imdb="tt"+imdb,year=year,runtime=minutes,type="show" if episode else "movie",
                      status=status,synopsis=synopsis)
            if episode:
                card.update(id=f"e-{index}-{episode[0]}-{episode[1]}",season=episode[0],episode=episode[1])
            return card

        self.titles=[
            row(1,"Dune: Part Two","15239678",2024,166,
                synopsis="On Arrakis, Paul faces a choice between the life he wants and a future he fears."),
            row(2,"Severance","11280740",2022,53,(2,1),
                synopsis="Back on the severed floor, Mark tries to find his team."),
            row(3,"The Bear","14452776",2022,35,(2,9)),
            row(4,"Interstellar","0816692",2014,169),
            row(5,"Silo","14688458",2023,59,(1,1)),
            row(6,"Blade Runner 2049","1856101",2017,164),
            row(7,"Wednesday","13443470",2022,49,(1,2),"Queued"),
            row(8,"Klaus","4729430",2019,96),
            row(9,"Inception","1375666",2010,148,status="Unavailable"),
            row(10,"Oppenheimer","15398776",2023,180)]
        def extra(name,code,year,minutes=None,kind="movie"):
            return dict(id="imdb-tt"+code,imdb="tt"+code,name=name,year=year,runtime=minutes,
                        status="Unavailable",type=kind,synopsis="")
        self.dune=[self.titles[0],extra("Dune","1160419",2021,155),
            extra("Dune: Prophecy","10466872",2024,kind="show"),
            extra("Dune","0087182",1984,137),extra("Frank Herbert’s Dune","0142032",2000,kind="show"),
            extra("Children of Dune","0287839",2003,kind="show"),extra("Jodorowsky’s Dune","1935156",2013,90)]
        for item in self.dune[4:6]:
            item["miniseries"]=True
        self.groups=[
            ("Because you watched Severance",[self.titles[4],extra("Devs","8134186",2020,kind="show"),
             extra("Dark","5753856",2017,kind="show"),extra("Mr. Robot","4158110",2015,kind="show"),
             extra("Station Eleven","10574236",2021,kind="show"),extra("Foundation","0804484",2021,kind="show")]),
            ("More like Dune: Part Two",[extra("Arrival","2543164",2016,116),self.titles[5],self.titles[3],
             extra("Mad Max: Fury Road","1392190",2015),extra("Alien","0078748",1979),extra("Mickey 17","12299608",2025)]),
            ("If you liked The Bear",[extra("Boiling Point","11127680",2021),extra("The Menu","9764362",2022),
             extra("Chef","2883512",2014),extra("Burnt","2503944",2015),extra("Succession","7660850",2018,kind="show"),
             extra("Aftersun","19770238",2022)]),
            ("Because you watched Andor",[extra("Fallout","12637874",2024,kind="show"),self.dune[2],
             extra("Slow Horses","5875444",2022,kind="show"),self.dune[1],extra("Heat","0113277",1995)])]
        self.index=None
        self.parity=False
        self.low_disk=False
        self.tracks={}
        self.youtube=YouTube(media)
        self.rooms=FixtureRooms(None)
        self.now=int(time.time())
    def for_viewer(self, viewer):
        return self.alexa if viewer == "alexa" else self

    def owns(self, identity):
        return any(row["id"] == identity and row["status"] == "Ready" for row in self.titles)

    def keep(self,identity,desired):
        for row in self.titles:
            if row["id"]==identity:
                row["pinned"]=desired
                return True
        return False
    def availability(self,data):
        return dict(offers=["netflix","prime","apple"],region="IT")
    def add_controls(self):
        self.parity=True
        for row in self.titles:
            if row["status"]=="Ready":
                row.update(pinned=False,captions=["ita"])
        self.titles[1].update(trakt=2,episodeTitle="Hello, Ms. Cobel")
        self.titles.append(dict(self.titles[1],id="e-2-2-2",episode=2,episodeTitle="Goodbye, Mrs. Selvig",runtime=47))
        self.titles[1]["intro"] = {"start": 5.0, "end": 18.0}
        (self.media/"m-1.ita.vtt").write_text("WEBVTT\n\n00:00:00.000 --> 00:00:41.000\nIl viaggio continua\n")
        for row in self.titles:
            if row.get("captions") and row["id"]!="m-1":
                (self.media/(row["id"]+".ita.vtt")).write_bytes((self.media/"m-1.ita.vtt").read_bytes())
        episode = self.titles[1]
        episode["captions"] = ["ita", "spa"]
        (self.media/(episode["id"]+".spa.vtt")).write_text("WEBVTT\n\n00:00:00.000 --> 00:00:41.000\nEl viaje continúa\n")
    def library(self):
        result=dict(viewer=self.viewer,up=self.titles[:4],library=self.titles[4:8],ready=self.titles[9:],
                    discover=[item for _,items in self.groups for item in items],
                    recommendations=[dict(heading=heading,ids=[i["id"] for i in items]) for heading,items in self.groups])
        if self.parity:
            result.update(capabilities=["guide","providers","retention","captions","prioritize","health","track-preferences","skip-intro"],
                          trackPreferences=self.tracks,
                          releases=[self.titles[-1]],following={"e-2-2-1":self.titles[-1]},
                          guide=[dict(id="channel-1",name="Rai 1",number=1,program="Il viaggio",
                                      start=self.now-900,end=self.now+3600)])
        if self.low_disk:
            result["health"]=dict(
                status="degraded",code="low_disk",
                message="Mini disk low (0.5 GB above 30 GB reserve) — downloads paused",
                freeBytes=30_500_000_000,reserveBytes=30_000_000_000)
        elif self.parity:
            result["health"]=dict(status="ok",code=None,message=None,
                                  freeBytes=120_000_000_000,reserveBytes=30_000_000_000)
        if self.live:
            channel = dict(
                stream="https://127.0.0.1:1/fixture.m3u8", country="IT", categories=[],
                number=None, logo=None, quality="720p", expiresAt=self.now+3600,
                schedule=[[self.now-60,self.now+3600,"Fixture now"],
                          [self.now+3600,self.now+7200,"Fixture next"]])
            result["liveChannels"] = [
                dict(channel,id="live.fixture",name="Fixture News"),
                dict(channel,id="sport.fixture",name="Fixture Sport",country="US",categories=["sports"]),
                dict(channel,id="expired.fixture",name="Expired Fixture",expiresAt=self.now-1)]
        return result
    def recommendations(self,kind):
        return []
    def search_page(self,q,kind,page,source):
        data=self.dune if q.lower()=="dune" else self.search(q)
        if not data and q!="blank" and self.index:
            rows,more=catalogue.search(self.index,q,kind,page)
            return dict(titles=[dict(row,id="imdb-"+row["imdb"],status="Unavailable",synopsis="") for row in rows],
                        next="imdb" if more else None,missing=[])
        data=[i for i in data if kind in ("all",i["type"])]
        return dict(titles=data[(page-1)*4:page*4],next="all" if len(data)>page*4 else None,missing=[])
    def search(self,q):
        if q=="slow":
            time.sleep(1.0)
            return self.titles[:1]
        if q=="error":
            raise OSError()
        return [t for t in self.titles if q.casefold() in t["name"].casefold()]
    def activity(self, enabled):
        self.receipts = set()
        self.snapshot = dict(account="debug-household" if enabled else "", available=enabled,
            pending=0, updated=time.time(), aliases={}, unmatched=[], changes=[], progress={},
            watchlist=[], history=[], ratings=[])
        if enabled:
            for title in self.titles:
                title["score"]=8.2
            series = dict(self.titles[1],id="s-2",status="Unavailable")
            for key in ("episode","season"):
                series.pop(key)
            self.snapshot.update(watchlist=[self.titles[0],series,self.titles[8]],
                history=[dict(self.titles[1],historyId=str(100+i),watchedAt=time.time()-86400*i) for i in [1,5]],
                ratings=[dict(series,rating=8),dict(self.titles[1],rating=7)],
                progress={"m-4":dict(position=13,duration=42,source="TV",at=time.time()-3600)})

    def call(self,path,payload=None):
        if path=="event" and isinstance(payload,dict) and payload.get("action")=="track-preference":
            identity=payload["id"]
            if not any(row["id"]==identity for row in self.titles):
                return dict(ok=False)
            show=identity.split("-")[1] if identity.startswith("e-") else identity
            saved=self.tracks.setdefault(show,{})
            saved.update({key:payload[key] for key in ("audio","subtitles") if payload.get(key) is not None})
            return dict(ok=True)
        if path=="event" and isinstance(payload,dict) and payload.get("action")=="prioritize":
            for row in self.titles:
                if row["id"]==payload.get("id") and row["status"]!="Ready":
                    row["prioritized"]=True
                    print("fixture prioritize",row["id"],flush=True)
                    return dict(ok=True)
            return dict(ok=False)
        assert path=="trakt"
        state=self.snapshot
        if payload is None:return state
        if not state["account"] or payload.get("account")!=state["account"]:return dict(ok=False,reason="account")
        if payload.get("request") in self.receipts:return dict(ok=True)
        if payload["op"]=="retry":return dict(ok=True)
        op,key=payload["op"],payload["key"]
        ref=next((x for x in self.titles if x["id"]==key or x["id"].startswith("e-"+key[2:]+"-")),None)
        if not ref:return dict(ok=False,reason="play")
        card=dict(ref,id=key)
        if key.startswith("s-"):
            card.pop("episode",None)
            card.pop("season",None)
            card["status"]="Unavailable"
        if op in ("save","unsave","rate","unrate"):
            group="watchlist" if op in ("save","unsave") else "ratings"
            state[group]=[row for row in state[group] if row["id"]!=key]
            if op=="save":state[group].insert(0,card)
            if op=="rate":state[group].insert(0,dict(card,rating=payload["rating"]))
        if op in ("watch","finish"):
            state["history"].insert(0,dict(card,historyId=str(time.time_ns()),watchedAt=payload["at"]))
        if op=="remove":
            state["history"]=[row for row in state["history"] if row["historyId"]!=payload["historyId"]]
        if op in ("pause","start","position","finish"):
            state["progress"][key]=dict(position=payload.get("position"),duration=payload.get("duration"),
                at=payload["at"],source="iPhone")
        self.receipts.add(payload["request"])
        print("fixture",op,key,flush=True)
        return dict(ok=True)

    def event(self,identity,session,action):
        print(action,identity,flush=True)
        return True


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("video",type=Path)
    parser.add_argument("--catalogue",type=Path)
    parser.add_argument("--downloads",action="store_true",help="Pace full GETs and inject missing, expired session and denied media")
    parser.add_argument("--youtube",action="store_true",help="Serve sample YouTube consent and videos")
    parser.add_argument("--trakt",action="store_true",help="Use synthetic, memory-only Trakt activity")
    parser.add_argument("--parity",action="store_true",help="Serve local track, storage and television examples")
    parser.add_argument("--live",action="store_true",help="Serve Live TV listings and an intentionally unavailable stream")
    parser.add_argument("--low-disk",action="store_true",help="Expose a degraded low-disk Mini health banner")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        store(root/"owner.json",{"owner":digest("fixture")})
        backend=Fixture(root)
        backend.live=args.live
        backend.low_disk=args.low_disk
        if args.parity:backend.add_controls()
        if args.youtube:
            backend.youtube=YouTubeFixture(root)
            backend.youtube.publish("disconnected")
            backend.rooms=FixtureRooms(None,backend.youtube.snapshot)
        backend.activity(args.trakt)
        backend.alexa = Fixture(root)
        backend.alexa.viewer = "alexa"
        backend.alexa.titles.clear()
        backend.alexa.groups.clear()
        backend.alexa.dune.clear()
        backend.alexa.activity(False)
        backend.index=args.catalogue
        (root/"video.mp4").write_bytes(args.video.read_bytes())
        for title in backend.titles:
            if title["status"]=="Ready":
                os.link(root/"video.mp4",root/(title["id"]+".mp4"))
        server=Mobile(19190,FixtureAccess(root),backend)
        server.RequestHandlerClass = DownloadFixture if args.downloads else FixtureHandler
        server.serve_forever()
