import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import HTTPServer, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

import cache_media as media
import cache_policy as policy
import cache_subtitles as subtitles
from cache_server import Service
import trakt_api


SHOW = dict(title='Example',ids=dict(trakt=12,imdb='tt1234567',slug='example'))
FILM = dict(title='Movie Name',year=2020,runtime=140,ids=dict(trakt=31,imdb='tt7654321'))
CURRENT = dict(policy.episode(SHOW,2,11),aired=True)
NEXT = dict(policy.episode(SHOW,2,12),aired=True)
FILM_ITEM = dict(policy.movie(FILM),aired=True)
NOW = dt.datetime.fromisoformat('2026-12-14T12:00:00+00:00').timestamp()


class MediaCache(unittest.TestCase):
    def setUp(self):
        trial=tempfile.TemporaryDirectory()
        self.addCleanup(trial.cleanup)
        self.root=Path(trial.name)
        self.root.joinpath('media').mkdir()
        # Fixture media are tiny files, so the bitrate floor has its own tests.
        usable=patch.object(media.cache_picture,'usable_source',return_value=True)
        usable.start()
        self.addCleanup(usable.stop)
        self.now=NOW
        self.cache=policy.State(self.root/'state.json',self.root/'media',lambda:self.now)

    def sync(self,watched=(),hot=(),movie_plays=None):
        self.cache.update([CURRENT],{'card':CURRENT['id']},[FILM_ITEM],list(hot),set(watched),
                          movie_plays=movie_plays)

    def test_worker_schedules_retries_by_failure_and_media_kind(self):
        cases = (
            (CURRENT, media.Unavailable, 300),
            (FILM_ITEM, media.Unavailable, 3600),
            (CURRENT, RuntimeError, 3600),
            (CURRENT, media.WaitingForSpace, -900),
            (CURRENT, media.EngineBusy, -60),
            (CURRENT, media.CatalogUnavailable, -120),
            (FILM_ITEM, media.CatalogUnavailable, -120),
        )
        for item, failure, delay in cases:
            with self.subTest(kind=item['kind'], failure=failure.__name__):
                with tempfile.TemporaryDirectory(dir=self.root) as directory:
                    base = Path(directory)
                    (base/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
                    svc = Service(base, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
                    self.now = NOW
                    svc.state.now = lambda: self.now
                    episodes, movies = ([item], []) if item['kind'] == 'series' else ([], [item])
                    links = {'card':item['id']} if episodes else {}
                    svc.state.update(episodes, links, movies, [], set())
                    svc.trakt_ok.set()

                    def fail_source(*args, **kwargs):
                        svc.stop.set()
                        raise failure('test failure')

                    with svc.search_pool, patch.object(media, 'acquire', side_effect=fail_source) as acquire:
                        # Stop on the first attempt even if the fixture never becomes eligible.
                        with patch.object(svc.state.wake, 'wait', side_effect=lambda _: svc.stop.set()):
                            svc.download(media.PORT_PAIRS[0])
                    acquire.assert_called_once()
                    deadline = NOW + abs(delay)
                    persisted = json.loads(svc.state.path.read_text())
                    self.assertEqual(persisted['retry'][item['id']], deadline if delay > 0 else -deadline)
                    self.now = deadline - 1
                    self.assertIsNone(svc.state.task())
                    self.now = deadline
                    self.assertEqual(svc.state.task()['id'], item['id'])

    def test_shared_youtube_topics_routes_and_storage(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        config=dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48)
        svc=Service(self.root,config)
        self.addCleanup(svc.search_pool.shutdown)
        path=svc.prefix+'/api/youtube/topics'
        state=svc.prefix+'/api/state'

        with ThreadingHTTPServer(('127.0.0.1',0),svc.handler()) as http:
            worker=threading.Thread(target=http.serve_forever)
            worker.start()

            def request(method, url, payload=None):
                client=HTTPConnection('127.0.0.1',http.server_port,timeout=2)
                try:
                    client.request(method,url,payload)
                    reply=client.getresponse()
                    body=reply.read()
                    return reply.status,json.loads(body) if body else None
                finally:
                    client.close()

            try:
                virgin={'revision':0,'topics':None}
                self.assertEqual(request('GET',state)[1]['youtubeTopics'],virgin)
                self.assertEqual(request('POST','/'+'b'*48+'/api/youtube/topics','{"topics":[]}')[0],404)
                self.assertEqual(request('GET',path)[0],404)
                invalid=[None,{}, {'topics':'coffee'}, {'topics':['coffee','coffee']},
                         {'topics':['unknown']}, {'topics':[{}]}, {'topics':[], 'extra':True}]
                for payload in invalid:
                    with self.subTest(payload=payload):
                        self.assertEqual(request('POST',path,json.dumps(payload))[0],400)
                self.assertEqual(request('POST',path,'{')[0],400)
                self.assertEqual(request('POST',path,' '*2049)[0],400)
                self.assertEqual(request('GET',state)[1]['youtubeTopics'],virgin)
                self.assertFalse(svc.youtube_topics.path.exists())

                with ThreadPoolExecutor(max_workers=2) as writers:
                    results=list(writers.map(lambda payload:request('POST',path,json.dumps(payload)),
                                             [{'topics':['coffee','travel']},{'topics':['design']}]))
                self.assertEqual([status for status,_ in results],[200,200])
                self.assertEqual(sorted(body['revision'] for _,body in results),[1,2])
                self.assertEqual(results[0][1]['topics'],['travel','coffee'])
                latest=max((body for _,body in results),key=lambda body:body['revision'])
                self.assertEqual(request('GET',state)[1]['youtubeTopics'],latest)
                with patch('youtube_discovery.policy.save',side_effect=OSError('fixture write failure')):
                    self.assertEqual(request('POST',path,'{"topics":[]}')[0],503)
                    self.assertEqual(request('GET',state)[1]['youtubeTopics'],latest)
                self.assertEqual(json.loads(svc.youtube_topics.path.read_text()),latest)

                cleared={'revision':3,'topics':[]}
                self.assertEqual(request('POST',path,'{"topics":[]}'),(200,cleared))
                self.assertEqual(request('GET',state)[1]['youtubeTopics'],cleared)
                restarted=Service(self.root,config)
                self.addCleanup(restarted.search_pool.shutdown)
                self.assertEqual(restarted.youtube_topics.snapshot(),cleared)
            finally:
                http.shutdown()
                worker.join()

    def test_room_name_comes_from_private_mapping_not_payload(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        (self.root/'settings.local.json').write_text(json.dumps({'tv_rooms':{'10.77.0.22':'Study'}}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        with HTTPServer(('127.0.0.1',0),svc.handler()) as http, patch.object(svc,'event',return_value=True) as event:
            for peer,label in [('10.77.0.22','Study'),('10.77.0.22, 10.77.0.99','TV')]:
                worker=threading.Thread(target=http.handle_request,daemon=True)
                worker.start()
                client=HTTPConnection('127.0.0.1',http.server_port,timeout=2)
                client.request('POST',svc.prefix+'/api/event',json.dumps({'action':'checkpoint','source':'iPhone'}),
                               {'X-Forwarded-For':peer})
                self.assertTrue(json.loads(client.getresponse().read())['ok'])
                self.assertEqual(event.call_args.args[0]['source'],label)
                client.close()
                worker.join(2)

    def test_corner_frames_require_private_prefix_and_state_does_not_start_relay(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        jpeg=b'\xff\xd8example\xff\xd9'
        with HTTPServer(('127.0.0.1',0),svc.handler()) as http:
            worker=threading.Thread(target=http.serve_forever,args=(.01,),daemon=True)
            worker.start()
            client=HTTPConnection('127.0.0.1',http.server_port,timeout=2)
            def get(path):
                client.request('GET',path)
                response=client.getresponse()
                return response.status,response.getheader('Content-Type'),response.read()
            try:
                with patch.object(svc.corner,'frame',side_effect=[None,jpeg]) as frame:
                    self.assertTrue(json.loads(get(svc.prefix+'/api/state')[2])['corner'])
                    self.assertEqual(get('/'+'b'*48+'/api/corner/frame?t=1')[0],404)
                    frame.assert_not_called()
                    self.assertEqual(get(svc.prefix+'/api/corner/frame?t=1')[0],503)
                    self.assertEqual(get(svc.prefix+'/api/corner/frame?t=2'),(200,'image/jpeg',jpeg))
            finally:
                client.close()
                http.shutdown()
                worker.join()

    def complete(self,item):
        staged = self.root/'checked.mp4'
        staged.write_bytes(b'complete')
        self.assertTrue(self.cache.commit(item['id'],staged,duration=8400 if item['kind']=='movie' else None))

    def test_shared_resume_across_sessions_and_service_restart(self):
        self.sync()
        self.complete(CURRENT)
        identity=CURRENT['id']
        divano,letto='divano-play-1','letto-play-1'
        original=dict(position=180,duration=1280)
        later=dict(position=196,duration=1280)
        self.assertTrue(self.cache.seed_resume(identity,original))
        self.assertTrue(self.cache.claim(identity,divano,'start',resume=True))
        self.assertEqual(self.cache.resume(identity),{'resume':original})
        self.assertTrue(self.cache.checkpoint(identity,divano,1,later))
        self.assertTrue(self.cache.claim(identity,divano,'stop'))
        self.assertTrue(self.cache.checkpoint(identity,divano,1,original))
        restored=policy.State(self.cache.path,self.cache.media,lambda:self.now)
        self.assertEqual(restored.public()['resume'][identity],later)
        self.assertTrue(restored.claim(identity,letto,'start',resume=True))
        self.assertEqual(restored.resume(identity),{'resume':later})
        self.assertFalse(restored.checkpoint(identity,divano,2,original))
        self.assertFalse(restored.checkpoint(identity,letto,1,dict(position=180,duration=0)))
        self.assertTrue(restored.claim(identity,letto,'complete'))
        self.assertFalse(restored.checkpoint(identity,letto,2,later))
        self.assertTrue(restored.seed_resume(identity,original))
        self.assertEqual(restored.public()['resume'][identity],None)
        self.assertIn(identity,restored.live())

    def test_resume_replays_a_pending_checkpoint_before_reopening(self):
        self.sync()
        self.complete(CURRENT)
        identity=CURRENT['id']
        previous,current='divano-old-1','divano-new-1'
        self.assertTrue(self.cache.claim(identity,previous,'start',resume=True))
        checkpoint=dict(position=152,duration=1400)
        self.assertTrue(self.cache.claim(identity,current,'start',resume=True,
                                         recover=dict(session=previous,step=5,point=checkpoint)))
        self.assertEqual(self.cache.resume(identity),{'resume':checkpoint})
        self.assertFalse(self.cache.checkpoint(identity,previous,6,dict(position=158,duration=1400)))
        self.assertTrue(self.cache.claim(identity,'older-launcher','start'))
        self.assertTrue(self.cache.checkpoint(identity,current,1,dict(position=170,duration=1400)))

    def test_timeout_resumes_once_only_after_progress(self):
        choice = ((0, 2160), 'a'*40, 0, 60_000_000)
        rates = media.DownloadRates(self.root/'rate')
        raw = self.root/'source'
        def attempt(size, finish):
            raw.unlink(missing_ok=True)
            calls = []
            def transfer(args, check, timeout):
                calls.append(args[:])
                if len(calls) == 1:
                    with raw.open('wb') as out:
                        out.truncate(size)
                else:
                    self.assertEqual(args.count('--continue-at'), 1)
                    self.assertEqual(raw.stat().st_size, size)
                    self.assertEqual(args[-1], calls[0][-1])
                    if finish:
                        with raw.open('ab') as out:
                            out.truncate(choice[3])
                        return True
                raise subprocess.TimeoutExpired(args, timeout)
            with (patch.object(media.socket, 'socket'), patch.object(media.subprocess, 'Popen'),
                  patch.object(media, 'engine_ready'), patch.object(media, 'run', side_effect=transfer)):
                result = media.download_source(choice, self.root, lambda: False, lambda n: True,
                                               media.PORT_PAIRS[0], rates)
            return result, len(calls)
        self.assertEqual(attempt(25_000_000, True), (raw, 2))
        self.assertEqual(attempt(25_000_000, False), (None, 2))
        self.assertEqual(attempt(0, False), (None, 1))

    def test_preempted_uhd_resumes_only_the_same_source(self):
        choice = ((0, 2160), 'a'*40, 0, 50_000_000)
        rates = media.DownloadRates(self.root/'rate')
        def stop(args, check, timeout):
            self.assertNotIn('--continue-at', args)
            Path(args[-2]).write_bytes(b'prefix')
            raise media.Interrupted()

        def resume(args, check, timeout):
            self.assertEqual(args[args.index('--continue-at')+1], '-')
            raw = Path(args[-2])
            self.assertEqual(raw.read_bytes(), b'prefix')
            with raw.open('ab') as out:
                out.truncate(50_000_000)
            return True

        def attempt():
            return media.acquire(CURRENT, 'fixture', self.root, lambda *args: True,
                                 stopped, lambda size: True, media.PORT_PAIRS[0], rates,
                                 minimum_height=2160, prepare_source=lambda raw, trial: (raw, {}, 1200))

        with ExitStack() as stack:
            listing = stack.enter_context(patch.object(media, 'candidates', return_value=[choice]))
            stack.enter_context(patch.object(media.socket, 'socket'))
            stack.enter_context(patch.object(media.subprocess, 'Popen'))
            stack.enter_context(patch.object(media, 'engine_ready'))
            run = stack.enter_context(patch.object(media, 'run', side_effect=stop))
            stopped = Mock(side_effect=[False, True])
            with self.assertRaises(media.Interrupted):
                attempt()
            for identity, other in [(NEXT['id'], choice), (CURRENT['id'], (*choice[:2], 1, choice[3]))]:
                with media.paused_uhd(self.root, identity, other, self.root):
                    self.assertFalse((self.root/'source').exists())
            stopped = lambda: False
            listing.return_value = [(*choice[:2], n, choice[3]) for n in range(1, 8)] + [choice]
            run.side_effect = resume
            self.assertEqual(attempt(), choice)
            self.assertFalse(list(self.root.glob('paused-uhd-*')))

    def test_source_router_switches_without_retrying_a_partial(self):
        slow, faster = 'a'*40, 'b'*40
        attempted = []
        engine = MagicMock()
        engine.__enter__.return_value.poll.return_value = 0
        commit = Mock(return_value=True)
        video = dict(codec_name='h264',height=720,pix_fmt='yuv420p',bit_rate='3000000')
        audio = [dict(index=1,codec_name='aac',tags={'language':'eng'})]
        def run(args, interrupted, timeout):
            if args[0] == media.FFMPEG:
                Path(args[-1]).write_bytes(b'validated fixture')
                return True
            info_hash = args[-1].split('/')[-2]
            floor = int(args[args.index('--speed-limit')+1])
            attempted.append((info_hash,floor))
            received = 1_000_000 if info_hash == slow else 30_000_000
            with Path(args[-2]).open('wb') as output:
                output.truncate(received)
            return info_hash == faster
        with ExitStack() as stack:
            stack.enter_context(patch.object(media,'fetch_listing',return_value=[]))
            stack.enter_context(patch.object(media,'select',return_value=[
                ((1,),slow,0,50_000_000),((1,),faster,0,50_000_000)]))
            stack.enter_context(patch.object(media.socket,'socket'))
            stack.enter_context(patch.object(media.subprocess,'Popen',return_value=engine))
            stack.enter_context(patch.object(media,'engine_ready'))
            stack.enter_context(patch.object(media,'run',side_effect=run))
            stack.enter_context(patch.object(media.time,'monotonic',side_effect=range(6)))
            stack.enter_context(patch.object(media,'probe',return_value=(video,audio,[],1200)))
            stack.enter_context(patch.object(media,'decode_sample',return_value=True))
            stack.enter_context(patch.object(media.cache_subtitles,'extract',return_value={}))
            media.acquire(CURRENT,'fixture',self.root,commit,lambda:False,
                          lambda size:True,media.PORT_PAIRS[0],media.DownloadRates(self.root/'rate'))
        self.assertEqual(attempted,[(slow,media.TRIAL_MIN_SPEED),(faster,media.TRIAL_MIN_SPEED)])
        commit.assert_called_once()

    def test_toastflix_runs_after_torrent_attempt_and_ignores_external_or_wrong_episode(self):
        url = 'https://cdn.example.com/episode.mp4'
        streams = [
            dict(title='Example S02E11', externalUrl='https://example.com/watch'),
            dict(title='Example S02E12', url='https://cdn.example.com/next.mp4'),
            dict(title='Example S01E11', url='https://cdn.example.com/playlist.m3u8'),
            dict(title='📁 Example E11\n🗣️ 🇮🇹', url=url),
        ]
        timeline = []
        choice = ((), 'a'*40, 0, 40_000_000)

        def fetch(endpoint, video, kind):
            self.assertEqual((video, kind), (CURRENT['imdb']+':2:11', 'series'))
            timeline.append(endpoint)
            return streams if endpoint == media.TOASTFLIX else []

        def torrent(*_args):
            timeline.append('torrent')

        def direct(url, headers, trial, *_args, preferred_language, **_kwargs):
            self.assertEqual(preferred_language, 'ita')
            timeline.append(url)
            return trial/'source.mp4'

        ready = (self.root/'ready.mp4', {}, 1200)
        commit = Mock(return_value=True)
        with (patch.object(media, 'fetch_listing', side_effect=fetch),
              patch.object(media, 'select', return_value=[choice]),
              patch.object(media, 'download_source', side_effect=torrent),
              patch.object(media, 'download_toastflix', side_effect=direct),
              patch.object(media, 'prepare', return_value=ready)):
            primary = media.acquire(CURRENT, 'fixture', self.root, commit, lambda: False,
                                    lambda _: True, media.PORT_PAIRS[0], None)
        self.assertEqual(timeline, ['fixture', 'torrent', media.TOASTFLIX, url])
        self.assertEqual(primary[1], 'toastflix')
        commit.assert_called_once_with(*ready)

    def test_acquire_separates_unreachable_catalogs_from_missing_sources(self):
        def run(listing):
            with patch.object(media, 'fetch_listing', side_effect=listing):
                media.acquire(CURRENT, 'fixture', self.root, Mock(), lambda: False,
                              lambda _: True, media.PORT_PAIRS[0], None)
        with self.assertRaisesRegex(media.CatalogUnavailable, 'stremio .*toastflix'):
            run(lambda *_: None)
        with self.assertRaisesRegex(media.Unavailable, 'No eligible'):
            run(lambda *_: [])

    def test_toastflix_transfer_checks_public_dns_and_rejects_partial_responses(self):
        url = 'https://cdn.example.com/episode.mp4'
        headers = {'Referer': 'https://example.com/', 'Cookie': 'ignore',
                   'User-Agent': 'invalid\r\nInjected: true'}
        records = [(None, None, None, '', ('127.0.0.1', 443))]
        with (patch.object(media.socket, 'getaddrinfo', return_value=records),
              patch.object(media, 'run') as run):
            self.assertIsNone(media.download_toastflix(url, headers, self.root,
                                                       lambda: False, lambda _: True))
            run.assert_not_called()

        def transfer(command, *_args):
            self.assertIn('cdn.example.com:443:1.1.1.1', command)
            self.assertNotIn('--location', command)
            self.assertEqual(command.count('--header'), 1)
            self.assertIn('Referer: https://example.com/', command)
            (self.root/'source.mp4').write_bytes(b'\x00\x00\x00\x18ftypisom')
            (self.root/'headers').write_bytes(b'HTTP/1.1 206 Partial Content\r\n\r\n')
            return True

        records.append((None, None, None, '', ('1.1.1.1', 443)))
        with (patch.object(media.socket, 'getaddrinfo', return_value=records),
              patch.object(media, 'run', side_effect=transfer)):
            self.assertIsNone(media.download_toastflix(url, headers, self.root,
                                                       lambda: False, lambda _: True))

    def test_incomplete_sources_cool_down_per_episode_across_restarts(self):
        choices = [((4,), letter * 40, 0, 40_000_000) for letter in 'abcdefg']
        engine = MagicMock()
        engine.__enter__.return_value.poll.return_value = 0
        ledger = self.root/'failed-sources.sqlite3'
        failures = media.FailedSources(ledger, clock=lambda: self.now)
        attempted = []

        def stalled(args, interrupted, timeout):
            attempted.append(args[-1].split('/')[-2])
            return False

        def acquire(budget):
            media.acquire(CURRENT, 'fixture', self.root, Mock(), lambda: False, budget,
                          media.PORT_PAIRS[0], media.DownloadRates(self.root/'rate'),
                          failures=failures)

        with ExitStack() as stack:
            stack.enter_context(patch.object(media, 'fetch_listing', return_value=[]))
            stack.enter_context(patch.object(media, 'select', return_value=choices))
            stack.enter_context(patch.object(media.socket, 'socket'))
            stack.enter_context(patch.object(media.subprocess, 'Popen', return_value=engine))
            stack.enter_context(patch.object(media, 'engine_ready'))
            stack.enter_context(patch.object(media, 'run', side_effect=stalled))
            stack.enter_context(patch.object(media.time, 'monotonic', side_effect=lambda: self.now))

            with self.assertRaises(media.WaitingForSpace):
                acquire(lambda size: False)
            self.assertEqual(attempted, [])
            with self.assertRaises(media.Unavailable):
                acquire(lambda size: True)
            self.now += 300
            with self.assertRaises(media.Unavailable):
                acquire(lambda size: True)
            self.assertEqual(attempted, [choice[1] for choice in choices])

            failures = media.FailedSources(ledger, clock=lambda: self.now)
            with self.assertRaisesRegex(media.Unavailable, 'No eligible'):
                acquire(lambda size: True)
            self.assertEqual(len(attempted), len(choices))
            self.assertEqual(failures.eligible(NEXT['id'], choices), choices)
            new_choice = ((4,), 'h' * 40, 0, 40_000_000)
            choices.append(new_choice)
            with self.assertRaises(media.Unavailable):
                acquire(lambda size: True)
            self.assertEqual(attempted, [choice[1] for choice in choices])
            with self.assertRaisesRegex(media.Unavailable, 'No eligible'):
                acquire(lambda size: True)

            self.now += media.INCOMPLETE_TRANSFER_COOLDOWN
            self.assertEqual(failures.eligible(CURRENT['id'], choices), choices)

    def test_preferred_episode_is_committed_with_requested_audio_and_pending_captions(self):
        engine = MagicMock()
        engine.__enter__.return_value.poll.return_value = 0
        video = dict(codec_name='h264',height=720,pix_fmt='yuv420p',bit_rate='3000000')
        english = dict(index=1,codec_name='aac',tags={'language':'eng'})
        italian = dict(index=2,codec_name='aac',tags={'language':'ita'})
        track = dict(index=3,codec_name='subrip',tags={'language':'ita'})
        commit = Mock(return_value=True)
        ffmpeg = []
        def run(args, interrupted, timeout):
            if args[0] == media.FFMPEG:
                ffmpeg.append(args)
                Path(args[-1]).write_bytes(b'validated fixture')
            else:
                with Path(args[-2]).open('wb') as output:
                    output.truncate(30_000_000)
            return True

        item = dict(CURRENT,preferred_language='ita')
        choices = [((4,),letter*40,0,50_000_000) for letter in 'abcd']
        failures = media.FailedSources(self.root/'failed-sources.sqlite3', clock=lambda: self.now)
        with ExitStack() as stack:
            stack.enter_context(patch.object(media,'fetch_listing',return_value=[]))
            stack.enter_context(patch.object(media,'select',return_value=choices))
            stack.enter_context(patch.object(media.socket,'socket'))
            stack.enter_context(patch.object(media.subprocess,'Popen',return_value=engine))
            stack.enter_context(patch.object(media,'engine_ready'))
            stack.enter_context(patch.object(media,'run',side_effect=run))
            stack.enter_context(patch.object(media,'probe',side_effect=[
                (video,[english],[],1200)] + [(video,[english,italian],[track],1200),(video,[italian],[],1200)]*3))
            stack.enter_context(patch.object(media,'decode_sample',return_value=True))
            extract = stack.enter_context(patch.object(subtitles,'extract',return_value={}))
            stack.enter_context(patch.object(subtitles,'find_missing',return_value={}))
            transcribe = stack.enter_context(patch.object(subtitles,'transcribe_episode'))
            result = media.acquire(item,'fixture',self.root,commit,lambda:False,
                                   lambda size:True,media.PORT_PAIRS[0],media.DownloadRates(self.root/'rate'),
                                   failures=failures)
        self.assertEqual(len(ffmpeg),1)
        self.assertIn('0:2',ffmpeg[0])
        self.assertNotIn('0:1',ffmpeg[0])
        self.assertEqual(extract.call_args.kwargs['codes'],('ita',))
        commit.assert_called_once()
        self.assertEqual(commit.call_args.args[1], {})
        self.assertEqual(result, choices[1])
        transcribe.assert_not_called()
        self.assertEqual(failures.eligible(item['id'], choices, 'primary:ita'), choices[1:])
        self.assertEqual(failures.eligible(item['id'], choices, 'primary:eng'), choices)
        self.now += media.UNVERIFIED_CAPTIONS_COOLDOWN
        self.assertEqual(failures.eligible(item['id'], choices, 'primary:ita'), choices[1:])

    def test_acquire_commits_the_first_playable_copy_without_trying_a_donor(self):
        first, alternative = 'a'*40, 'b'*40
        engine = MagicMock()
        engine.__enter__.return_value.poll.return_value = 0
        video = dict(codec_name='h264',height=720,pix_fmt='yuv420p',bit_rate='3000000')
        audio = [dict(index=1,codec_name='aac',tags={'language':'eng'})]
        attempted = []
        def run(args, interrupted, timeout):
            if args[0] == media.FFMPEG:
                Path(args[-1]).write_bytes(b'validated fixture')
                return True
            info_hash = args[-1].split('/')[-2]
            attempted.append(info_hash)
            if info_hash == alternative:
                return False
            with Path(args[-2]).open('wb') as output:
                output.truncate(30_000_000)
            return True
        def commit(path, captions, duration):
            self.assertEqual(path.read_bytes(),b'validated fixture')
            return True
        with ExitStack() as stack:
            stack.enter_context(patch.object(media,'fetch_listing',return_value=[]))
            stack.enter_context(patch.object(media,'select',return_value=[
                ((3,),first,0,50_000_000),((2,),alternative,0,50_000_000)]))
            stack.enter_context(patch.object(media.socket,'socket'))
            stack.enter_context(patch.object(media.subprocess,'Popen',return_value=engine))
            stack.enter_context(patch.object(media,'engine_ready'))
            stack.enter_context(patch.object(media,'run',side_effect=run))
            stack.enter_context(patch.object(media,'probe',return_value=(video,audio,[],1200)))
            stack.enter_context(patch.object(media,'decode_sample',return_value=True))
            media.acquire(CURRENT,'fixture',self.root,commit,lambda:False,
                          lambda size:True,media.PORT_PAIRS[0],media.DownloadRates(self.root/'rate'))
        self.assertEqual(attempted,[first])

    def test_blend_swap_requires_idle_playback_and_preserves_existing_captions(self):
        self.sync()
        self.complete(CURRENT)
        identity = CURRENT['id']
        path = self.cache.file(identity)
        signature = self.cache.file_signature(identity)
        existing = subtitles.sidecar(path, 'eng')
        existing.write_bytes(b'existing caption')
        staged = self.root/'blend.mp4'
        staged.write_bytes(b'new playable video')
        caption = self.root/'ita.vtt'
        caption.write_bytes(b'verified caption')
        self.assertTrue(self.cache.claim(identity, 'living-room', 'start'))
        self.assertFalse(self.cache.commit_blend(identity, staged, 'ita', caption, 1200,
                                                language=None, signature=signature))
        self.assertEqual(self.cache.file_signature(identity), signature)
        self.assertTrue(self.cache.claim(identity, 'living-room', 'stop'))
        self.assertTrue(self.cache.commit_blend(identity, staged, 'ita', caption, 1200,
                                               language=None, signature=signature))
        self.assertEqual(path.read_bytes(), b'new playable video')
        self.assertEqual(existing.read_bytes(), b'existing caption')
        self.assertEqual(subtitles.sidecar(path, 'ita').read_bytes(), b'verified caption')
        updated_signature = self.cache.file_signature(identity)
        caption.write_bytes(b'caption-only improvement')
        self.assertTrue(self.cache.commit_blend(identity, None, 'ita', caption, 1200,
                                               language=None, signature=updated_signature))
        self.assertEqual(self.cache.file_signature(identity), updated_signature)
        self.assertEqual(subtitles.sidecar(path, 'ita').read_bytes(), b'caption-only improvement')

    @unittest.skipUnless(Path(media.FFMPEG).is_file() and Path(media.FFPROBE).is_file(),
                         'Requires the cache worker media tools')
    def test_blend_matches_a_lower_resolution_offset_donor_and_preserves_video(self):
        base, donor, wrong = (self.root/name for name in ('base.mp4', 'donor.mkv', 'wrong.mkv'))
        frames = random.Random(12).randbytes(24 * 16 * 8 * 48)
        original = self.root/'frames.gray'
        original.write_bytes(frames)
        common = [media.FFMPEG, '-nostdin', '-v', 'error']
        subtitle = self.root/'dialogue.srt'
        subtitle.write_text('1\n00:00:04,000 --> 00:00:06,000\nPrima battuta\n\n'
                            '2\n00:00:39,000 --> 00:00:42,000\nUltima battuta\n')
        subprocess.run([*common, '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '24x16',
                        '-r', '8', '-i', str(original), '-f', 'lavfi', '-i', 'sine=440',
                        '-vf', 'scale=96:64:flags=neighbor', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                        '-c:a', 'aac', '-metadata:s:a:0', 'language=eng', '-t', '48', str(base)],
                       check=True, timeout=30)
        for target, filters in ((donor, 'scale=48:32,tpad=start_duration=0.5'),
                                (wrong, 'scale=48:32,hflip,tpad=start_duration=0.5')):
            subprocess.run([*common, '-i', str(base), '-itsoffset', '0.5', '-i', str(subtitle), '-map', '0:v',
                            '-map', '0:a', '-map', '1:s', '-vf', filters,
                            '-af', 'adelay=500:all=1', '-c:v', 'libx264',
                            '-metadata:s:a:0', 'language=ita', '-metadata:s:s:0', 'language=ita',
                            str(target)], check=True, timeout=30)
        base_probe = media.probe(base)
        donor_probe, wrong_probe = media.probe(donor), media.probe(wrong)
        self.assertIsNone(media.alignment(base, wrong, base_probe[0], wrong_probe[0],
                                          base_probe[3], wrong_probe[3], self.root, lambda: False))
        verify = Mock(return_value=True)
        candidate = ((4,), 'b'*40, 0, 40_000_000)
        staged = self.root/'verified-blend.mp4'
        caption = self.root/'verified-caption.vtt'

        def commit(video, code, vtt, duration):
            self.assertEqual(code, 'ita')
            self.assertAlmostEqual(duration, base_probe[3], delta=.5)
            verify.assert_called_once_with(vtt, 'ita')
            video.replace(staged)
            vtt.replace(caption)
            return True

        with patch.dict(os.environ, {'LETTO_CAPTION_MODEL': 'fixture'}), \
                patch.object(media, 'candidates', return_value=[candidate]), \
                patch.object(media, 'download_source', return_value=donor), \
                patch.object(subtitles, 'sync_verifier', return_value=verify):
            self.assertTrue(media.upgrade(
                CURRENT, 'fixture', self.root, base, ((4,), 'a'*40, 0, 40_000_000),
                commit, lambda: False, lambda _size: True, media.PORT_PAIRS[0], None, None))
        first_cue = subtitles.CUE.search(caption.read_text())
        self.assertAlmostEqual(subtitles.seconds(first_cue[1]), 4, delta=.02)
        self.assertAlmostEqual(subtitles.seconds(first_cue[2]), 6, delta=.02)
        tracks = media.probe(staged)[1]
        self.assertEqual([media.audio_language(track) for track in tracks], ['eng', 'ita'])
        self.assertEqual([track['disposition']['default'] for track in tracks], [1, 0])

        def packet_hash(path):
            return subprocess.check_output([*common, '-i', str(path), '-map', '0:v:0',
                                            '-map', '0:a:0', '-c', 'copy', '-f', 'streamhash', '-'],
                                           timeout=15)
        self.assertEqual(packet_hash(staged), packet_hash(base))

    def test_priority_next_then_up_next_then_movies(self):
        self.sync(hot=[NEXT])
        self.assertEqual(self.cache.task(),NEXT)
        self.complete(NEXT)
        self.assertEqual(self.cache.task(),CURRENT)
        self.complete(CURRENT)
        self.assertEqual(self.cache.task(),FILM_ITEM)

    def test_language_fallback_tries_other_preferred_language_then_original_audio(self):
        tried = []

        def attempt(target, save):
            code = target.get('preferred_language')
            tried.append(code)
            self.assertNotIn('cache_signature', target)
            if code is not None:
                raise media.Unavailable('none')
            self.assertEqual(save.keywords, dict(fallback=True, code=None))
            return 'choice'

        item = dict(NEXT, preferred_language='eng', cache_signature=None)
        result = Service.language_fallback(item, 'eng', attempt, Mock(), lambda: False)
        self.assertEqual(result, ('choice', None))
        self.assertEqual(tried, ['ita', None])
        tried.clear()
        self.assertEqual(Service.language_fallback(dict(item, preferred_language='ita'), 'ita',
                                                   attempt, Mock(), lambda: False), ('choice', None))
        self.assertEqual(tried, ['eng', None])
        with self.assertRaisesRegex(media.Unavailable, 'fallback'):
            Service.language_fallback(item, 'eng', Mock(side_effect=media.Unavailable('x')),
                                      Mock(), lambda: False)

    def test_preferred_replacement_yields_to_uhd_and_publishes_pending_captions(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc = Service(self.root, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        state = svc.state
        state.now = lambda: self.now
        svc.trakt_ok.set()
        state.update([CURRENT], {}, [], [], set())
        state.set_future_language(CURRENT['id'], 'ita')
        key = NEXT['id']
        state.update([NEXT], {'card':key}, [], [], set())
        video = state.file(key)
        video.write_bytes(b'english')
        old = subtitles.sidecar(video, 'eng')
        old.write_text('old cut')
        signature = state.file_signature(key)
        state.record_language(key, signature, 'eng')
        state.record_quality(key, 'quality', signature, dict(height=1080))
        with patch.object(media, 'acquire', side_effect=media.Interrupted):
            svc.download_item(state.take(), media.PORT_PAIRS[0], True)
        self.assertEqual(video.read_bytes(), b'english')
        self.assertTrue(old.exists())
        self.assertIsNone(state.task())
        self.assertFalse(state.has_foreground_queue())
        self.assertEqual(state.db['retry'][key], -(NOW + 1800))
        self.now += 1800

        def acquire(item, addon, work, commit, *args, **kwargs):
            self.assertEqual(item['preferred_language'], 'ita')
            staged = self.root/'verified.mp4'
            staged.write_bytes(b'italian')
            self.assertTrue(commit(staged, {}, 1200))
            return ((), 'b'*40, 2, 1)

        with patch.object(media, 'acquire', side_effect=acquire):
            svc.download_item(state.take(), media.PORT_PAIRS[0], True)
        restarted = policy.State(state.path, state.media, lambda: self.now)
        self.assertEqual(video.read_bytes(), b'italian')
        self.assertFalse(old.exists())
        self.assertEqual(restarted.pending_caption(key), 'ita')
        self.assertTrue(restarted.ready(key))
        self.assertIsNone(restarted.task())

    def test_worker_publishes_fallback_audio_when_preferred_language_has_no_source(self):
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            base = Path(directory)
            (base/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
            svc = Service(base, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
            svc.state.now = lambda: NOW
            svc.state.update([CURRENT], {'card':CURRENT['id']}, [], [], set())
            self.assertTrue(svc.state.set_future_language(CURRENT['id'], 'eng'))
            svc.state.update([NEXT], {'card':NEXT['id']}, [], [], set())
            svc.trakt_ok.set()
            staged = base/'fallback.mp4'
            staged.write_bytes(b'verified japanese copy')
            tried = []

            def acquire(target, _addon, _work, commit, *_args, **_kwargs):
                code = target.get('preferred_language')
                tried.append(code)
                if code is not None:
                    raise media.Unavailable('No eligible matching source')
                svc.stop.set()
                self.assertTrue(commit(staged, {}, 1200))
                return ((), 'b'*40, 2, 1)

            with svc.search_pool, patch.object(media, 'acquire', side_effect=acquire):
                with patch.object(svc.state.wake, 'wait', side_effect=lambda _: svc.stop.set()):
                    svc.download(media.PORT_PAIRS[0])
            self.assertEqual(tried, ['eng', 'ita', None])
            self.assertTrue(svc.state.ready(NEXT['id']))
            self.assertEqual(svc.state.db['retry'][NEXT['id']], -(NOW + 6*3600))
            signature = svc.state.file_signature(NEXT['id'])
            # The preferred language is still wanted, without dropping the fallback copy.
            self.assertTrue(svc.state.replacement(NEXT['id'], signature, 'eng'))

    def test_fallback_commit_never_replaces_an_existing_copy(self):
        self.sync()
        self.complete(CURRENT)
        staged = self.root/'fallback.mp4'
        staged.write_bytes(b'fallback')
        self.assertFalse(self.cache.commit(CURRENT['id'], staged, fallback_for='eng'))
        self.assertTrue(staged.exists())

    def test_future_language_persists_and_only_replaces_idle_upcoming_episodes(self):
        second = dict(policy.episode(SHOW,2,13),aired=True)
        self.sync()
        self.complete(CURRENT)
        self.sync(hot=[NEXT,second])
        self.complete(NEXT)
        identity, session = NEXT['id'], 'letto-play-1'
        old = subtitles.sidecar(self.cache.file(identity),'eng')
        old.write_text('old cut')
        self.assertTrue(self.cache.set_future_language(CURRENT['id'],'ita'))
        self.assertFalse(self.cache.set_future_language(FILM_ITEM['id'],'ita'))
        self.assertFalse(self.cache.set_future_language(CURRENT['id'],'fra'))

        self.cache = policy.State(self.cache.path,self.cache.media,lambda:self.now)
        self.assertEqual(self.cache.public()['futureLanguages'],{'12':'ita'})
        self.assertEqual(self.cache.public()['futureLanguageAfter'],{'12':[2,11]})
        self.assertIsNone(self.cache.future_language(CURRENT['id']))
        self.assertTrue(self.cache.claim(identity,session,'start'))
        self.assertEqual(self.cache.task()['id'],second['id'])
        self.assertEqual(self.cache.task()['preferred_language'],'ita')
        self.assertTrue(self.cache.claim(identity,session,'stop'))

        task = self.cache.take()
        self.assertEqual(task['id'],identity)
        self.assertEqual(task['preferred_language'],'ita')
        self.assertTrue(self.cache.set_future_language(CURRENT['id'],'eng'))
        staged = self.root/'preferred.mp4'
        staged.write_bytes(b'validated preferred file')
        self.assertFalse(self.cache.commit(identity,staged,language='ita',signature=task['cache_signature']))
        self.assertTrue(old.exists())
        self.cache.finish(identity,3600,language='ita')
        task = self.cache.take()
        self.assertEqual(task['preferred_language'],'eng')
        self.assertTrue(self.cache.claim(identity,session,'start'))
        self.assertFalse(self.cache.commit(identity,staged,language='eng',signature=task['cache_signature']))
        self.assertTrue(old.exists())
        self.assertTrue(self.cache.claim(identity,session,'stop'))
        self.assertFalse(self.cache.commit(identity,staged,language='eng',signature=task['cache_signature']))
        self.assertTrue(old.exists())
        caption = self.root/'eng.vtt'
        with self.assertRaises(OSError):
            self.cache.commit(identity,staged,captions={'eng':caption},
                              language='eng',signature=task['cache_signature'])
        self.assertEqual(old.read_text(),'old cut')
        caption.write_text('matching captions')
        self.assertTrue(self.cache.commit(identity,staged,captions={'eng':caption},
                                          language='eng',signature=task['cache_signature']))
        self.assertEqual(old.read_text(),'matching captions')
        self.assertEqual(self.cache.file(identity).read_bytes(),b'validated preferred file')
        self.cache.finish(identity,language='eng')
        self.assertEqual(self.cache.task()['id'],second['id'])

    def test_original_preference_resolves_native_language_and_retains_all_captions(self):
        native = dict(NEXT, original_language='ja')
        self.sync()
        self.complete(CURRENT)
        self.sync(hot=[native])
        self.assertTrue(self.cache.set_future_language(CURRENT['id'], 'original'))
        self.assertEqual(self.cache.target_languages(native['id']), ['jpn'])
        self.assertEqual(self.cache.target_languages(CURRENT['id']), ['ita', 'eng', 'jpn'])
        self.assertNotIn('original_language', CURRENT)
        task = self.cache.task()
        self.assertEqual(task['preferred_language'], 'jpn')
        self.assertTrue(task['original_audio'])
        staged = self.root/'native.mp4'
        staged.write_bytes(b'validated original audio')
        captions = {}
        for code in subtitles.CODES:
            captions[code] = self.root/f'{code}.vtt'
            captions[code].write_text(code)
        self.assertTrue(self.cache.commit(native['id'], staged, captions=captions, language='jpn'))
        self.assertEqual(self.cache.public()['futureLanguages'], {'12': 'original'})
        self.assertEqual(self.cache.public()['items'][native['id']]['subtitles'], list(subtitles.CODES))
        self.assertFalse(self.cache.replacement(native['id'], self.cache.file_signature(native['id']), 'jpn'))
        self.cache.db['items'][native['id']].pop('original_language')
        self.assertIsNone(self.cache.future_language(native['id']))
        self.assertEqual(self.cache.target_languages(native['id']), ['ita', 'eng'])

    def test_track_preferences_merge_fields_and_persist_by_show_or_movie(self):
        self.sync(hot=[NEXT])
        self.assertEqual(self.cache.public()['trackPreferences'], {})
        self.assertFalse(self.cache.set_track_preference(CURRENT['id']))
        self.assertFalse(self.cache.set_track_preference(CURRENT['id'], audio='Japanese'))
        self.assertFalse(self.cache.set_track_preference(CURRENT['id'], subtitles='jpn'))
        self.assertTrue(self.cache.set_track_preference(CURRENT['id'], audio='jpn'))
        self.assertTrue(self.cache.set_track_preference(NEXT['id'], subtitles='off'))
        self.assertTrue(self.cache.set_track_preference(FILM_ITEM['id'], audio='original', subtitles='ita'))
        restored = policy.State(self.cache.path, self.cache.media, lambda: self.now)
        self.assertEqual(restored.public()['trackPreferences'], {
            '12': dict(audio='jpn', subtitles='off', at=NOW),
            FILM_ITEM['id']: dict(audio='original', subtitles='ita', at=NOW),
        })

    def test_audio_repair_commit_keeps_movie_picture_quality_and_language_current(self):
        self.sync()
        identity = FILM_ITEM['id']
        video = self.cache.file(identity)
        video.write_bytes(b'old media')
        original = self.cache.file_signature(identity)
        self.cache.movie_checks[identity] = original, FILM_ITEM['runtime']
        self.cache.db['quality'] = {identity: dict(file=list(original), height=1080)}
        self.cache.db['pictures'] = {identity: dict(base=original)}
        self.cache.record_language(identity, original, 'eng')
        staged = self.root/'staged.mp4'
        staged.write_bytes(b'repaired media')
        caption = subtitles.sidecar(video, 'eng')
        caption.write_text('existing subtitle')

        self.assertTrue(self.cache.claim(identity, 'movie-lease', 'start'))
        self.assertFalse(self.cache.commit_audio_repair(identity, original, staged))
        self.assertTrue(self.cache.claim(identity, 'movie-lease', 'stop'))
        self.assertFalse(self.cache.commit_audio_repair(identity, (0, 0, 0), staged))
        with patch.object(policy, 'SOURCE_LIMIT', 1):
            self.assertFalse(self.cache.commit_audio_repair(identity, original, staged))
        self.assertTrue(self.cache.commit_audio_repair(identity, original, staged))
        updated = self.cache.file_signature(identity)
        self.assertNotEqual(updated, original)
        self.assertTrue(self.cache.ready(identity))
        self.assertEqual(self.cache.quality(identity), {'height': 1080})
        self.assertEqual(self.cache.db['pictures'][identity]['base'], updated)
        self.assertEqual(self.cache.db['language_versions'][identity], [list(updated), 'eng'])
        self.assertEqual(caption.read_text(), 'existing subtitle')
        self.assertEqual(video.stat().st_mode & 0o777, 0o600)
        self.assertFalse(staged.exists())

    def test_worker_detail_reaches_client_api_and_dashboard(self):
        from cache_dashboard import Dashboard
        self.sync()
        identity = CURRENT['id']
        dashboard = Dashboard(self.cache, lambda: True)
        dashboard.finish(identity, 300, language=None, message='No matching source yet')
        self.assertEqual(self.cache.public()['items'][identity]['detail'], 'No matching source yet')
        self.assertEqual(dashboard.snapshot()['items'][0]['detail'], 'No matching source yet')
        self.complete(CURRENT)
        self.cache.caption_stages[identity] = 'Generating subtitles'
        self.assertEqual(self.cache.public()['items'][identity]['detail'], 'Generating subtitles')
        self.assertEqual(dashboard.snapshot()['items'][0]['caption_stage'], 'Generating subtitles')

    def test_existing_off_queue_video_gets_full_grace_and_expires_after_restart(self):
        self.sync()
        self.complete(CURRENT)
        identity=CURRENT['id']
        video=self.cache.file(identity)
        caption=subtitles.sidecar(video,'eng')
        caption.write_text('fixture subtitles')
        os.utime(video,(NOW-2*policy.RETENTION,)*2)
        self.cache.db.pop('off_queue_since')
        self.cache.persist()

        restored=policy.State(self.root/'state.json',self.root/'media',lambda:self.now)
        restored.update([],{},[],[],set())
        self.assertEqual(restored.db['off_queue_since'],{identity:NOW})
        self.now+=policy.RETENTION-1
        restored=policy.State(self.root/'state.json',self.root/'media',lambda:self.now)
        restored.update([],{},[],[],set())
        self.assertTrue(video.is_file())
        self.now+=1
        restored.update([],{},[],[],set())
        self.assertFalse(video.exists())
        self.assertFalse(caption.exists())
        self.assertNotIn(identity,restored.db['items'])

    def test_return_to_queue_pin_and_playback_reset_the_grace_period(self):
        self.sync()
        self.complete(CURRENT)
        identity=CURRENT['id']
        self.cache.update([],{},[],[],set())
        self.now+=policy.RETENTION
        self.cache.update([],{},[],[CURRENT],set())
        self.assertTrue(self.cache.ready(identity))
        self.assertEqual(self.cache.db['off_queue_since'],{})
        self.cache.update([],{},[],[],set(),watchlist_shows=[CURRENT])
        self.now+=policy.RETENTION
        self.cache.update([],{},[],[],set(),watchlist_shows=[CURRENT])
        self.assertTrue(self.cache.ready(identity))
        self.cache.update([],{},[],[],set())
        self.now+=policy.RETENTION
        self.assertTrue(self.cache.claim(identity,'fixture','pin'))
        self.cache.update([],{},[],[],set())
        self.assertTrue(self.cache.ready(identity))
        self.assertTrue(self.cache.claim(identity,'fixture','pin'))
        self.cache.update([],{},[],[],set())
        self.now+=policy.RETENTION
        self.assertTrue(self.cache.claim(identity,'fixture','start'))
        self.cache.update([],{},[],[],set())
        self.assertTrue(self.cache.ready(identity))
        self.assertTrue(self.cache.claim(identity,'fixture','stop'))
        self.cache.update([],{},[],[],set())
        self.assertEqual(self.cache.db['off_queue_since'],{identity:self.now})

    def test_missing_up_next_snapshot_does_not_expire_off_queue_video(self):
        self.sync()
        self.complete(CURRENT)
        identity=CURRENT['id']
        self.cache.update([],{},[],[],set())
        self.now+=policy.RETENTION
        self.cache.update([],{},[],[],set(),complete_feed=False)
        self.assertTrue(self.cache.ready(identity))
        self.cache.update([],{},[],[],set())
        self.assertEqual(self.cache.db['off_queue_since'],{identity:self.now})

    def test_quarantine_expiry_removes_only_managed_old_bundles(self):
        self.sync()
        identity=FILM_ITEM['id']
        video=self.cache.file(identity)
        video.write_bytes(b'old rejected movie')
        subtitles.sidecar(video,'eng').write_text('fixture subtitles')
        self.cache.quarantine_movie(identity,3)
        directory=self.root/'rejected'
        old=next(directory.iterdir())
        video.write_bytes(b'recent rejected movie')
        self.cache.quarantine_movie(identity,3)
        recent=next(folder for folder in directory.iterdir() if folder!=old)
        os.utime(old,(NOW-policy.RETENTION,)*2)
        os.utime(recent,(NOW,)*2)
        unexpected=directory/'m-31-unknown1'
        unexpected.mkdir()
        kept=unexpected/'notes.txt'
        kept.write_text('leave unknown content alone')
        os.utime(unexpected,(NOW-policy.RETENTION,)*2)
        link=directory/'m-31-symlink1'
        link.symlink_to(unexpected,target_is_directory=True)

        self.sync()
        self.assertFalse(old.exists())
        self.assertTrue((recent/video.name).is_file())
        self.assertTrue(kept.is_file())
        self.assertTrue(link.is_symlink())

    def test_completion_receipt_requires_started_episode_and_survives_reopen(self):
        self.sync()
        current=CURRENT['id']
        self.complete(CURRENT)
        self.assertFalse(self.cache.claim(current,'unknown','complete'))
        self.assertTrue(self.cache.claim(current,'playing','start'))
        self.assertFalse(self.cache.claim(FILM_ITEM['id'],'playing','complete'))
        self.assertTrue(self.cache.claim(current,'playing','stop'))
        self.now+=180
        self.assertTrue(self.cache.claim(current,'playing','complete'))
        self.assertTrue(self.cache.claim(current,'playing','complete'))
        restored=policy.State(self.root/'state.json',self.root/'media',lambda:self.now)
        self.assertEqual(restored.pending_completions(),[('playing',dict(id=current,at=int(self.now)))])
        restored.confirm_completion('playing')
        self.assertFalse(restored.pending_completions())
        self.assertTrue(restored.claim(current,'playing','complete'))
        self.assertTrue(restored.db['refresh_needed'])

    def test_exact_successor_moves_from_queued_to_ready(self):
        identity=CURRENT['id']; target=NEXT['id']
        successors={identity:{k:NEXT[k] for k in ('id','name','season','episode')}}
        self.cache.update([CURRENT],{},[],[NEXT],set(),successors=successors)
        self.assertEqual(self.cache.public()['next'][identity]['status'],'Queued')
        self.complete(NEXT)
        self.assertEqual(self.cache.public()['next'][identity]['id'],target)
        self.assertEqual(self.cache.public()['next'][identity]['status'],'Ready')

    def test_four_episode_prefetch_during_playback_stalls_and_recovery(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        svc.state=self.cache
        self.sync()
        self.complete(CURRENT)
        self.assertTrue(self.cache.claim(CURRENT['id'],'tv','start'))
        other=dict(title='Other',ids=dict(trakt=13,imdb='tt7654321',slug='other'))
        def ep(season,number):
            return dict(season=season,number=number,first_aired='2026-12-01')
        # A local session and its Trakt pause describe the same episode.
        playback=[dict(show=show,episode=ep(2,11),progress=20,paused_at='2026-12-14T11:50:00Z')
                  for show in (SHOW,other)]
        seasons=[dict(number=3,episodes=[ep(3,n) for n in range(1,7)]),
                 dict(number=2,episodes=[dict(ep(2,12),title=' Episode Title ')])]
        def get(path):
            route=path.split('?')[0]
            if route=='/sync/playback/episodes':return playback
            if route.endswith('/seasons'):return seasons
            if route.endswith('/progress/watched'):return {}
            if route.startswith(('/users/hidden/','/sync/watchlist/','/sync/watched/')):return []
            self.fail(path)

        with patch.object(svc,'reader',return_value=get), patch('cache_server.time.time',return_value=NOW):
            svc.sync()
            self.assertTrue(svc.trakt_ok.is_set())
            immediate=[NEXT['id'],'e-13-2-12']
            additional=[f'e-12-3-{n}' for n in range(1, 6)]
            expected=[f'e-{show}-3-{n}' for n in range(1, 5) for show in (12, 13)]
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],expected)
            self.assertEqual(self.cache.take(),dict(NEXT,episodeTitle='Episode Title'))
            self.now += policy.SLOW_EPISODE_SECONDS - 1
            svc.sync()
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],expected)
            self.now += 1
            svc.sync()
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],expected)
            self.cache.finish(NEXT['id'],retry=3600)
            # Do not jump over an unaired episode even when the head has stalled.
            seasons[0]['episodes'][0]['first_aired']='2027-01-01'
            svc.sync()
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],[])
            seasons[0]['episodes'][0]['first_aired']='2026-12-01'
            svc.sync()
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],expected)
            self.assertEqual(self.cache.take()['id'],immediate[1])
            self.assertEqual(self.cache.take()['id'],additional[0])
            self.assertEqual(self.cache.public()['next'][CURRENT['id']]['id'],NEXT['id'])
            self.assertEqual(self.cache.public()['next'][CURRENT['id']]['episodeTitle'],'Episode Title')
            self.cache.finish(immediate[1])
            self.now += 3600
            self.assertEqual(self.cache.take(),dict(NEXT,episodeTitle='Episode Title'))
            self.complete(NEXT)
            self.cache.finish(NEXT['id'])
            self.assertEqual(self.cache.public()['next'][CURRENT['id']]['status'],'Ready')
            svc.sync()
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],expected)
            # Speculative prefetch yields while an active hot episode is still waiting.
            self.assertTrue(self.cache.should_stop(additional[0]))
            self.cache.file(immediate[1]).write_bytes(b'ready')
            self.assertFalse(self.cache.should_stop(additional[0]))
            self.cache.finish(additional[0])
            svc.sync()
            self.assertEqual(self.cache.db['hot'],immediate)
            self.assertEqual(self.cache.db['prefetch'],expected)
            # Move forward one episode, with only the local session remaining.
            playback.clear()
            self.assertTrue(self.cache.claim(CURRENT['id'],'tv','start'))
            self.assertTrue(self.cache.claim(CURRENT['id'],'tv','stop'))
            self.assertTrue(self.cache.claim(NEXT['id'],'tv','start'))
            svc.sync()
            self.assertEqual(self.cache.db['hot'],additional[:1])
            self.assertEqual(self.cache.db['prefetch'], additional[1:])
            self.assertEqual(self.cache.public()['next'][NEXT['id']]['id'],'e-12-3-1')

    def test_up_next_prefetch_expands_after_source_failure_without_playback(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        svc.state=self.cache
        first=dict(season=2,number=12,first_aired='2026-12-01')
        second=dict(season=3,number=1,first_aired='2026-12-01')
        following = [second]
        policy.save(self.root/'daily.json',{'up':[dict(name=SHOW['title'],slug='example',
                                                     season=2,episode=12)]})

        def get(path):
            route=path.split('?')[0]
            if route=='/shows/example':return SHOW
            if route=='/shows/12/seasons/2/episodes/12':return first
            if route=='/shows/12/seasons':
                return [dict(number=2,episodes=[first]),dict(number=3,episodes=following)]
            if route=='/shows/12/progress/watched':return {}
            if route.startswith(('/users/hidden/','/sync/')):return []
            self.fail(path)

        with patch.object(svc,'reader',return_value=get), patch('cache_server.time.time',return_value=NOW):
            svc.sync()
            self.assertEqual(self.cache.db['up'],[NEXT['id']])
            self.assertEqual(self.cache.db['hot'],[])
            self.assertEqual(self.cache.take(),NEXT)
            self.cache.finish(NEXT['id'],retry=-60)
            svc.sync()
            self.assertEqual(self.cache.db['hot'],[])
            self.now += 60
            self.assertEqual(self.cache.take(),NEXT)
            self.cache.finish(NEXT['id'],retry=3600)
            svc.sync()
            self.assertEqual(self.cache.db['up'],[NEXT['id']])
            self.assertEqual(self.cache.db['hot'],[])
            self.assertEqual(self.cache.db['prefetch'],['e-12-3-1'])
            self.assertEqual(self.cache.take()['id'],'e-12-3-1')
            # A ready Up Next and its in-flight successor keep the four subsequent episodes.
            self.complete(NEXT)
            following.extend(dict(second, number=n) for n in range(2, 7))
            expected = [f'e-12-3-{n}' for n in range(1, 6)]
            svc.sync()
            self.assertEqual(self.cache.db['prefetch'], expected)
            self.cache.finish('e-12-3-1')
            svc.sync()
            self.assertEqual(self.cache.db['prefetch'], expected)

    def test_up_next_refills_prefetch_after_playback_stops_with_ready_successor(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc = Service(self.root, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        svc.state = self.cache
        items = {n: dict(policy.episode(SHOW, 1, n), aired=True) for n in range(2, 9)}
        episodes = {n: dict(season=1, number=n, first_aired='2026-12-01') for n in items}
        head = items[2]['id']
        successor = items[3]['id']
        policy.save(self.root/'daily.json', {'up': [dict(name=SHOW['title'], slug='example',
                                                        season=1, episode=2)]})

        def get(path):
            route = path.split('?')[0]
            if route == '/shows/example':
                return SHOW
            if route == '/shows/12/seasons/1/episodes/2':
                return episodes[2]
            if route == '/shows/12/seasons':
                return [dict(number=1, episodes=list(episodes.values()))]
            if route == '/shows/12/progress/watched':
                return {}
            if route.startswith(('/users/hidden/', '/sync/')):
                return []
            self.fail(path)

        self.cache.update([items[2]], {}, [], [], set(), prefetch=[items[3]])
        self.complete(items[2])
        self.complete(items[3])
        self.cache.update([items[2]], {}, [], [], set())
        expected = [items[n]['id'] for n in range(4, 8)]
        with patch.object(svc, 'reader', return_value=get), patch('cache_server.time.time', return_value=NOW):
            svc.sync()
            self.assertEqual(self.cache.db['up'], [head])
            self.assertEqual(self.cache.db['prefetch'], [])

            self.assertTrue(self.cache.claim(head, 'tv', 'start'))
            self.assertTrue(self.cache.claim(head, 'tv', 'stop'))
            self.assertFalse(self.cache.playing())
            for stale_queue in ([items[4]], []):
                with self.subTest(stale_queue=[item['id'] for item in stale_queue]):
                    self.cache.update([items[2]], {}, [], [], set(), prefetch=stale_queue)
                    self.assertTrue(self.cache.ready(head))
                    self.assertTrue(self.cache.ready(successor))
                    for _ in range(2):
                        svc.sync()
                        self.assertEqual(self.cache.db['up'], [head])
                        self.assertEqual(self.cache.db['hot'], [])
                        self.assertEqual(self.cache.db['prefetch'], [successor, *expected])
                        pending = [i for i in self.cache.ordered() if not self.cache.ready(i)]
                        self.assertEqual(pending, expected)

    def test_watchlisted_premiere_moves_to_trakt_up_next_only_after_completion(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        premiere=policy.episode(SHOW,1,1)['id']
        successor=policy.episode(SHOW,1,2)['id']
        date='2026-12-14T10:00:00Z'
        first=dict(season=1,number=1,first_aired=date)
        second=dict(season=1,number=2,first_aired=date)
        progress=dict(next_episode=first,seasons=[dict(number=1,episodes=[first.copy(),second.copy()])])
        future=dict(title='Future',ids=dict(trakt=13,slug='future'),first_aired='2027-01-01T10:00:00Z')
        show_art='media.trakt.tv/shows/12/medium/fanart.webp'
        movie_art='media.trakt.tv/movies/900/medium/poster.webp'
        saved=[dict(show=dict(SHOW,images={'fanart':[show_art]})),dict(show=future)]
        history=[]
        playback=[dict(show=SHOW,episode=first,progress=20,paused_at='2026-12-14T11:50:00Z')]
        feed=self.root/'daily.json'

        def get(path):
            route=path.split('?')[0]
            if route=='/sync/watchlist/shows':return saved
            if route=='/sync/watchlist/movies':
                return [dict(movie=dict(FILM,released=date,ids=dict(FILM['ids'],tmdb=900),
                                        images={'poster':[movie_art]}))]
            if route=='/sync/watched/movies':return []
            if route=='/sync/watched/shows':return []
            if route=='/users/me/history':return history
            if route in ('/sync/playback','/sync/playback/episodes'):return playback
            if route.startswith('/users/hidden/'):return []
            if route in ('/shows/example','/shows/12'):return SHOW
            if route=='/shows/12/progress/watched':return progress
            if route=='/shows/12/seasons':return [dict(number=1,episodes=[first,second])]
            if route=='/shows/12/seasons/1/episodes/1':return first
            if route=='/shows/12/seasons/1/episodes/2':return second
            self.fail(f'unexpected Trakt fixture route {route}')

        policy.save(feed,{'up':[dict(name=SHOW['title'],slug='example',season=1,episode=1)]})
        with patch.object(svc,'reader',return_value=get), patch('cache_server.time.time',return_value=NOW), \
                patch('cache_server.discover.lookup',return_value=['netflix:12345678']):
            svc.sync()
            self.assertTrue(svc.trakt_ok.is_set())
            public=svc.state.public()
            self.assertEqual([row['id'] for row in public['watchlistShows']],[premiere])
            self.assertEqual([row['id'] for row in public['films']],[FILM_ITEM['id']])
            self.assertEqual(public['watchlistShows'][0]['art'],'https://'+show_art)
            self.assertEqual(public['films'][0]['art'],'https://'+movie_art)
            self.assertEqual(svc.state.db['up'],[])
            self.assertIn(premiere,svc.state.ordered())
            self.assertEqual(public['next'][premiere]['id'],successor)
            self.assertIn(successor,svc.state.db['hot'])

            svc.state.file(premiere).write_bytes(b'cached premiere')
            self.assertEqual(svc.state.public()['items'][premiere]['status'],'Ready')
            progress['seasons'][0]['episodes'][0]['completed']=True
            progress['next_episode']=second
            history.append(dict(show=SHOW,episode=first,watched_at='2026-12-14T11:55:00Z'))
            queue,_=trakt_api.collect(get,NOW)
            self.assertEqual([(row['season'],row['episode']) for row in queue],[(1,2)])
            policy.save(feed,{'up':queue})
            svc.sync()
            self.assertTrue(svc.trakt_ok.is_set())
            self.assertEqual(svc.state.public()['watchlistShows'],[])
            self.assertEqual(svc.state.db['up'],[successor])
            self.assertFalse(svc.state.file(premiere).exists())
            saved.pop(0)
            svc.sync()
            self.assertEqual(svc.state.public()['watchlistShows'],[])
            self.assertEqual(svc.state.db['up'],[successor])

    def test_completion_event_drains_history_before_refresh(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        episode=CURRENT['id']
        svc.state.update([CURRENT],{},[],[],set())
        svc.state.file(episode).write_bytes(b'silent fixture')
        playback=dict(id=episode,session='fixture-session')
        self.assertTrue(svc.event(dict(playback,action='start')))
        self.assertTrue(svc.event(dict(playback,action='complete')))
        finished=threading.Event()
        def refresh(force):
            self.assertTrue(force)
            self.assertFalse(svc.state.pending_completions())
            finished.set()
        with patch.object(svc.activity,'verified_reader',return_value='fixture reader'),patch('trakt_api.record_episode') as record,patch('refresh.event_refresh',side_effect=refresh):
            thread=threading.Thread(target=svc.account,daemon=True)
            thread.start()
            try:self.assertTrue(finished.wait(3))
            finally:
                svc.stop.set()
                svc.account_wake.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            record.assert_called_once()
            self.assertEqual(record.call_args.args[:4],('fixture reader',12,2,11))

    def test_two_slots_reserve_different_titles_and_keep_next_episode_priority(self):
        self.sync()
        self.assertEqual(self.cache.take(),CURRENT)
        self.assertEqual(self.cache.take(prefer_movies=True),FILM_ITEM)
        self.assertIsNone(self.cache.take())
        self.sync(hot=[NEXT])
        self.assertTrue(self.cache.should_stop(CURRENT['id']))
        # Background films always yield to urgent, hot, or Up Next episodes.
        self.assertTrue(self.cache.should_stop(FILM_ITEM['id'],prioritize_next=False))
        self.cache.finish(CURRENT['id'])
        self.assertEqual(self.cache.take(),NEXT)
        self.assertFalse(self.cache.should_stop(NEXT['id']))

    def test_up_next_outranks_speculative_prefetch_and_movies(self):
        prefetch_ep = dict(policy.episode(SHOW, 2, 13), aired=True)
        self.cache.update([CURRENT], {'card': CURRENT['id']}, [FILM_ITEM], [], set(), prefetch=[prefetch_ep])
        self.assertEqual(self.cache.take(prefer_movies=True), CURRENT)
        # Once Up Next is claimed, prefer_movies picks the movie ahead of prefetch.
        self.assertEqual(self.cache.take(prefer_movies=True), FILM_ITEM)
        self.assertEqual(self.cache.take(prefer_movies=False), prefetch_ep)
        self.cache.finish(CURRENT['id'])
        self.cache.finish(FILM_ITEM['id'])
        self.cache.finish(prefetch_ep['id'])
        self.assertTrue(self.cache.should_stop(prefetch_ep['id'], prioritize_next=False))
        self.assertTrue(self.cache.should_stop(FILM_ITEM['id'], prioritize_next=False))

    def test_prioritize_preempts_background_and_clears_backoff_and_cooldowns(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc = Service(self.root, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        svc.state = self.cache
        other = dict(policy.episode(SHOW, 2, 13), aired=True)
        svc.state.update([CURRENT, other], {}, [FILM_ITEM], [], set())
        svc.state.finish(other['id'], retry=3600)
        choice = ((1, 1080, 3, True, True, 1000, 10), 'a'*40, 0, 1000)
        svc.failed_sources.defer(other['id'], choice, 1800)
        self.assertFalse(svc.failed_sources.eligible(other['id'], [choice], 'primary:'))
        self.assertTrue(svc.event({'id': other['id'], 'action': 'prioritize'}))
        self.assertEqual(svc.state.db['urgent'], [other['id']])
        self.assertNotIn(other['id'], svc.state.db['retry'])
        self.assertEqual(svc.failed_sources.eligible(other['id'], [choice], 'primary:'), [choice])
        self.assertEqual(svc.state.task(), other)
        self.assertTrue(svc.state.should_stop(CURRENT['id'], prioritize_next=True))
        self.assertFalse(svc.state.should_stop(other['id'], prioritize_next=True))
        self.assertTrue(svc.event({'id': other['id'], 'action': 'prioritize'}))
        self.complete(other)
        self.assertFalse(svc.event({'id': other['id'], 'action': 'prioritize'}))
        self.assertNotIn(other['id'], svc.state.db['urgent'])

    def test_audio_hints_ignores_subtitle_flag_dumps_and_prefers_dual_ita_eng(self):
        mem = dict(
            name='Torrentio\n1080p',
            title='Only.Murders.S06E05.ITA.ENG.1080p.DSNP.WEB-DL.DDP5.1.H.264-MeM.GP.mkv\n👤 328 💾 1.42 GB ⚙️ 1337x\n🇬🇧 / 🇮🇹',
            infoHash='1'*40, fileIdx=0,
            behaviorHints=dict(filename='Only.Murders.S06E05.ITA.ENG.1080p.DSNP.WEB-DL.DDP5.1.H.264-MeM.GP.mkv'),
        )
        flux = dict(
            name='Torrentio\n1080p',
            title='Only Murders S06E05 1080p DSNP WEB-DL DDP5 1 H 264-FLUX\n👤 230 💾 1.35 GB ⚙️ EXT\n🇬🇧 / 🇯🇵 / 🇮🇹 / 🇵🇹 / 🇪🇸 / 🇰🇷 / 🇨🇳 / 🇫🇷 / 🇩🇪',
            infoHash='2'*40, fileIdx=0,
            behaviorHints=dict(filename='Only Murders S06E05 1080p DSNP WEB-DL DDP5 1 H 264-FLUX.mkv'),
        )
        poolted = dict(
            name='Torrentio\n1080p',
            title='Only Murders S06E05 1080P DSNP WEBRip DD+5.1 X265-POOLTED\n👤 47 💾 704.57 MB ⚙️ EXT\n🇬🇧 / 🇯🇵 / 🇮🇹 / 🇵🇹 / 🇪🇸 / 🇰🇷',
            infoHash='3'*40, fileIdx=0,
            behaviorHints=dict(filename='Only Murders S06E05 1080P DSNP WEBRip DD+5.1 X265-POOLTED.mkv'),
        )
        hevc_dual = dict(
            name='Torrentio\n1080p',
            title='Only.Murders.S06E05.ITA.ENG.1080p.WEB-DL.x265.mkv\n👤 400 💾 1.42 GB ⚙️ EXT\n🇬🇧 / 🇮🇹',
            infoHash='4'*40, fileIdx=0,
            behaviorHints=dict(filename='Only.Murders.S06E05.ITA.ENG.1080p.WEB-DL.x265.mkv'),
        )
        ep = dict(policy.episode(dict(title='Only Murders', ids=dict(trakt=99, imdb='tt12851524', slug='only-murders')), 6, 5), aired=True)
        ranked = media.select(ep, [flux, poolted, hevc_dual, mem])
        self.assertEqual([c[1] for c in ranked], ['1'*40, '4'*40, '2'*40, '3'*40])
        self.assertEqual(media.audio_hints(flux['name'] + ' ' + flux['title'], flux['behaviorHints']['filename']), set())

    def test_audio_plan_keeps_ita_eng_and_native_language(self):
        jpn = dict(index=0, codec_name='aac', tags={'language': 'ja'}, disposition={'default': 1})
        eng = dict(index=1, codec_name='aac', tags={'language': 'eng'})
        ita = dict(index=2, codec_name='aac', tags={'language': 'ita'})
        fra = dict(index=3, codec_name='aac', tags={'language': 'fra'})
        plan = media.audio_plan([jpn, eng, ita, fra], native_language='jpn')
        self.assertEqual([lang for _, lang in plan], ['jpn', 'eng', 'ita'])
        show = dict(title='Tokyo Show', language='ja', ids=dict(trakt=55, imdb='tt1111111', slug='tokyo-show'))
        ep1 = dict(policy.episode(show, 1, 1), aired=True)
        ep2 = dict(policy.episode(show, 1, 2), aired=True)
        ep3 = dict(policy.episode(show, 1, 3), aired=True)
        self.cache.update([ep1, ep2, ep3], {}, [], [], set())
        self.assertEqual(self.cache.target_languages(ep2['id']), ['ita', 'eng', 'jpn'])
        self.assertTrue(self.cache.set_future_language(ep1['id'], 'eng'))
        self.assertEqual(self.cache.target_languages(ep3['id']), ['eng'])

    def test_pending_blends_persist_across_reload(self):
        self.sync()
        self.complete(CURRENT)
        sig = self.cache.file_signature(CURRENT['id'])
        self.cache.enqueue_blend(CURRENT['id'], ((), 'a'*40, 0, 100), sig)
        self.cache.pending_blends['legacy-sentinel'] = object()
        self.cache.persist()
        self.assertIn('legacy-sentinel', self.cache.pending_blends)
        reloaded = policy.State(self.cache.path, self.cache.media, lambda: self.now)
        self.assertIn(CURRENT['id'], reloaded.pending_blends)
        self.assertNotIn('legacy-sentinel', reloaded.pending_blends)
        self.assertEqual(reloaded.pending_blends[CURRENT['id']]['signature'], list(sig))
        self.assertEqual(reloaded.pending_blends[CURRENT['id']]['primary'], ['a'*40, 0])

    def test_commit_blend_supports_audio_only_without_caption(self):
        self.sync()
        self.complete(CURRENT)
        identity = CURRENT['id']
        video = self.cache.file(identity)
        existing_sub = subtitles.sidecar(video, 'eng')
        existing_sub.write_text('WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\n')
        sig = self.cache.file_signature(identity)
        staged = self.root/'audio_only.mp4'
        staged.write_bytes(b'new-multitrack-mp4')
        self.assertFalse(self.cache.commit_blend(identity, None, 'jpn', None, 1200,
                                                 language=None, signature=sig))
        self.assertTrue(self.cache.commit_blend(identity, staged, 'jpn', None, 1200,
                                                language=None, signature=sig))
        self.assertEqual(video.read_bytes(), b'new-multitrack-mp4')
        self.assertIn('Hello', existing_sub.read_text())

    def test_blend_tracks_returns_audio_only_for_native_language_or_missing_subs(self):
        base_video = {'codec_name': 'h264', 'width': 1920, 'height': 1080, 'pix_fmt': 'yuv420p',
                      'avg_frame_rate': '24/1', 'bit_rate': '2000000'}
        base_audio = [{'index': 1, 'codec_name': 'aac', 'tags': {'language': 'eng'}}]
        base = self.root/'base_native.mp4'
        raw = self.root/'donor_native.mkv'
        base.write_bytes(b'base')
        raw.write_bytes(b'raw')
        trial = self.root/'trial_native'
        trial.mkdir()
        for missing_lang in ('jpn', 'ita'):
            donor_audio = [{'index': 1, 'codec_name': 'aac', 'tags': {'language': missing_lang},
                            'bit_rate': '192000'}]
            def fake_run(cmd, *_args, **_kwargs):
                Path(cmd[-1]).write_bytes(b'x' * 1024)
                return True
            with patch.object(media, 'probe', side_effect=[
                    (base_video, donor_audio, [], 1200.0),
                    (base_video, base_audio + donor_audio, [], 1200.0),
                ]), \
                    patch.object(media, 'alignment', return_value=(1.0, 0.0)), \
                    patch.object(media, 'run', side_effect=fake_run), \
                    patch.object(media, 'copied_video', return_value=True), \
                    patch.object(media, 'decode_sample', return_value=True), \
                    patch.object(media, '_track_has_audio', return_value=True), \
                    patch.object(subtitles, 'sync_verifier', return_value=Mock(return_value=True)) as sv, \
                    patch.object(subtitles, 'extract', return_value={}) as ext, \
                    patch.object(subtitles, 'find_missing', return_value={}) as fm:
                result = media.blend_tracks(base, raw, trial, dict(CURRENT, original_language='jpn'),
                                            missing_lang, lambda: False,
                                            (base_video, base_audio, [], 1200.0))
                self.assertIsNotNone(result)
                self.assertEqual(result[0], trial/'blend.mp4')
                self.assertIsNone(result[1])
                self.assertEqual(result[2], 1200.0)
                if missing_lang == 'jpn':
                    sv.assert_not_called()
                    ext.assert_not_called()
                    fm.assert_not_called()
                else:
                    sv.assert_called_once()
                    ext.assert_called_once()
                    fm.assert_called_once()

    @unittest.skipUnless(Path(media.FFMPEG).is_file() and Path(media.FFPROBE).is_file(),
                         'Requires the cache worker media tools')
    def test_audio_alignment_handles_5s_offset(self):
        base, donor = self.root/'base_align.mp4', self.root/'donor_align.mkv'
        common = [media.FFMPEG, '-nostdin', '-v', 'error']
        expr = "sin(2*PI*(240+160*sin(0.17*t))*t)*max(0,sin(2*PI*0.37*t)*sin(2*PI*0.61*t)+0.6*sin(2*PI*1.13*t+0.4)*cos(2*PI*0.23*t))"
        subprocess.run([*common, '-f', 'lavfi', '-i', 'color=c=black:s=64x48:r=8',
                        '-f', 'lavfi', '-i', f"aevalsrc='{expr}':s=48000",
                        '-t', '120', '-c:v', 'libx264', '-c:a', 'aac',
                        '-metadata:s:a:0', 'language=eng', str(base)], check=True, timeout=40)
        # Re-encode after seeking so the cut lands at 5.01s instead of the GOP keyframe at 0s.
        subprocess.run([*common, '-ss', '5.01', '-i', str(base),
                        '-c:v', 'libx264', '-c:a', 'aac',
                        '-metadata:s:a:0', 'language=eng', str(donor)],
                       check=True, timeout=40)
        bp = media.probe(base)
        dp = media.probe(donor)
        found = media.audio_alignment(base, donor, bp[1], dp[1], bp[3], dp[3], lambda: False)
        self.assertIsNotNone(found)
        self.assertEqual(found[0], 1.0)
        self.assertAlmostEqual(found[1], -5.01, delta=0.15)

    def test_unexpected_media_wipe_sets_rebuilding_health_and_clears_after_up_ready(self):
        eps = [dict(policy.episode(SHOW, 2, n), aired=True) for n in (11, 12, 13)]
        self.cache.update(eps, {}, [], [], set())
        for ep in eps:
            self.complete(ep)
        self.cache.update(eps, {}, [], [], set())
        self.assertEqual(self.cache.db['last_ready_count'], 3)
        self.assertIsNone(self.cache.db.get('rebuilding'))
        for ep in eps:
            self.cache.file(ep['id']).unlink()
        self.cache.update(eps, {}, [], [], set())
        self.assertIsNotNone(self.cache.db.get('rebuilding'))
        with patch.object(policy.shutil, 'disk_usage', return_value=type('D', (), {'free': policy.FREE + 20_000_000_000})()):
            health = self.cache.health(self.root, trakt_ok=True)
            self.assertEqual((health['status'], health['code']), ('degraded', 'rebuilding'))
        for ep in eps:
            self.complete(ep)
        self.cache.update(eps, {}, [], [], set())
        self.assertIsNone(self.cache.db.get('rebuilding'))
        with patch.object(policy.shutil, 'disk_usage', return_value=type('D', (), {'free': policy.FREE + 20_000_000_000})()):
            self.assertEqual(self.cache.health(self.root, trakt_ok=True)['status'], 'ok')

    def test_foreground_download_prevents_idle_blend_and_quality_repair_spin(self):
        self.sync()
        self.complete(CURRENT)
        self.sync(hot=[NEXT])
        sig = self.cache.file_signature(CURRENT['id'])
        self.cache.enqueue_blend(CURRENT['id'], ((), 'a'*40, 0, 100), sig)
        self.cache.db.setdefault('quality', {})[CURRENT['id']] = dict(file=list(sig), height=576, hdr=False)
        self.cache.downloads[NEXT['id']] = 0
        svc = Service.__new__(Service)
        svc.state = self.cache
        with patch.object(self.cache, 'persist') as persist:
            self.assertIsNone(svc.take_blend())
            self.assertIsNone(self.cache.take_quality_repair())
            persist.assert_not_called()
        self.assertIn(CURRENT['id'], self.cache.pending_blends)

    def test_cap_bound_space_wait_does_not_hot_loop_while_low_disk_recovers(self):
        self.cache.update([CURRENT], {}, [], [], set())
        plenty = type('D', (), {'free': policy.FREE + 10_000_000_000})()
        low = type('D', (), {'free': policy.FREE + 500_000_000})()
        with patch.object(policy.shutil, 'disk_usage', return_value=plenty):
            waiting = self.cache.note_space_wait(CURRENT['id'], self.root)
            self.assertFalse(waiting)
            self.cache.finish(CURRENT['id'], -900, waiting_for_space=waiting)
            self.assertFalse(self.cache.check_disk_recovery(self.root))
            self.assertLess(self.cache.db['retry'][CURRENT['id']], 0)
            self.assertIsNone(self.cache.task())
        with patch.object(policy.shutil, 'disk_usage', return_value=low):
            self.assertTrue(self.cache.note_space_wait(CURRENT['id'], self.root))
            self.cache.finish(CURRENT['id'], -900, waiting_for_space=True)
            self.assertTrue(self.cache.db.get('disk_low'))
            self.assertFalse(self.cache.check_disk_recovery(self.root))
        with patch.object(policy.shutil, 'disk_usage', return_value=plenty):
            self.assertTrue(self.cache.check_disk_recovery(self.root))
            self.assertIsNone(self.cache.db.get('disk_low'))
            self.assertEqual(self.cache.db['space_waiters'], [])
            self.assertEqual(self.cache.task(), CURRENT)

    def test_blend_checked_cooldown_prevents_immediate_backfill_requeue(self):
        self.sync()
        self.complete(CURRENT)
        sig = self.cache.file_signature(CURRENT['id'])
        self.cache.mark_blend_checked(CURRENT['id'], sig, retry_after=policy.BLEND_RETRY)
        self.cache.backfill_pending_blends()
        self.assertNotIn(CURRENT['id'], self.cache.pending_blends)
        self.now += policy.BLEND_RETRY + 1
        self.cache.backfill_pending_blends()
        self.assertIn(CURRENT['id'], self.cache.pending_blends)

    def test_health_emits_sync_paused_code_when_trakt_offline(self):
        with patch.object(policy.shutil, 'disk_usage', return_value=type('D', (), {'free': policy.FREE + 20_000_000_000})()):
            health = self.cache.health(self.root, trakt_ok=False)
        self.assertEqual((health['status'], health['code']), ('degraded', 'sync_paused'))

    def test_language_aliases_shared_between_policy_and_media(self):
        self.assertIs(policy.ISO639_2_ALIASES, media.ISO639_2_ALIASES)
        self.assertEqual(policy.normalize_language('fas'), 'per')
        self.assertEqual(media.audio_language({'tags': {'language': 'fas'}}), 'per')

    def test_prioritize_caps_urgent_list(self):
        eps = [dict(policy.episode(SHOW, 2, n), aired=True) for n in range(11, 18)]
        self.cache.update(eps, {}, [], [], set())
        for ep in eps:
            self.assertTrue(self.cache.prioritize(ep['id']))
        self.assertEqual(len(self.cache.db['urgent']), policy.MAX_URGENT)
        self.assertEqual(self.cache.db['urgent'][0], eps[-1]['id'])

    def test_slots_share_disk_reservations_and_release_them_on_finish(self):
        self.sync()
        episode = self.cache.take()['id']
        film = self.cache.take(prefer_movies=True)['id']
        disk = type('Disk',(),{'free':policy.FREE+100})()
        with patch.object(policy.shutil,'disk_usage',return_value=disk):
            self.assertTrue(self.cache.download_budget(episode,60,self.root))
            self.assertFalse(self.cache.download_budget(film,60,self.root))
            self.assertTrue(self.cache.download_budget(film,40,self.root))
            self.cache.finish(episode,-900)
            self.assertTrue(self.cache.download_budget(film,60,self.root))

    def test_video_budget_counts_finished_media_once_and_caps_reserved_outputs(self):
        self.sync()
        episode=self.cache.take()['id']
        film=self.cache.take(prefer_movies=True)['id']
        disk=type('Disk',(),{'free':policy.FREE+100})()
        with patch.object(policy.shutil,'disk_usage',return_value=disk), \
                patch.object(policy,'SOURCE_LIMIT',10), patch.object(policy,'CAP',20):
            self.assertTrue(self.cache.download_budget(episode,40,self.root))
            self.assertTrue(self.cache.download_budget(film,40,self.root))
            self.assertFalse(self.cache.download_budget(NEXT['id'],20,self.root))
            completed=self.root/'episode.mp4'
            completed.write_bytes(b'1234567890')
            self.assertTrue(self.cache.commit(episode,completed))
            self.assertTrue(self.cache.download_budget(film,0,self.root))
            disk.free=policy.FREE+79
            self.assertFalse(self.cache.download_budget(film,0,self.root))

    def test_download_threads_overlap_and_commit_each_title_once(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc = Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        third_episode = dict(policy.episode(SHOW,2,13),aired=True)
        second_film = dict(FILM_ITEM,id='m-32',trakt=32)
        third_film = dict(FILM_ITEM,id='m-33',trakt=33)
        playing = dict(policy.episode(SHOW,2,10),aired=True)
        episodes = [CURRENT,NEXT,third_episode]
        films = [FILM_ITEM,second_film,third_film]
        svc.state.update([playing]+episodes,{},films,[],set())
        svc.state.file(playing['id']).write_bytes(b'playing')
        svc.event({'id':playing['id'],'session':'fixture-playback','action':'start'})
        with svc.state.file('m-90').open('wb') as existing:
            existing.truncate(14_300_000_000)  # Sparse fixture for the Mini's current cache.
        svc.trakt_ok.set()
        slot_count=len(media.PORT_PAIRS)
        self.assertEqual(slot_count,6)
        self.assertEqual(len({port for pair in media.PORT_PAIRS for port in pair}),2*slot_count)
        running = threading.Barrier(slot_count,timeout=4)
        settled = threading.Barrier(slot_count,timeout=4)
        completed = threading.Barrier(slot_count,action=svc.stop.set,timeout=4)
        observed = []
        def acquire(item, addon, work, commit, interrupted, budget, ports, rates, *, stage, failures,
                    tv_upgrade=None, target_mbps=None, race_budget=None):
            self.assertTrue(budget(4_000_000_000))
            observed.append((item['id'],ports))
            with rates.transfer():
                running.wait()
                self.assertEqual(int(rates.path.read_text()), media.CACHE_RATE // slot_count)
                settled.wait()
            stage('Converting')
            staged = work/(item['id']+'.mp4')
            staged.write_bytes(b'checked')
            self.assertTrue(commit(staged,{},8400))
            completed.wait()
        disk=type('Disk',(),{'free':100_000_000_000})()
        with patch.object(media,'acquire',side_effect=acquire), patch.object(policy.shutil,'disk_usage',return_value=disk), \
                ThreadPoolExecutor(max_workers=slot_count) as pool:
            tasks = [pool.submit(svc.download,ports,i>=slot_count//2,i==0) for i,ports in enumerate(media.PORT_PAIRS)]
            for task in tasks:
                task.result(timeout=8)
        by_port = dict((ports,identity) for identity,ports in observed)
        self.assertEqual(len(observed),slot_count)
        self.assertCountEqual(by_port.values(),[item['id'] for item in episodes+films])
        self.assertTrue(all(svc.state.ready(identity) for identity in by_port.values()))
        self.assertIn(playing['id'],svc.state.live())
        self.assertFalse(svc.state.downloads)

    def test_cache_allowance_is_reclaimed_as_transfers_finish(self):
        rates = media.DownloadRates(self.root/'download-rate')
        with rates.transfer():
            with ExitStack() as other_transfers:
                for active in range(1,len(media.PORT_PAIRS)+1):
                    if active > 1:
                        other_transfers.enter_context(rates.transfer())
                    self.assertEqual(int(rates.path.read_text()), media.CACHE_RATE // active)
            self.assertEqual(int(rates.path.read_text()), media.CACHE_RATE)
            with self.assertRaises(RuntimeError), rates.transfer():
                raise RuntimeError('Transfer failed')
            self.assertEqual(int(rates.path.read_text()), media.CACHE_RATE)
        self.assertEqual(rates.active, 0)

    def test_existing_short_movie_is_unavailable_then_quarantined_and_requeued(self):
        self.sync()
        identity = FILM_ITEM['id']
        path = self.cache.file(identity)
        path.write_bytes(b'half movie')
        subtitles.sidecar(path,'eng').write_text('matching old sidecar')
        signature = self.cache.file_signature(identity)
        self.assertFalse(self.cache.ready(identity))
        self.assertFalse(self.cache.claim(identity,'television-a','start'))
        self.cache.update([CURRENT],{},[FILM_ITEM],[],set(),[(identity,signature,140,False,4212)])
        self.assertFalse(path.exists())
        # Up Next stays ahead of movie repairs even for movie-preferring workers.
        self.assertEqual(self.cache.take(prefer_movies=True),CURRENT)
        self.assertEqual(self.cache.take(prefer_movies=True),FILM_ITEM)
        saved = list((self.root/'rejected').glob('*/'+path.name))
        self.assertEqual(len(saved),1)
        self.assertEqual(saved[0].read_bytes(),b'half movie')
        self.assertTrue(subtitles.sidecar(saved[0],'eng').is_file())
        staged = self.root/'checked.mp4'
        staged.write_bytes(b'replacement')
        self.assertFalse(self.cache.commit(identity,staged,duration=4212))
        self.assertTrue(self.cache.commit(identity,staged,duration=8400))
        self.assertTrue(self.cache.ready(identity))
        self.assertFalse(subtitles.sidecar(path,'eng').exists())

    def test_movie_runtime_and_listing_size_use_the_feature_and_size_fields(self):
        self.assertTrue(media.matches_movie_runtime(140,8401))
        self.assertFalse(media.matches_movie_runtime(140,4212))
        self.assertFalse(media.matches_movie_runtime(None,8401))
        self.assertTrue(media.matches_movie_runtime(173, 10607))
        self.assertFalse(media.matches_movie_runtime(173, 10621))
        self.assertFalse(media.matches_movie_runtime(173, 10153))
        self.assertFalse(media.movie_video_matches(140,{'duration':'4200'},[{}],8401))
        item = dict(name='Movie Name',kind='movie',year=2020)
        clean = dict(name='Torrentio 1080p',title='Movie.Name.2020.1080p.WEBRip.1600MB.x264\n👤 60 💾 1.61 GB',
                     behaviorHints={'filename':'Movie.Name.2020.1080p.WEBRip.1600MB.x264.mkv'},infoHash='1'*40,fileIdx=0)
        short = dict(clean,behaviorHints={'filename':'Movie.Name.2020.V3.1080p.HDTS.x264.mkv'},infoHash='2'*40)
        part = dict(clean,behaviorHints={'filename':'Movie.Name.2020.CD1.1080p.WEBRip.mkv'},infoHash='3'*40)
        self.assertEqual([(h,n) for _,h,_,n in media.select(item,[clean,short,part])],
                         [('1'*40,int(1.61*1024**3))])

    def test_subtitles_publish_and_follow_video_retention(self):
        self.sync()
        identity = CURRENT['id']
        staged = self.root/'checked.mp4'
        staged.write_bytes(b'checked')
        english = self.root/'eng.vtt'
        english.write_text('WEBVTT\n\n00:01.000 --> 00:04.000\nHello\n')
        self.assertTrue(subtitles.valid(english,10))
        self.assertFalse(subtitles.valid(english,1))
        self.assertTrue(self.cache.commit(identity,staged,captions={'eng':english}))
        self.assertEqual(self.cache.public()['items'][identity]['subtitles'],['eng'])
        self.assertTrue(self.cache.claim(identity,'television-a','start'))
        self.sync(watched=[identity])
        target = subtitles.sidecar(self.cache.file(identity),'eng')
        self.assertTrue(target.is_file())
        self.assertTrue(self.cache.claim(identity,'television-a','stop'))
        self.sync(watched=[identity])
        self.assertFalse(target.exists())
        self.assertFalse(self.cache.ready(identity))

    def test_watchlist_only_displays_current_offer_or_verified_cache(self):
        film=dict(FILM_ITEM,offer='prime:amzn1.dv.gti.092410f1-2772-b65b-8b76-075d24da4054')
        future=dict(FILM_ITEM,id='m-999',aired=False,offer='netflix:12345678')
        unknown=dict(FILM_ITEM,id='m-998')
        self.cache.update([],{},[future,unknown,film],[],set())
        self.assertEqual([x['id'] for x in self.cache.public()['films']],[film['id']])
        self.assertEqual(self.cache.task(),unknown)
        self.complete(unknown)
        self.assertEqual([x['id'] for x in self.cache.public()['films']],[unknown['id'],film['id']])

    def test_active_playback_leases_and_pins_protect_only_owned_files(self):
        self.sync()
        self.complete(CURRENT)
        identity=CURRENT['id']
        self.assertTrue(self.cache.claim(identity,'television-a','start'))
        self.assertTrue(self.cache.claim(identity,'television-b','start'))
        unrelated=self.cache.media/'notes.mp4'
        unrelated.write_bytes(b'personal')
        self.sync(watched=[identity])
        self.assertTrue(self.cache.ready(identity))
        self.assertTrue(self.cache.claim(identity,'television-a','stop'))
        self.sync(watched=[identity])
        self.assertTrue(self.cache.ready(identity))
        self.assertTrue(self.cache.claim(identity,'television-b','pin'))
        self.sync(watched=[identity])
        self.assertIn(identity,self.cache.db['pins'])
        self.now+=151
        self.sync(watched=[identity])
        self.assertNotIn(identity,self.cache.db['pins'])
        self.assertFalse(self.cache.ready(identity))
        self.assertEqual(unrelated.read_bytes(),b'personal')

    def test_watched_pins_expire_when_idle(self):
        self.sync()
        episode, movie = CURRENT['id'], FILM_ITEM['id']
        for item in (CURRENT, FILM_ITEM):
            self.complete(item)
            self.assertTrue(self.cache.claim(item['id'],'television-a','pin'))
        self.sync()
        self.assertIn(episode,self.cache.db['pins'])
        plays = {movie:'2026-12-14T11:00:00.000Z'}
        for identity in (episode,movie):
            self.cache.downloads[identity] = 0
        self.sync(watched=[episode,movie],movie_plays=plays)
        for identity in (episode,movie):
            self.assertTrue(self.cache.ready(identity))
            self.assertIn(identity,self.cache.db['pins'])
            self.cache.finish(identity,0)
        self.sync(watched=[episode,movie],movie_plays=plays)
        self.assertEqual(self.cache.db['pins'],[])
        for identity in (episode,movie):
            self.assertFalse(self.cache.ready(identity))
            self.assertNotIn(identity,self.cache.ordered())

    def test_rewatch_pin_keeps_a_watched_movie_until_its_next_play(self):
        movie = FILM_ITEM['id']
        self.sync()
        self.complete(CURRENT)
        self.complete(FILM_ITEM)
        self.assertTrue(self.cache.claim(movie,'television-a','start'))
        first, second = {movie:'2026-12-01T20:00:00.000Z'}, {movie:'2026-12-14T11:00:00.000Z'}
        self.sync(watched=[movie],movie_plays=first)
        self.assertTrue(self.cache.claim(movie,'television-a','pin'))
        self.now += 151
        for _ in range(2):
            self.sync(watched=[movie],movie_plays=first)
            self.assertEqual(self.cache.db['pins'],[movie])
            self.assertTrue(self.cache.ready(movie))
        self.sync(watched=[movie],movie_plays=second)
        self.assertEqual(self.cache.db['pins'],[])
        self.assertFalse(self.cache.ready(movie))

    def test_space_checks_and_waiting_state(self):
        self.sync()
        self.cache.finish(CURRENT['id'],-900)
        self.assertEqual(self.cache.status(CURRENT['id']),'Queued')
        self.assertEqual(self.cache.task(),FILM_ITEM)
        with patch.object(policy.shutil,'disk_usage',return_value=type('Disk',(),{'free':policy.FREE+1})()):
            self.assertFalse(self.cache.budget(2,1,self.root))
        self.now+=901
        self.assertEqual(self.cache.task(),CURRENT)

    def test_atomic_commit_checks_new_watched_state(self):
        stage=self.root/'stage.mp4'
        stage.write_bytes(b'checked')
        self.sync(watched=[CURRENT['id']])
        self.assertFalse(self.cache.commit(CURRENT['id'],stage))
        self.assertTrue(stage.is_file())
        self.sync()
        self.assertTrue(self.cache.commit(CURRENT['id'],stage))
        self.assertTrue(self.cache.ready(CURRENT['id']))

    def test_no_skipping_an_unaired_next_episode(self):
        detail=[dict(number=2,episodes=[
            dict(season=2,number=12,first_aired='2026-12-15T12:00:00Z'),
            dict(season=2,number=13,first_aired='2026-12-13T12:00:00Z')])]
        self.assertIsNone(policy.next_episode(CURRENT,detail,NOW))
        detail[0]['episodes'][0]['first_aired']='2026-12-14T11:00:00Z'
        self.assertEqual(policy.next_episode(CURRENT,detail,NOW),NEXT)
        detail[0]['episodes'][0]['title']='  Second chapter  '
        following=policy.next_episode(CURRENT,detail,NOW)
        self.assertEqual(following,dict(NEXT,episodeTitle='Second chapter'))
        self.cache.update([following],{},[],[],set())
        self.assertEqual(self.cache.public()['items'][following['id']]['episodeTitle'],'Second chapter')

    def test_video_selection_rejects_bad_episode_wrong_movie_and_oversize(self):
        def entry(name,title='👤 20 💾 412 MB'):
            return dict(name='Torrentio 720p',title=title,infoHash='1'*40,fileIdx=0,
                        behaviorHints={'filename':name})
        items=[entry('Example.S02E11.720p.x264.mkv'),
               entry('Example.S02E11.720p.x264.mkv','👤 19 💾 412 MB'),
               entry('Example.S02E12.720p.x264.mkv'),
               entry('Example.S02E11.720p.x264.mkv','👤 50 💾 14 GB')]
        self.assertEqual(len(media.select(CURRENT,items)),1)
        films=[entry('Movie.Name.2020.720p.x264.mkv'),entry('Other.Movie.2020.720p.x264.mkv'),
               entry('Movie.Name.2010.720p.x264.mkv')]
        self.assertEqual(len(media.select(FILM_ITEM,films)),1)

    def test_large_healthy_source_wins_and_equal_health_prefers_fast_remux(self):
        def entry(marker, peers, size, source, resolution='1080p'):
            return dict(name=f'Torrentio {resolution}', title=f'👤 {peers} 💾 {size}',
                        infoHash=marker * 40, fileIdx=0,
                        behaviorHints={'filename': f'Example.S02E11.{resolution}.{source}.H264.mkv'})
        healthy = entry('1', 27, '3.73 GB', 'WEB-DL')
        slow = entry('2', 2, '854 MB', 'REENCODE')
        over_limit = entry('3', 60, '5.1 GB', 'WEB-DL')
        lower_resolution = entry('4', 70, '1.8 GB', 'WEB-DL', '720p')
        choices = media.select(CURRENT, [slow, healthy, over_limit, lower_resolution])
        self.assertEqual([choice[1] for choice in choices], ['1' * 40, '2' * 40, '4' * 40])
        self.assertGreater(choices[0][3], media.SOURCE_LIMIT)
        self.assertLess(choices[0][3], media.INPUT_SOURCE_LIMIT)
        compact = entry('5', 20, '1.8 GB', 'WEB-DL')
        large = entry('6', 20, '3.7 GB', 'WEB-DL')
        self.assertEqual([choice[1] for choice in media.select(CURRENT, [large, compact])],
                         ['5' * 40, '6' * 40])

        self.sync()
        incoming = 2 * media.source_budget(choices[0][3]) + media.SOURCE_LIMIT + 100_000_000
        disk = Mock(free=policy.FREE + incoming - 1)
        with patch.object(policy.shutil, 'disk_usage', return_value=disk):
            self.assertFalse(self.cache.download_budget(CURRENT['id'], incoming, self.root))
            disk.free += 1
            self.assertTrue(self.cache.download_budget(CURRENT['id'], incoming, self.root))
        self.assertEqual(self.cache.downloads[CURRENT['id']], incoming)

    def test_video_selection_prefers_promising_bilingual_sources(self):
        labels=['Example.S02E11.720p.ENG.mkv','Example.S02E11.720p.MULTI.mkv',
                'Example.S02E11.720p.ITA.ENG.mkv']
        entries=[dict(name='Torrentio 720p',title='👤 20 💾 412 MB',infoHash=str(i)*40,
                      fileIdx=0,behaviorHints=dict(filename=label)) for i,label in enumerate(labels,1)]
        self.assertEqual([x[1] for x in media.select(CURRENT,entries)],['3'*40,'2'*40,'1'*40])

    def test_acquire_reports_unwanted_dub_when_it_is_the_only_listing(self):
        dub = dict(name='Torrentio 1080p', title='👤 20 💾 854 MB',
                   infoHash='1' * 40, fileIdx=0,
                   behaviorHints={'filename': 'Example.S02E11.1080p.RUSSIAN.mkv'})
        with patch.object(media, 'fetch_listing', return_value=[dub]), \
                patch.object(media, 'toastflix_sources', return_value=[]), \
                self.assertRaisesRegex(media.UnwantedDub, 'Skipped unwanted dub'):
            media.acquire(CURRENT, 'test', self.root, Mock(), lambda: False,
                          Mock(return_value=True), media.PORT_PAIRS[0], {})

    def test_preferred_audio_routes_ahead_of_bilingual_sources(self):
        labels = ['ENG','MULTI','ITA.ENG','ITA']
        entries = [dict(name='Torrentio 720p',title='👤 20 💾 412 MB',infoHash=str(i)*40,
                        fileIdx=0,behaviorHints=dict(filename=f'Example.S02E11.720p.{tag}.mkv'))
                   for i,tag in enumerate(labels,1)]
        choices = media.select(dict(CURRENT,preferred_language='ita'),entries)
        self.assertEqual([x[1] for x in choices],['4'*40,'3'*40,'2'*40,'1'*40])

    def test_donor_selection_accepts_a_lower_resolution_with_the_missing_language(self):
        labels = [('576p', 'ITA'), ('1080p', 'ENG'), ('1080p', 'MULTI')]
        streams = [dict(name=f'Torrentio {quality}', title='👤 20 💾 412 MB',
                        infoHash=str(i)*40, fileIdx=0,
                        behaviorHints=dict(filename=f'Example.S02E11.{quality}.{language}.mkv'))
                   for i, (quality, language) in enumerate(labels, 1)]
        choices = media.select(dict(CURRENT, preferred_language='ita'), streams, donor=True)
        self.assertEqual([choice[1] for choice in choices], ['1'*40, '3'*40])

    def test_missing_caption_checks_episode_frame_rate_and_host(self):
        source = self.root/'raw.mkv'
        source.write_bytes(bytes(131072))
        original = dict(lang='ita',fpsMilli=23976,season=2,episode=11,
                        url=f'https://{subtitles.CAPTION_HOST}/verified.srt')
        rows = [dict(original,episode=12),dict(original,fpsMilli=25000),
                dict(original,url='https://example.net/wrong.srt'),
                dict(original,lang='eng'),original]
        def execute(command):
            Path(command[-1]).write_text('WEBVTT\n\n00:00:02.000 --> 00:00:03.000\nOpening\n\n'
                                        '00:13:59.000 --> 00:14:00.000\nClosing\n')
            return True
        with patch.object(subtitles,'fetch',side_effect=[json.dumps({'subtitles':rows}),b'valid SubRip']) as fetch:
            found = subtitles.find_missing(media.FFMPEG,source,self.root,CURRENT,
                                           dict(avg_frame_rate='24000/1001'),1200,{'eng'},execute)
        self.assertEqual(set(found),{'ita'})
        self.assertEqual(fetch.call_count,2)
        self.assertIn(f'/subtitles/series/{CURRENT["imdb"]}:2:11/videoHash=0000000000020000',fetch.call_args_list[0].args[1])
        self.assertEqual(fetch.call_args_list[1].args,(subtitles.CAPTION_HOST,'/verified.srt'))

    def test_transcribed_episode_captions_must_pass_dialogue_verification(self):
        track = dict(index=2, tags={'language':'eng'})
        output = self.root/'eng.vtt'
        cue = 'WEBVTT\n\n00:00:10.000 --> 00:00:13.000\nA complete line of dialogue.\n'
        def execute(args, timeout):
            if args[0] == media.FFMPEG:
                self.assertIn('0:2', args)
                self.assertTrue(args[-1].endswith('.flac'))
            else:
                self.assertEqual(args[args.index('--language')+1], 'en')
                self.assertEqual(timeout, 600)
                Path(args[1]).with_suffix('.vtt').write_text(cue)
            return True

        with patch.dict(os.environ, {'LETTO_CAPTION_MODEL': str(self.root)}), \
                patch.object(subtitles, 'WHISPER', __file__):
            for matches in (False, True):
                with self.subTest(matches=matches):
                    verify = Mock(return_value=matches)
                    result = subtitles.transcribe_episode(
                        media.FFMPEG, self.root/'video.mp4', [track], self.root,
                        'eng', 1200, execute, verify)
                    verify.assert_called_once()
                    self.assertEqual(result, output if matches else None)
                    self.assertEqual(output.exists(), matches)
                    self.assertEqual(list(self.root.glob('.caption-recovery-*')), [])
        self.assertEqual(output.read_text(), cue)

    def test_caption_sync_needs_dialogue_across_the_video_and_rejects_cut_drift(self):
        caption = self.root/'checked.vtt'
        dialogue = [
            'Did you remember to pack the sleeping bag?',
            'I left it beside the old wooden cabinet.',
            'We can pick it up after breakfast.',
            'Are we still meeting at the train station?',
            'The west entrance should be open at noon.',
            'Please tell the others to wait there.',
            'What are we going to cook tonight?',
            'There are some fresh carrots in the pantry.',
            'I will bring the bread from the bakery.',
        ]
        starts = (100,360,760)
        samples = []
        for i,start in enumerate(starts):
            heard = [(word,start+3+j*5) for j,line in enumerate(dialogue[i*3:i*3+3])
                     for word in subtitles.words(line)]
            samples.append((start,32,heard))
        def write_captions(shifts):
            lines = ['WEBVTT','']
            for i,(start,shift) in enumerate(zip(starts,shifts)):
                for j,line in enumerate(dialogue[i*3:i*3+3]):
                    at = start+3+j*5+shift
                    stamp = lambda s: f'{s//3600:02d}:{s//60%60:02d}:{s%60:02d}.000'
                    lines.extend([f'{stamp(at)} --> {stamp(at+3)}',line,''])
            caption.write_text('\n'.join(lines))
        write_captions((0,0,0))
        self.assertTrue(subtitles.synchronized(caption,samples))
        self.assertFalse(subtitles.synchronized(caption,[samples[0],(360,32,[]),(760,32,[])]))
        write_captions((0,4,8))
        self.assertFalse(subtitles.synchronized(caption,samples))

    def test_audio_keeps_both_requested_main_tracks(self):
        english=dict(index=1,codec_name='ac3',tags={'language':'en-US'},disposition={'default':1})
        italian=dict(index=2,codec_name='aac',tags={'language':'ita'})
        commentary=dict(index=3,codec_name='aac',tags={'language':'eng','title':'Commentary'})
        japanese=dict(index=4,codec_name='opus',tags={'language':'jpn'})
        plan=media.audio_plan([commentary,japanese,italian,english])
        self.assertEqual(plan,[(english,'eng'),(italian,'ita')])
        args=media.mux_audio(plan)
        self.assertIn('0:1',args)
        self.assertIn('0:2',args)
        self.assertNotIn('0:3',args)
        self.assertIn('language=ita',args)
        self.assertIn('language=eng',args)
        self.assertEqual(args[args.index('-c:a:1')+1],'copy')
        self.assertNotIn('-b:a:1',args)

    def test_audio_transcode_bitrate_scales_with_channel_count(self):
        for channels, bitrate in ((1,'144k'),(2,'256k'),(6,'384k'),(8,'512k'),(None,'256k')):
            with self.subTest(channels=channels):
                track = dict(index=1,codec_name='ac3')
                if channels is not None:
                    track['channels'] = channels
                args = media.mux_audio([(track,'eng')])
                self.assertEqual(args[args.index('-c:a:0')+1],'aac')
                self.assertEqual(args[args.index('-b:a:0')+1],bitrate)

    def test_audio_unknown_is_labeled_and_explicit_foreign_only_is_skipped(self):
        unknown=dict(index=1,codec_name='aac',tags={'language':'und'})
        self.assertEqual(media.audio_plan([unknown]),[(unknown,'und')])
        spanish = dict(unknown, tags={'language':'spa'})
        self.assertEqual(media.audio_plan([spanish]), [(spanish, 'spa')])

    def test_sync_evicts_only_confirmed_dropped_shows(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        svc.state=self.cache
        hidden=dict(title='Hidden',ids=dict(trakt=13,imdb='tt7654321',slug='hidden'))
        hidden_item=dict(policy.episode(hidden,1,1),aired=True)
        self.cache.update([CURRENT,NEXT,hidden_item],{},[FILM_ITEM],[],set())
        for item in (CURRENT,NEXT,hidden_item,FILM_ITEM):
            self.complete(item)
        idle,active=CURRENT['id'],NEXT['id']
        orphan=subtitles.sidecar(self.cache.file('e-12-5-3'),'ita')
        sidecar=subtitles.sidecar(self.cache.file(idle),'eng')
        for path in (orphan,sidecar):
            path.write_text('caption')
        self.assertTrue(self.cache.claim(idle,'pin','pin'))
        self.assertTrue(self.cache.claim(active,'tv','start',resume=True))
        point=dict(position=180,duration=1280)
        self.assertTrue(self.cache.checkpoint(active,'tv',1,point))
        self.cache.db['retry'][active]=NOW+3600
        self.cache.db['retry']['e-12-5-3']=NOW+3600
        svc.state.pending_blends[idle]=(CURRENT,None,self.cache.file_signature(idle))

        def get(path):
            route=path.split('?')[0]
            if route=='/users/hidden/progress_watched':
                return [dict(show=hidden)]
            if route=='/users/hidden/dropped':
                return [dict(show=SHOW)]
            if route.endswith('/progress/watched'):
                return {}
            if route.startswith('/sync/'):
                return []
            self.fail(path)

        reader=Mock(side_effect=get)
        with patch.object(svc,'reader',return_value=reader), patch.object(svc,'audit_movies',return_value=[]):
            svc.sync()
            self.assertTrue(svc.trakt_ok.is_set())
            hidden_calls=[call.args[0] for call in reader.call_args_list if call.args[0].startswith('/users/hidden/')]
            self.assertEqual(hidden_calls,[f'/users/hidden/{section}?type=show&limit=100&page=1'
                                           for section in ('progress_watched','dropped')])
            self.assertFalse(self.cache.file(idle).exists())
            self.assertFalse(orphan.exists())
            self.assertFalse(sidecar.exists())
            self.assertEqual(self.cache.db['retry'],{})
            self.assertEqual(self.cache.db['pins'],[])
            self.assertEqual(svc.state.pending_blends,{})
            self.assertTrue(self.cache.file(active).exists())
            self.assertNotIn(active,self.cache.public()['items'])
            self.assertFalse(self.cache.claim(active,'other','start'))
            self.assertFalse(self.cache.claim(active,'pin','pin'))
            self.assertTrue(self.cache.claim(active,'tv','heartbeat'))
            self.assertTrue(self.cache.checkpoint(active,'tv',2,point))
            self.assertTrue(self.cache.claim(active,'tv','stop'))
            svc.sync()
            self.assertFalse(self.cache.file(active).exists())
            self.assertEqual(self.cache.resume(active),{'resume':point})
            self.assertTrue(self.cache.complete(active,'tv'))
            self.assertEqual(self.cache.pending_completions()[0][1]['id'],active)
            self.assertTrue(self.cache.ready(hidden_item['id']))
            self.assertTrue(self.cache.ready(FILM_ITEM['id']))

    def test_dropped_download_cannot_publish_or_restore_a_retry(self):
        self.sync()
        self.assertEqual(self.cache.take()['id'],CURRENT['id'])
        identity=CURRENT['id']
        video=self.cache.file(identity)
        video.write_bytes(b'old cut')
        staged=self.root/'staged.mp4'
        staged.write_bytes(b'new cut')
        self.cache.update([CURRENT],{'card':identity},[],[],{identity},
                          successors={identity:NEXT},dropped_shows={12})
        self.assertEqual(self.cache.public()['up'],{})
        self.assertEqual(self.cache.public()['next'],{})
        self.assertTrue(video.exists())
        self.assertTrue(self.cache.should_stop(identity))
        self.assertFalse(self.cache.commit(identity,staged))
        self.cache.finish(identity,3600)
        self.assertNotIn(identity,self.cache.db['retry'])
        self.cache.update([],{},[],[],set(),dropped_shows={12})
        self.assertFalse(video.exists())
        self.sync()
        self.assertEqual(self.cache.take()['id'],identity)

    def test_unverifiable_drop_snapshot_leaves_cache_intact(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        svc=Service(self.root,dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48))
        self.addCleanup(svc.search_pool.shutdown)
        svc.state=self.cache
        self.sync()
        self.complete(CURRENT)
        full_page=[dict(show=dict(ids=dict(trakt=identity))) for identity in range(1,101)]
        failures=(
            ({},),
            ([dict(show=SHOW),{}],),
            (trakt_api.Unavailable('offline'),),
            (full_page,trakt_api.Unavailable('second page offline')),
        )
        for pages in failures:
            with self.subTest(pages=len(pages), initial_type=type(pages[0]).__name__):
                responses=Mock(side_effect=pages)

                def get(path):
                    return responses() if path.startswith('/users/hidden/dropped') else []

                with patch.object(svc,'reader',return_value=get):
                    svc.sync()
                self.assertEqual(responses.call_count,len(pages))
                self.assertFalse(svc.trakt_ok.is_set())
                self.assertTrue(self.cache.ready(CURRENT['id']))

    def test_failed_trakt_sync_leaves_cache_intact(self):
        (self.root/'stremio-up.json').write_text(json.dumps({'torrentioFilters':'providers=yts|language=italian'}))
        config=dict(lan='10.77.0.21',clients=['10.77.0.22'],token='a'*48)
        svc=Service(self.root,config)
        svc.state.update([CURRENT],{},[],[],set())
        svc.state.file(CURRENT['id']).write_bytes(b'ready')
        svc.state.db['off_queue_since']={CURRENT['id']:svc.state.now()-policy.RETENTION}
        with patch.object(svc,'reader',side_effect=RuntimeError('offline')):
            svc.sync()
        self.assertFalse(svc.trakt_ok.is_set())
        self.assertTrue(svc.state.ready(CURRENT['id']))

    def test_select_excludes_russian_and_foreign_dubs_for_english_show(self):
        show = dict(CURRENT, name='My Next Guest', original_language='eng')
        def stream(name, title, hash_char, peers=10, size='1.75 GB'):
            return dict(
                name='Torrentio\n1080p',
                title=f'{title}\n👤 {peers} 💾 {size}',
                infoHash=hash_char*40, fileIdx=0,
                behaviorHints=dict(filename=name),
            )
        ru_ultradox = stream(
            'My.Next.Guest.S02E11.1080p.Ru.Ultradox.mkv',
            'My.Next.Guest.S02.1080p.Ru.Ultradox', '1', peers=10, size='1.75 GB')
        ru_coldfilm = stream(
            'My.Next.Guest.S02E11.1080p.ColdFilm.mkv',
            'My.Next.Guest.S02.1080p.Rus.ColdFilm', '2', peers=2, size='1.74 GB')
        eng_megusta = stream(
            'My.Next.Guest.S02E11.1080p.HEVC.x265-MeGusta.mkv',
            'My Next Guest S02E11 1080p HEVC x265-MeGusta', '3', peers=14, size='544 MB')
        dual_eng_pl = stream(
            'My.Next.Guest.S02E11.1080p.WEB-DL.H265.ENG-Lektor.PL.mkv',
            'My Next Guest S02E11 [AUDIO #1 ENGLISH] [AUDIO #0 POLISH]', '4', peers=3, size='410 MB')
        cakes = stream(
            'My.Next.Guest.S02E11.1080p.WEB.H264-CAKES.mkv',
            'My Next Guest S02E11 1080p WEB H264-CAKES\n🇬🇧 / 🇮🇹 / 🇩🇪', '5', peers=9, size='1.84 GB')
        ranked = media.select(show, [ru_ultradox, ru_coldfilm, eng_megusta, dual_eng_pl, cakes])
        self.assertEqual([c[1] for c in ranked], ['5'*40, '4'*40, '3'*40])
        ru_show = dict(show, original_language='rus')
        ru_ranked = media.select(ru_show, [ru_ultradox, eng_megusta])
        self.assertEqual([c[1] for c in ru_ranked], ['3'*40, '1'*40])

    def test_audio_plan_skips_explicit_unwanted_foreign_only_tracks(self):
        rus = dict(index=1, codec_name='aac', tags={'language': 'rus'})
        und = dict(index=1, codec_name='aac', tags={'language': 'und'})
        self.assertEqual(media.audio_plan([rus]), [])
        self.assertEqual(media.audio_plan([rus], native_language='eng'), [])
        self.assertEqual(media.audio_plan([rus], native_language='rus'), [(rus, 'rus')])
        self.assertEqual(media.audio_plan([und], native_language='eng'), [(und, 'und')])

    def test_prepare_rejects_und_russian_audio_and_labels_und_english_audio(self):
        raw = self.root/'source.mkv'
        raw.write_bytes(b'raw')
        video = dict(codec_name='h264', width=1280, height=720, pix_fmt='yuv420p',
                     avg_frame_rate='24/1', bit_rate='2000000', duration='1200.0')
        und = dict(index=1, codec_name='aac', tags={'language': 'und'})
        item = dict(CURRENT, original_language='eng')
        with patch.object(media, 'probe', return_value=(video, [und], [], 1200.0)), \
                patch.object(media, 'detect_audio_language', return_value='rus'):
            self.assertIsNone(media.prepare(raw, self.root, item, ('ita', 'eng'), lambda: False, lambda _: None))
        staged_probe = (video, [dict(index=1, codec_name='aac', tags={'language': 'eng'})], [], 1200.0)
        captured = {}
        def fake_run(args, interrupted, timeout):
            if args[0] == media.FFMPEG and str(args[-1]).endswith('ready.mp4'):
                captured['cmd'] = args
                Path(args[-1]).write_bytes(b'mp4')
            return True
        with patch.object(media, 'probe', side_effect=[(video, [und], [], 1200.0), staged_probe]), \
                patch.object(media, 'detect_audio_language', return_value='eng'), \
                patch.object(media, 'run', side_effect=fake_run), \
                patch.object(media, 'decode_sample', return_value=True), \
                patch.object(subtitles, 'sync_verifier', return_value=None), \
                patch.object(subtitles, 'extract', return_value={}), \
                patch.object(subtitles, 'find_missing', return_value={}):
            result = media.prepare(raw, self.root, item, ('ita', 'eng'), lambda: False, lambda _: None)
        self.assertIsNotNone(result)
        self.assertIn('language=eng', captured['cmd'])

    def test_prepare_transcodes_large_compatible_h264_and_preserves_original_subtitle_choices(self):
        raw = self.root/'source.mkv'
        with raw.open('wb') as handle:
            handle.truncate(4_000_000_000)
        video = dict(codec_name='h264', width=1920, height=1080, pix_fmt='yuv420p',
                     avg_frame_rate='24/1', bit_rate='8000000', duration='3600')
        jpn = dict(index=1, codec_name='aac', tags={'language': 'jpn'})
        info = (video, [jpn], [], 3600)
        self.assertFalse(media.mobile_compatible(video, raw.stat().st_size))

        def execute(args, interrupted, timeout):
            if args[-1].endswith('ready.mp4'):
                self.assertEqual(args[args.index('-fs') + 1], str(media.SOURCE_LIMIT))
                self.assertEqual(args[args.index('-c:v') + 1], 'h264_videotoolbox')
                Path(args[-1]).write_bytes(b'transcoded')
            return True

        item = dict(CURRENT, preferred_language='jpn', original_language='ja', original_audio=True)
        with patch.object(media, 'probe', return_value=info), \
                patch.object(media, 'run', side_effect=execute), \
                patch.object(media, 'decode_sample', return_value=True), \
                patch.object(subtitles, 'extract', return_value={}) as extract, \
                patch.object(subtitles, 'find_missing', return_value={}):
            result = media.prepare(raw, self.root, item, subtitles.CODES, lambda: False, lambda _: None)
        self.assertIsNotNone(result)
        self.assertEqual(extract.call_args.kwargs['codes'], subtitles.CODES)

    def test_repair_cached_audio_requires_complete_decode_and_normalizes_detection(self):
        video = dict(index=0, codec_name='h264')
        audio = dict(index=1, codec_name='aac', channels=6, channel_layout=None, tags={'language': 'eng'})
        healthy = dict(audio, channel_layout='5.1')
        source = self.root/'source.mp4'

        def execute(args, interrupted, timeout):
            Path(args[-1]).write_bytes(b'fixture')
            return True

        with patch.object(media, 'run', side_effect=execute) as run, \
                patch.object(media, 'probe', side_effect=[(video, [audio], [], 60),
                                                         (video, [healthy], [], 60)]), \
                patch.object(media, 'decode_sample', side_effect=[True, False]) as decode:
            self.assertIsNone(media.repair_cached_audio(source, self.root, lambda: False))
        self.assertIn('aformat=channel_layouts=5.1', run.call_args.args[0])
        self.assertEqual([c.args[1] for c in decode.call_args_list], [5, 52])
        untagged = dict(healthy, tags={})
        japanese = dict(healthy, tags={'language': 'jpn'})
        with patch.dict(os.environ, {'LETTO_CAPTION_MODEL':'fixture'}), \
                patch.object(media, 'detect_audio_language', return_value='ja'), \
                patch.object(media, 'probe', side_effect=[(video, [untagged], [], 60),
                                                         (video, [japanese], [], 60)]), \
                patch.object(media, 'decode_sample', return_value=True), \
                patch.object(media, 'run', side_effect=execute) as run:
            staged, reason = media.repair_cached_audio(source, self.root, lambda: False)
        self.assertTrue(staged.is_file())
        self.assertIn('jpn', reason)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('-c') + 1], 'copy')
        self.assertIn('language=jpn', args)

    def test_mux_audio_reencodes_unknown_channel_layout_multichannel_aac(self):
        broken_6ch = dict(index=1, codec_name='aac', channels=6, channel_layout='unknown')
        ok_stereo = dict(index=2, codec_name='aac', channels=2, channel_layout='stereo')
        ok_51 = dict(index=3, codec_name='aac', channels=6, channel_layout='5.1')
        eac3_side = dict(index=4, codec_name='eac3', channels=6, channel_layout='5.1(side)')
        aac_side = dict(index=5, codec_name='aac', channels=6, channel_layout='5.1(side)')
        args = media.mux_audio([
            (broken_6ch, 'eng'), (ok_stereo, 'ita'), (ok_51, 'spa'),
            (eac3_side, 'eng'), (aac_side, 'ita'),
        ])
        self.assertEqual(args[args.index('-c:a:0')+1], 'aac')
        self.assertEqual(args[args.index('-b:a:0')+1], '384k')
        self.assertEqual(args[args.index('-filter:a:0')+1], 'aformat=channel_layouts=5.1')
        self.assertEqual(args[args.index('-c:a:1')+1], 'copy')
        self.assertEqual(args[args.index('-c:a:2')+1], 'copy')
        self.assertNotIn('-filter:a:1', args)
        self.assertNotIn('-filter:a:2', args)
        self.assertEqual(args[args.index('-c:a:3')+1], 'aac')
        self.assertEqual(args[args.index('-b:a:3')+1], '384k')
        self.assertEqual(args[args.index('-filter:a:3')+1], 'aformat=channel_layouts=5.1')
        self.assertEqual(args[args.index('-c:a:4')+1], 'aac')
        self.assertEqual(args[args.index('-b:a:4')+1], '384k')
        self.assertEqual(args[args.index('-filter:a:4')+1], 'aformat=channel_layouts=5.1')

    @unittest.skipUnless(Path(media.FFMPEG).is_file() and Path(media.FFPROBE).is_file(),
                         'Requires the cache worker media tools')
    def test_mux_audio_canonicalizes_51_side_eac3_to_51_aac(self):
        src = self.root/'side51.mkv'
        out = self.root/'canonical51.mp4'
        subprocess.run([
            media.FFMPEG, '-nostdin', '-v', 'error', '-y',
            '-f', 'lavfi', '-i', 'color=c=black:s=160x90:r=24',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000',
            '-af', 'aformat=channel_layouts=5.1(side)', '-t', '2',
            '-c:v', 'libx264', '-c:a', 'eac3', str(src),
        ], check=True, timeout=30)
        _, audio, _, _ = media.probe(src)
        subprocess.run([
            media.FFMPEG, '-nostdin', '-v', 'error', '-y', '-i', str(src),
            '-map', '0:v:0', '-c:v', 'copy',
            *media.mux_audio([(audio[0], 'eng')]),
            '-movflags', '+faststart', str(out),
        ], check=True, timeout=30)
        _, out_audio, _, _ = media.probe(out)
        self.assertEqual(out_audio[0]['codec_name'], 'aac')
        self.assertEqual(out_audio[0]['channels'], 6)
        self.assertEqual(out_audio[0]['channel_layout'], '5.1')
        self.assertFalse(media.needs_channel_layout_fix(out_audio[0]))

    def test_extract_accepts_embedded_non_forced_subs_for_foreign_audio_but_keeps_same_lang_strict(self):
        cues = '\n\n'.join(
            f'{0:02d}:{i:02d}:00.000 --> {0:02d}:{i:02d}:03.000\nLine {i}'
            for i in range(1, 15)
        )
        def execute(cmd):
            Path(cmd[-1]).write_text('WEBVTT\n\n' + cues + '\n')
            return True
        tracks = [
            dict(index=2, codec_name='subrip', tags={'language': 'eng'}, disposition={'forced': 1}),
            dict(index=3, codec_name='subrip', tags={'language': 'eng'}, disposition={'default': 1}),
        ]
        jpn_audio = [dict(index=1, codec_name='aac', tags={'language': 'jpn'})]
        with patch.dict(os.environ, {'LETTO_CAPTION_MODEL': str(self.root)}), \
                patch.object(subtitles, 'WHISPER', str(self.root/'whisper')):
            (self.root/'whisper').write_text('')
            verify_jpn = subtitles.sync_verifier('ffmpeg', self.root/'v.mp4', jpn_audio, 1200.0, lambda *_: True)
            got = subtitles.extract('ffmpeg', self.root/'raw.mkv', self.root, tracks, 1200.0, execute, verify_jpn)
            self.assertEqual(list(got), ['eng'])
            # Same-language audio still calls the timing verifier.
            eng_audio = [dict(index=1, codec_name='aac', tags={'language': 'eng'})]
            verify_eng = subtitles.sync_verifier('ffmpeg', self.root/'v.mp4', eng_audio, 1200.0, lambda *_: False)
            self.assertEqual(
                subtitles.extract('ffmpeg', self.root/'raw.mkv', self.root, tracks, 1200.0, execute, verify_eng),
                {},
            )
            # Forced-only track on foreign audio is rejected.
            self.assertEqual(
                subtitles.extract('ffmpeg', self.root/'raw.mkv', self.root, tracks[:1], 1200.0, execute, verify_jpn),
                {},
            )
        # Missing model fails closed even for foreign audio.
        with patch.dict(os.environ, {'LETTO_CAPTION_MODEL': str(self.root/'missing')}):
            verify_missing = subtitles.sync_verifier('ffmpeg', self.root/'v.mp4', jpn_audio, 1200.0, lambda *_: True)
            self.assertEqual(
                subtitles.extract('ffmpeg', self.root/'raw.mkv', self.root, tracks, 1200.0, execute, verify_missing),
                {},
            )

    def test_state_update_propagates_original_language_to_successor_episodes(self):
        first = dict(policy.episode(dict(SHOW, language='en'), 2, 11), aired=True)
        second = dict(policy.episode(SHOW, 2, 12), aired=True)
        self.assertNotIn('original_language', second)
        self.cache.update([first], {}, [], [second], set())
        self.assertEqual(self.cache.db['items'][second['id']]['original_language'], 'eng')

    def test_expected_media_duration_handles_subtitle_inflated_mkv(self):
        video = {'index': 0, 'codec_name': 'h264', 'tags': {'DURATION': '00:47:06.865000000'}}
        audio = {'index': 1, 'codec_name': 'eac3', 'tags': {'language': 'eng', 'DURATION': '00:47:06.944000000'}}
        sub_long = {'index': 15, 'codec_name': 'subrip', 'duration': '2842.965000',
                    'tags': {'language': 'ell', 'DURATION': '00:47:16.959000000'}}
        tracks = [(audio, 'eng')]
        self.assertEqual(
            media.expected_media_duration(video, tracks, [sub_long], 2842.965),
            (2826.944, 2826.865),
        )
        # Missing DURATION tags fall back to container duration.
        self.assertEqual(
            media.expected_media_duration({'index': 0, 'tags': {}}, tracks, [sub_long], 2842.965),
            (2842.965, 2842.965),
        )
        # Missing subtitle explanation falls back to container duration.
        short_sub = {'index': 2, 'codec_name': 'subrip', 'tags': {'DURATION': '00:45:57.421000000'}}
        self.assertEqual(
            media.expected_media_duration(video, tracks, [short_sub], 2842.965),
            (2842.965, 2842.965),
        )
        # >5s video/audio mismatch falls back to container duration.
        mismatched_audio = {'index': 1, 'tags': {'DURATION': '00:47:00.000000000'}}
        self.assertEqual(
            media.expected_media_duration(video, [(mismatched_audio, 'eng')], [sub_long], 2842.965),
            (2842.965, 2842.965),
        )
        # >120s gap falls back to container duration.
        self.assertEqual(
            media.expected_media_duration(video, tracks, [{'duration': '3000.0'}], 3000.0),
            (3000.0, 3000.0),
        )

    def test_prepare_accepts_subtitle_inflated_mkv_and_rejects_truncated_output(self):
        raw = self.root/'source.mkv'
        raw.write_bytes(b'x')
        staged = self.root/'ready.mp4'
        staged.write_bytes(b'y')
        src_video = {
            'index': 0, 'codec_name': 'h264', 'width': 1920, 'height': 1080,
            'pix_fmt': 'yuv420p', 'avg_frame_rate': '24000/1001', 'r_frame_rate': '24000/1001',
            'bit_rate': '5000000', 'tags': {'DURATION': '00:47:06.865000000'},
        }
        src_audio = {
            'index': 1, 'codec_name': 'eac3', 'channels': 6, 'channel_layout': '5.1(side)',
            'tags': {'language': 'eng', 'DURATION': '00:47:06.944000000'},
        }
        src_sub = {'index': 2, 'codec_name': 'subrip', 'duration': '2842.965000', 'tags': {'language': 'eng'}}
        out_video = {
            'index': 0, 'codec_name': 'h264', 'width': 1920, 'height': 1080,
            'pix_fmt': 'yuv420p', 'avg_frame_rate': '24000/1001', 'duration': '2826.907000',
        }
        out_audio = {
            'index': 1, 'codec_name': 'aac', 'channels': 6, 'channel_layout': '5.1',
            'tags': {'language': 'eng'},
        }
        item = {'id': 'e-126697-7-1', 'kind': 'series', 'original_language': 'eng'}
        with patch.object(media, 'probe', side_effect=[
            (src_video, [src_audio], [src_sub], 2842.965),
            (out_video, [out_audio], [], 2826.944),
        ]), patch.object(media, 'run', return_value=True), \
                patch.object(media, 'decode_sample', return_value=True), \
                patch.object(media.cache_picture, 'usable_source', return_value=True), \
                patch.object(media, 'mobile_compatible', return_value=True), \
                patch.object(subtitles, 'sync_verifier', return_value=None), \
                patch.object(subtitles, 'extract', return_value={}), \
                patch.object(subtitles, 'find_missing', return_value={}):
            res = media.prepare(raw, self.root, item, ('eng',), lambda: False, lambda *_: None)
        self.assertIsNotNone(res)
        self.assertAlmostEqual(res[2], 2826.944, places=3)

        with patch.object(media, 'probe', side_effect=[
            (src_video, [src_audio], [src_sub], 2842.965),
            (dict(out_video, duration='2820.0'), [out_audio], [], 2820.0),
        ]), patch.object(media, 'run', return_value=True), \
                patch.object(media.cache_picture, 'usable_source', return_value=True), \
                patch.object(media, 'mobile_compatible', return_value=True):
            self.assertIsNone(
                media.prepare(raw, self.root, item, ('eng',), lambda: False, lambda *_: None)
            )


if __name__=='__main__':
    unittest.main()
