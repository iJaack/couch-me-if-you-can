import json
from http.client import HTTPConnection, HTTPSConnection
import shutil
import ssl
import subprocess
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from mobile import HomeListener, home_listener, Access, Companion, Mobile, digest, issue, span, store
from youtube import YouTube


class Backend:
    def __init__(self,media):
        self.media=media
        self.events=[]
    def owns(self,identity):
        return True

    def for_viewer(self,viewer):
        return self if viewer=="jaack" else self.secondary

    def call(self,path,payload=None):
        self.events.append((path,payload))
        return {"account":"test"} if payload is None else {"ok":True}

    def library(self):
        return {"up":[],"ready":[],"discover":[],"library":[]}
    def event(self,*entry):
        self.events.append(entry)
        return True
    def search(self,q):
        return [{"name":q}]
    def search_page(self,q,kind,page,source):
        return dict(titles=[q,kind,page,source])
    def recommendations(self,kind):
        return [kind]


class TestMobile(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        store(self.root/"owner.json",{"owner":digest("person")})
        self.backend=Backend(self.root)
        self.video=self.root/"m-1.mp4"
        self.video.write_bytes(b"0123456789")
        self.server=Mobile(0,Access(self.root),self.backend)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever,args=(0.03,),daemon=True).start()
        self.session="a"*32
        self.token=None

    def send(self,path,data=None,user="person",headers=None,method=None):
        h={"Tailscale-User-Login":user}
        if self.token:
            h["Authorization"]="Bearer "+self.token
        h.update(headers or {})
        c=HTTPConnection("127.0.0.1",self.server.server_port,timeout=3)
        try:
            c.request(method or ("POST" if data else "GET"),"/v1/"+path,
                      json.dumps(data) if data else None,h)
            r=c.getresponse()
            body=r.read()
            if body and r.getheader("Content-Type")=="application/json":
                body=json.loads(body)
            return r.status,body,dict(r.getheaders())
        finally:
            c.close()

    def test_youtube_is_scoped_to_paired_owner(self):
        self.backend.youtube=YouTube(self.root)
        self.assertEqual(self.send("youtube")[0],401)
        self.assertEqual(self.send("youtube",{"action":"disconnect"})[0],401)
        self.pair()
        self.assertEqual(self.send("youtube",user="someone-else")[0],403)
        self.assertEqual(self.send("youtube")[1]["status"],"unconfigured")
        self.assertEqual(self.send("youtube",{"action":"grant"})[0],400)

    def test_activity_is_scoped_to_the_pairing_and_source(self):
        self.assertEqual(self.send("trakt")[0],401)
        self.assertEqual(self.send("trakt",{"op":"rate"})[0],401)
        self.pair()
        self.assertEqual(self.send("trakt",user="another")[0],403)
        self.assertFalse(self.backend.events)
        self.assertEqual(self.send("trakt")[1],{"account":"test"})
        self.assertEqual(self.send("trakt",{"op":"retry","account":"test","source":"TV"})[1],{"ok":True})
        self.assertEqual(self.backend.events,[("trakt",None),("trakt",{"op":"retry","account":"test","source":"iPhone"})])
        self.assertEqual(self.send("disconnect",{"confirm":True})[0],200)
        self.assertEqual(self.send("trakt")[0],401)

    def pair(self):
        code=issue(self.root)
        self.token=self.send("pair",{"code":code})[1]["token"]
        self.assertNotIn(self.token,(self.root/"devices.json").read_text())
        self.assertEqual(self.send("pair",{"code":code})[0],401)

    def lease(self,action):
        return self.send("lease",{"id":"m-1","action":action,"session":self.session})[0]

    def stream(self,r="bytes=3-5",method="GET"):
        return self.send("media/m-1",headers={"Range":r,"X-Playback-Session":self.session},method=method)

    def test_paired_home_tls_shares_leases_but_never_issues_tokens(self):
        cert,key=self.root/"home.crt",self.root/"home.key"
        config=self.root/"openssl.cnf"
        config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\n"
                          "[dn]\n[ext]\nsubjectAltName=IP:127.0.0.1\n")
        subprocess.run(["openssl","req","-newkey","rsa:2048","-nodes","-x509","-days","1",
                        "-subj","/CN=localhost","-config",config,"-keyout",key,"-out",cert],
                       check=True,capture_output=True)
        for invalid in ("0.0.0.0","100.64.0.1","127.0.0.1"):
            (self.root/"home-ip").write_text(invalid)
            with self.assertRaises(ValueError):
                home_listener(self.root,self.server,0)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert,key)
        home=HomeListener(("127.0.0.1",0),self.server,context)
        self.addCleanup(home.server_close)
        self.addCleanup(home.shutdown)
        threading.Thread(target=home.serve_forever,args=(0.03,),daemon=True).start()
        self.assertFalse(home.verify_request(None,("192.168.9.9",1)))
        trust=ssl.create_default_context(cafile=str(cert))

        def local(path,data=None,headers=None,method=None):
            h={"Tailscale-User-Login":"person",**(headers or {})}
            if self.token:
                h["Authorization"]="Bearer "+self.token
            c=HTTPSConnection("127.0.0.1",home.server_port,context=trust,timeout=3)
            try:
                c.request(method or ("POST" if data else "GET"),"/v1/"+path,
                          json.dumps(data) if data else None,h)
                r=c.getresponse()
                return r.status,r.read()
            finally:
                c.close()

        with self.assertRaises(ssl.SSLCertVerificationError):
            HTTPSConnection("127.0.0.1",home.server_port,timeout=3).connect()
        self.assertEqual(local("library")[0],401)
        self.assertEqual(local("lease",{"session":"x"*990})[0],401)
        self.assertEqual(local("lease",{"session":"x"*990},
                               {"Authorization":"Bearer invalid"})[0],401)
        code=issue(self.root)
        self.assertEqual(local("pair",{"code":code})[0],403)
        self.token=self.send("pair",{"code":code})[1]["token"]
        self.assertEqual(local("home",method="HEAD")[0],200)
        self.assertEqual(local("library")[0],200)
        headers={"Range":"bytes=3-5","X-Playback-Session":self.session}
        def media():
            return local("media/m-1",headers=headers)
        self.assertEqual(media()[0],403)
        lease={"id":"m-1","action":"start","session":self.session}
        self.assertEqual(local("lease",lease)[0],200)
        self.assertEqual(media(),(206,b"345"))
        self.assertEqual(self.stream()[:2],(206,b"345"))
        self.assertEqual(self.send("library",user="guest")[0],403)
        self.assertEqual(self.lease("stop"),200)
        self.assertEqual(media()[0],403)
        self.assertEqual(self.lease("start"),200)
        self.assertEqual(media(),(206,b"345"))
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i",
                            "color=black:s=128x72:d=1","-c:v","mpeg4",str(self.video)],check=True)
            headers["Range"]="bytes=0-"
            status,movie=media()
            self.assertEqual(status,206)
            self.assertEqual(movie,self.video.read_bytes())
            subprocess.run(["ffmpeg","-v","error","-xerror","-i","pipe:0","-f","null","-"],
                           input=movie,check=True)
        self.server.access.forget(digest(self.token))
        self.assertEqual(media()[0],401)

    def test_local_pairing_preserves_the_manual_invite(self):
        manual=issue(self.root)
        local=issue(self.root,local=True)
        self.assertEqual(self.send("pair",{"code":local},user="not-owner")[0],403)
        self.assertEqual(self.send("pair",{"code":local})[0],200)
        self.assertEqual(self.send("pair",{"code":local})[0],401)
        self.assertEqual(self.send("pair",{"code":manual})[0],200)

    def test_expired_local_invite_does_not_affect_manual_pairing(self):
        with patch("mobile.time.time",return_value=100):
            local=issue(self.root,local=True)
            manual=issue(self.root)
        with patch("mobile.time.time",return_value=161):
            self.assertEqual(self.send("pair",{"code":local})[0],401)
            self.assertEqual(self.send("pair",{"code":manual})[0],200)

    def test_pairing_boundary(self):
        self.assertEqual(self.send("library")[0],401)
        code=issue(self.root)
        self.assertEqual(self.send("pair",{"code":code},user="not-owner")[0],403)
        self.assertEqual(self.send("pair",{"code":"bad"})[0],401)
        with patch("mobile.time.time",return_value=9_000_000_000):
            self.assertEqual(self.send("pair",{"code":code})[0],401)
        self.pair()
        self.assertEqual(self.send("library",user="")[0],403)
        self.assertEqual(self.send("library")[0],200)
        self.assertEqual(self.send("search?q=The%20Bear")[1]["titles"][0]["name"],"The Bear")
        self.assertEqual(self.send("search?q=x")[0],400)
        self.assertEqual(self.send("disconnect",{"confirm":True})[0],200)
        self.assertEqual(self.send("library")[0],401)

    def test_catalogue_http_contract(self):
        self.assertEqual(self.send("search?q=X&page=1")[0],401)
        self.assertEqual(self.send("recommendations?type=movie")[0],401)
        self.pair()
        self.assertEqual(self.send("search?q=A%2BB&type=show&page=2&source=imdb")[1]["titles"],
                         ["A+B","show",2,"imdb"])
        self.assertEqual(self.send("search?q=X&page=1")[0],200)
        self.assertEqual(self.send("recommendations?type=movie")[1]["titles"],["movie"])
        for suffix in ("0","-1","1&type=person","1&source=bogus","1.1",""):
            self.assertEqual(self.send("search?q=test&page="+suffix)[0],400)
        self.assertEqual(self.send("recommendations?type=person")[0],400)

    def test_download_metadata_and_whole_file(self):
        self.pair()
        self.backend.library=lambda: dict(up=[dict(id="m-1",status="Ready"),
            dict(id="m-2",status="Ready"),dict(id="m-1",status="Queued")])
        (self.root/"m-2.mp4").symlink_to(self.video)
        first,link,queued=self.send("library")[1]["up"]
        self.assertEqual(first["bytes"],10)
        self.assertNotIn("bytes",link)
        self.assertNotIn("bytes",queued)
        self.assertEqual(self.backend.events,[])
        headers={"X-Playback-Session":self.session}
        self.assertEqual(self.send("media/m-1",headers=headers)[0],403)
        self.assertEqual(self.lease("start"),200)
        status,payload,info=self.send("media/m-1",headers=headers,method="HEAD")
        self.assertEqual((status,payload,info["Content-Length"]),(200,b"","10"))
        self.assertEqual(self.send("media/m-1",headers=headers)[:2],(200,self.video.read_bytes()))
        self.video.unlink()
        self.assertEqual(self.send("media/m-1",headers=headers)[0],404)
        self.assertEqual(self.lease("stop"),200)

    def test_title_actions_pairing_and_profile(self):
        self.backend.secondary = Backend(self.root)
        path = "profiles/alexa/title-actions"
        request = dict(id="e-12-2-9", action="subtitles", language="original")
        self.assertEqual(self.send(path, request)[0], 401)
        self.pair()
        self.assertEqual(self.send(path+"?id=malformed")[0], 400)
        self.assertEqual(self.send(path+"?id=e-12-2-9&next=1")[0], 200)
        self.assertEqual(self.send(path, request)[:2], (200, {"ok": True}))
        self.assertEqual(self.backend.secondary.events[-2:],
                         [("title-actions?id=e-12-2-9&next=1", None), ("title-actions", request)])
        self.assertEqual(self.backend.events, [])

    def test_original_subtitle_is_served_and_can_be_selected(self):
        raw = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nFixture.\n"
        (self.root/"m-1.jpn.vtt").write_text(raw)
        self.pair()
        with patch.object(self.backend, "call") as call:
            def route(path, payload=None):
                if path == "title-actions?id=m-1":
                    return dict(ok=True, title=dict(originalLanguage="jpn"))
                return dict(ok=True)
            call.side_effect = route
            self.assertEqual(self.send("captions?id=m-1&language=jpn")[:2], (200, {"text": raw}))
            self.assertEqual(self.send("track-preference", dict(id="m-1", subtitles="jpn"))[0], 200)

    def test_spanish_caption_requires_a_pairing(self):
        subtitle = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nBuenos días.\n"
        (self.root/"m-1.spa.vtt").write_text(subtitle)
        query = "captions?id=m-1&language=spa"
        self.assertEqual(self.send(query)[0], 401)
        self.pair()
        self.assertEqual(self.send(query)[:2], (200, {"text": subtitle}))
        self.assertEqual(self.send("captions?id=m-1&language=fra")[0], 400)

    def test_lease_denial_distinguishes_eviction_from_busy(self):
        self.pair()
        with patch.object(self.backend,"event",return_value=False):
            self.assertEqual(self.lease("start"),409)
            self.video.unlink()
            self.assertEqual(self.lease("start"),404)
            self.video.touch()
            self.assertEqual(self.lease("start"),404)
            self.video.unlink()
            self.video.symlink_to(self.root/"owner.json")
            self.assertEqual(self.lease("start"),404)
            self.assertEqual(self.lease("heartbeat"),409)

    def test_leases(self):
        self.assertEqual(self.stream()[0],401)
        self.pair()
        self.assertEqual(self.stream()[0],403)
        self.assertEqual(self.lease("start"),200)
        status,data,headers=self.stream()
        self.assertEqual((status,data,headers["Content-Range"]),(206,b"345","bytes 3-5/10"))
        self.assertEqual(self.stream("bytes=7-")[1],b"789")
        self.assertEqual(self.stream("bytes=-2")[1],b"89")
        self.assertEqual(self.stream("bytes=0-1","HEAD")[1],b"")
        self.assertEqual(self.stream("bytes=11-")[0],416)
        self.assertEqual(self.lease("heartbeat"),200)
        first=self.token
        self.pair()
        self.assertEqual(self.stream()[0],403)
        self.assertEqual(self.lease("stop"),409)
        self.token=first
        self.assertEqual(self.lease("stop"),200)
        self.assertEqual(self.stream()[0],403)
        self.assertEqual(self.lease("start"),200)
        with patch("mobile.time.monotonic",return_value=1e12):
            self.assertEqual(self.stream()[0],403)
        self.assertEqual(self.lease("start"),200)
        self.assertEqual(self.send("disconnect",{"confirm":True})[0],200)
        self.assertEqual(self.backend.events[-1][2],"stop")

    def test_future_language_requires_a_pairing_and_a_valid_episode_choice(self):
        payload = dict(id="e-2-2-1",language="ita")
        self.assertEqual(self.send("future-language",payload)[0],401)
        self.pair()
        self.assertEqual(self.send("future-language",dict(payload,id="m-2"))[0],400)
        self.assertEqual(self.send("future-language",dict(payload,language="fra"))[0],400)
        status, reply, _ = self.send("future-language",payload)
        self.assertEqual((status,reply),(200,{"language":"ita"}))
        self.assertEqual(self.backend.events[-1],("event",dict(payload,action="future-language")))

    def test_track_preferences_require_pairing_and_preserve_explicit_off(self):
        payload = dict(id="e-2-2-1", subtitles="off")
        self.assertEqual(self.send("track-preference", payload)[0], 401)
        self.pair()
        self.assertEqual(self.send("track-preference", dict(id="m-2"))[0], 400)
        self.assertEqual(self.send("track-preference", dict(payload, audio="ja"))[0], 400)
        self.assertEqual(self.send("track-preference", dict(payload, subtitles="jpn"))[0], 400)
        self.assertEqual(self.send("track-preference", payload)[:2], (200, {"ok": True}))
        self.assertEqual(self.backend.events[-1], ("event", dict(payload, action="track-preference", audio=None)))
        self.assertEqual(self.send("track-preference", dict(id="m-2", audio="jpn"))[0], 200)

    def test_original_is_a_valid_future_choice(self):
        self.pair()
        payload = dict(id="e-2-2-1", language="original")
        self.assertEqual(self.send("future-language", payload)[:2], (200, {"language": "original"}))
        self.assertEqual(self.backend.events[-1], ("event", dict(payload, action="future-language")))

    def test_no_other_controls(self):
        self.pair()
        self.assertEqual(self.send("home")[0],404)
        self.assertEqual(self.lease("complete"),400)
        self.assertEqual(self.lease("pin"),400)
        self.assertEqual(self.send("media/../owner.json")[0],403)
        self.assertEqual(self.lease("start"),200)
        self.video.unlink()
        self.video.symlink_to(self.root/"owner.json")
        self.assertEqual(self.stream()[0],404)
        for value in ("bytes=4-1","bytes=1-2,3-4","items=0-1","bytes=-0","bytes=-"):
            self.assertIsNone(span(value,100))

    def test_empty_secondary_profile_does_not_inherit_owner_feed_or_cache(self):
        store(self.root/"lan-cache.json",{"token":"private"})
        store(self.root/"daily.json",dict(up=[dict(name="Owner")],collections=[dict(cards=[dict(name="Private")])]))
        (self.root/"media-cache").mkdir()
        store(self.root/"media-cache/state.json",dict(items={"m-1":dict(name="Owner")}))
        backend=Companion(self.root).for_viewer("alexa")
        self.assertEqual(backend.prefix,"/private/api/profiles/alexa/")
        backend.call=lambda path: dict(items={},up={})
        data=backend.library()
        for field in ("up","discover","ready","movies","episodes","library"):
            self.assertEqual(data[field],[])
        self.assertEqual(data["viewer"],"alexa")

    def test_only_legacy_owner_can_accept_a_response_without_viewer(self):
        store(self.root/"lan-cache.json",{"token":"private"})
        owner=Companion(self.root)
        guest=owner.for_viewer("alexa")
        with patch("mobile.HTTPConnection") as conn:
            reply=conn.return_value.getresponse.return_value
            reply.status=200
            reply.read.return_value=b'{"items":{}}'
            self.assertTrue(owner.call("state") is not None)
            with self.assertRaises(OSError):
                guest.call("state")
            reply.read.return_value=b'{"viewer":"alexa","items":{}}'
            self.assertEqual(guest.call("state")["viewer"], "alexa")
            with self.assertRaises(OSError):
                owner.call("state")

    def test_profile_leases_captions_and_outbox_are_isolated(self):
        self.pair()
        self.backend.secondary=Backend(self.root)
        self.backend.secondary.owns=lambda _:False
        self.assertEqual(self.lease("start"),200)
        headers={"X-Playback-Session":self.session}
        self.assertEqual(self.send("profiles/alexa/media/m-1",headers=headers)[0],403)
        self.assertEqual(self.send("profiles/alexa/captions?id=m-1&language=ita")[0],403)
        payload=dict(id="m-1",session=self.session,action="start")
        self.assertEqual(self.send("profiles/alexa/lease",payload)[0],403)
        self.assertEqual(self.send("profiles/unknown/trakt")[0],404)
        self.assertEqual(self.send("profiles/alexa/trakt",{"op":"rate"})[0],200)
        self.assertEqual(self.backend.secondary.events[0][0],"trakt")
        self.assertEqual(len(self.backend.events),1)
        self.backend.secondary.owns=lambda _:True
        self.assertEqual(self.send("profiles/alexa/lease",payload)[0],200)
        self.assertEqual(self.send("profiles/alexa/media/m-1",headers=headers)[0],200)
        self.backend.secondary.owns=lambda _:False
        self.assertEqual(self.send("profiles/alexa/media/m-1",headers=headers)[0],403)
        self.assertEqual(self.stream()[0],206)

    def test_shelf_adaptation(self):
        f=self.root
        store(f/"lan-cache.json",{"token":"private"})
        store(f/"daily.json",dict(up=[dict(name="Two",slug="two",season=2,episode=3),dict(name="First")],
                                   collections=[dict(cards=[dict(name="Third",summary="hi")])]))
        (f/"media-cache").mkdir()
        store(f/"media-cache/state.json",dict(items={"e-2-2-3":dict(name="Two",season=2,episode=3,secret="private")}))
        b=Companion(f)
        b.call=lambda x: dict(up={"two|2|3|Two":"e-2-2-3"},films=[dict(id="m-1",name="Film")],
                              items={"e-2-2-3":dict(status="Ready", original_language="jpn", intro={"start":5, "end":18}),
                                     "m-1":dict(status="Queued", detail="Waiting for cache space",
                                                intro={"start":True, "end":18})},
                              trackPreferences={"2":{"audio":"jpn","subtitles":"off"}},
                              futureLanguages={"2":"eng"},futureLanguageAfter={"2":[2,2]})
        data=b.library()
        self.assertEqual([x["name"] for x in data["up"]],["Two","First"])
        self.assertEqual(data["up"][0]["status"],"Ready")
        self.assertEqual(data["up"][0]["original_language"],"jpn")
        self.assertEqual(data["library"][0]["detail"],"Waiting for cache space")
        self.assertEqual(data["up"][0]["intro"], {"start": 5.0, "end": 18.0})
        self.assertIs(type(data["up"][0]["intro"]["start"]), float)
        self.assertNotIn("intro", data["library"][0])
        self.assertIn("skip-intro", data["capabilities"])
        self.assertIn("track-preferences",data["capabilities"])
        self.assertEqual(data["trackPreferences"],{"2":{"audio":"jpn","subtitles":"off"}})
        self.assertEqual(data["futureLanguageAfter"],{"2":[2,2]})
        self.assertEqual(data["futureLanguages"],{"2":"eng"})
        self.assertEqual(data["library"][0]["status"],"Queued")
        self.assertEqual(data["discover"][0]["synopsis"],"hi")

    def test_prioritize_and_health_forwarding(self):
        payload = dict(id="e-2-2-1")
        self.assertEqual(self.send("prioritize", payload)[0], 401)
        self.pair()
        self.assertEqual(self.send("prioritize", dict(id="bad"))[0], 400)
        status, reply, _ = self.send("prioritize", payload)
        self.assertEqual((status, reply), (200, {"ok": True, "prioritized": True}))
        self.assertEqual(self.backend.events[-1], ("event", dict(id="e-2-2-1", action="prioritize")))
        f = self.root
        store(f/"lan-cache.json", {"token": "private"})
        store(f/"daily.json", dict(up=[dict(name="Two", slug="two", season=2, episode=3)]))
        (f/"media-cache").mkdir(exist_ok=True)
        store(f/"media-cache/state.json", dict(items={"e-2-2-3": dict(name="Two", season=2, episode=3)}))
        b = Companion(f)
        b.call = lambda x: dict(
            up={"two|2|3|Two": "e-2-2-3"}, films=[],
            items={"e-2-2-3": dict(status="Queued", prioritized=True, stage="Downloading")},
            health=dict(status="degraded", code="low_disk", message="Mini disk low"),
        )
        data = b.library()
        self.assertIn("prioritize", data["capabilities"])
        self.assertIn("health", data["capabilities"])
        self.assertEqual(data["health"]["code"], "low_disk")
        self.assertTrue(data["up"][0]["prioritized"])
        self.assertEqual(data["up"][0]["stage"], "Downloading")
        self.assertNotIn("private",json.dumps(data))

    def test_server_and_device_management(self):
        legacy_key = digest("legacy-token")
        store(self.root/"devices.json", {legacy_key: 9_000_000_000.0})
        self.assertEqual(self.send("server")[0], 401)
        self.assertEqual(self.send("devices")[0], 401)
        code = issue(self.root)
        self.token = self.send("pair", {"code": code, "name": "Test iPhone"})[1]["token"]
        status, devices, _ = self.send("devices")
        self.assertEqual(status, 200)
        self.assertEqual(len(devices["devices"]), 2)
        self.assertTrue(devices["devices"][0]["current"])
        self.assertEqual(devices["devices"][0]["name"], "Test iPhone")
        self.assertFalse(devices["devices"][1]["current"])
        self.assertEqual(devices["devices"][1]["id"], legacy_key[:12])
        self.assertEqual(self.send("devices/revoke", {"id": devices["devices"][0]["id"]})[0], 400)
        status, invite, _ = self.send("devices/pair", {"confirm": True},
                                      headers={"Host": "mini.example.ts.net:10443"})
        self.assertEqual(status, 200)
        self.assertEqual(invite["origin"], "https://mini.example.ts.net:10443")
        self.assertEqual(len(invite["code"]), 12)
        status, reply, _ = self.send("devices/revoke", {"id": legacy_key[:12]})
        self.assertEqual((status, reply), (200, {"ok": True, "revoked": 1}))
        self.assertEqual(len(self.send("devices")[1]["devices"]), 1)
        self.backend.call = lambda path, payload=None: (
            {"bytes": 100, "limit": 500, "items": []} if path == "mini" and payload is None else {"ok": True}
        )
        status, snap, _ = self.send("server")
        self.assertEqual(status, 200)
        self.assertEqual((snap["devicesCount"], snap["tailscale"]), (1, True))
        self.assertEqual(self.send("server/retry", {"id": "m-1"})[0], 200)
        self.assertEqual(self.send("server/retry", {"id": "bad"})[0], 400)
        self.assertEqual(self.send("server/remove", {"id": "m-1"})[0], 200)
        self.assertEqual(self.send("server/refresh", {"confirm": True})[0], 200)
        self.assertEqual(self.send("server/picture", {"enabled": True, "targetMbps": 24})[0], 200)
        self.assertEqual(self.send("server/picture", {"targetMbps": 99})[0], 400)
