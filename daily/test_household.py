"""Offline household regression tests. No account or media source is contacted."""
import datetime as dt
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import cache_policy as policy
from cache_server import Service
import discover
import source
import trakt_api


def episode(number):
    show = dict(title='Fixture', ids=dict(trakt=12, imdb='tt1234567', slug='fixture'))
    return dict(policy.episode(show, 1, number), aired=True)


class Household(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        policy.save(self.root/'stremio-up.json', {'torrentioFilters': 'providers=yts|language=italian'})
        self.service = Service(self.root, dict(lan='10.1.1.2', clients=['10.1.1.3'], token='a'*48))
        self.addCleanup(self.service.search_pool.shutdown)
        self.owner = self.service.state
        self.alexa = self.service.secondary.state
        self.one, self.two = episode(1), episode(2)
        self.key = self.one['id']

    def test_inventory_leases_pins_and_shared_release(self):
        self.owner.update([self.one], {}, [], [], set())
        self.owner.file(self.key).write_bytes(b'one')
        self.assertTrue(self.owner.claim(self.key, 'owner', 'pin'))
        self.assertFalse(self.alexa.claim(self.key, 'guest', 'start'))
        self.assertEqual(self.alexa.public()['episodes'], [])
        self.alexa.update([self.one], {}, [], [], set())
        self.assertEqual(self.alexa.public()['episodes'][0]['id'], self.key)
        self.assertEqual(self.alexa.public()['pins'], [])
        self.assertTrue(self.alexa.claim(self.key, 'guest', 'start', resume=True))
        self.assertEqual(self.owner.playing(), set())
        self.assertIn(self.key, self.owner.live())
        self.assertNotIn(self.key, self.owner.db.get('resume', {}))
        self.owner.remove_media(self.key)
        self.assertTrue(self.owner.file(self.key).is_file())
        self.alexa.claim(self.key, 'guest', 'stop')
        self.owner.update([], {}, [], [], {self.key})
        self.assertFalse(self.owner.claim(self.key, 'owner', 'start'))
        self.assertNotIn(self.key, self.owner.public()['items'])
        self.assertTrue(self.alexa.file(self.key).is_file())
        self.assertTrue(self.alexa.owns(self.key))
        self.alexa.update([], {}, [], [], {self.key})
        self.assertFalse(self.owner.file(self.key).exists())

    def test_legacy_and_profile_http_authorization(self):
        self.alexa.update([self.one], {}, [], [], set())
        self.alexa.file(self.key).write_bytes(b'one')
        server = ThreadingHTTPServer(('127.0.0.1', 0), self.service.handler())
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
        self.addCleanup(server.shutdown)
        def get(path, media=None):
            conn = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                headers = {'X-Forwarded-Uri': self.service.prefix+'/media/'+media} if media else {}
                conn.request('GET', self.service.prefix+'/api/'+path, headers=headers)
                response = conn.getresponse()
                body = response.read()
                return response.status, json.loads(body) if body else {}
            finally:
                conn.close()
        for path in ('state', 'profiles/jaack/state'):
            status, state = get(path)
            self.assertEqual((status, state['viewer'], state['items']), (200, 'jaack', {}))
        self.assertEqual(get('profiles/alexa/state')[1]['episodes'][0]['id'], self.key)
        self.assertEqual(get('profiles/invalid/state')[0], 404)
        for prefix, status in [('', 403), ('jaack/', 403), ('alexa/', 204), ('alexa/../', 403)]:
            for suffix in ('.mp4', '.tv.mp4', '.ita.vtt'):
                self.assertEqual(get('authorize', prefix+self.key+suffix)[0], status)

    def test_migration_restart_and_rollback_keep_post_upgrade_writes(self):
        root = self.root/'legacy'
        media = root/'media'
        media.mkdir(parents=True)
        old = policy.State(root/'state.json', media)
        old.update([self.one], {}, [], [], set())
        old.file(self.key).write_bytes(b'shared')
        policy.save(root/'activity-v1.json', {'account': 'original'})
        policy.migrate_household(root)
        owner = policy.State(root/'state.json', media)
        guest = policy.State(root/'alexa-state.json', media)
        owner.share_media(guest)
        owner.claim(self.key, 'jaack', 'pin')
        guest.update([self.one, self.two], {}, [], [], set())
        guest.file(self.two['id']).write_bytes(b'private')
        guest.claim(self.two['id'], 'alexa', 'pin')
        policy.save(root/'alexa-activity-v1.json', {'account': 'other'})
        policy.migrate_household(root)
        self.assertEqual(policy.load(root/'before-profiles/state.json', {})['pins'], [])
        with self.assertRaises(ValueError):
            policy.snapshot_for_rollback(root, media/'unsafe')
        snapshot = self.root/'rollback'
        policy.snapshot_for_rollback(root, snapshot)
        self.assertTrue((snapshot/'complete.json').exists())
        self.assertEqual(policy.load(snapshot/'alexa-state.json', {})['pins'], [self.two['id']])
        self.assertEqual(policy.load(snapshot/'alexa-activity-v1.json', {})['account'], 'other')
        legacy = policy.State(root/'state.json', media)
        self.assertEqual(legacy.db['pins'], [self.key])
        self.assertEqual(list(legacy.db['items']), [self.key])
        self.assertEqual(legacy.file(self.key).read_bytes(), b'shared')
        self.assertFalse(guest.file(self.two['id']).exists())
        self.assertEqual((snapshot/'media'/guest.file(self.two['id']).name).read_bytes(), b'private')
        with self.assertRaises(FileExistsError):
            policy.snapshot_for_rollback(root, snapshot)

    def test_shared_budget_one_reservation_per_blob_and_independent_floor(self):
        self.owner.update([self.one], {}, [], [], set())
        self.alexa.update([self.one, self.two], {}, [], [], set())
        self.assertEqual(self.owner.take()['id'], self.key)
        self.assertEqual(self.alexa.take()['id'], self.two['id'])
        self.assertEqual((policy.CAP, policy.FREE), (75_000_000_000, 30_000_000_000))
        disk = type('Disk', (), {'free':policy.FREE+100})()
        with patch.object(policy.shutil, 'disk_usage', return_value=disk), patch.object(policy, 'SOURCE_LIMIT', 10):
            with patch.object(policy, 'CAP', 19):
                self.assertTrue(self.owner.download_budget(self.key, 40, self.root))
                self.assertFalse(self.alexa.download_budget(self.two['id'], 60, self.root))
            with patch.object(policy, 'CAP', 20):
                self.assertTrue(self.alexa.download_budget(self.two['id'], 60, self.root))
                disk.free -= 1
                self.assertFalse(self.alexa.download_budget(self.two['id'], 60, self.root))

    def test_alexa_reader_never_falls_back_or_writes_as_owner(self):
        settings = {'trakt_username':'Jaack', 'alexa_trakt_username':'Alexa'}
        with patch.object(trakt_api, 'ROOT', self.root), patch.object(trakt_api, 'setting', settings.get), \
                patch.object(trakt_api, 'request') as remote:
            with self.assertRaises(FileNotFoundError):
                self.service.secondary.reader()
            remote.assert_not_called()
            policy.save(self.root/'alexa-trakt-session.json', dict(client='test', access='guest', expires=10**11))
            remote.return_value = {'user':{'username':'Jaack'}}
            with self.assertRaises(trakt_api.Unavailable):
                self.service.secondary.reader()
            remote.return_value = {'user':{'username':'Alexa'}}
            self.service.secondary.reader()('/sync/history', {'episodes':[]})
            remote.assert_called_with('/sync/history','test','guest',{'episodes':[]})
            settings['alexa_trakt_username'] = 'JAACK'
            self.assertEqual(trakt_api.expected_username(True), '')


class Streaming(unittest.TestCase):
    def test_country_chart_rank_category_week_and_availability(self):
        def row(rank, week, title):
            return json.dumps(dict(top10=dict(weekEndDate=week, rank=rank), top10Video=dict(title=title),
                                   displayVideo=dict(videoId=12345678, isAvailable=True)),separators=(',',':'))
        def fixture(url):
            if url.endswith('/tv'):
                return row(8, '2026-12-20', 'Series').encode()
            return (row(5,'2026-12-20','Film')+row(2,'2026-12-20','Earlier')+
                    row(1,'2026-12-13','Old week')+row(3,'2025-11-02','Stale')+
                    row(None,'2026-12-20','Unranked').replace(',"rank":null','')).encode()
        with patch.object(source,'get',side_effect=fixture):
            charts = source.discovery()
        choice = dict(name='Title',type='movie',trakt=34,offers=['netflix:12345678'])
        prime = dict(choice,offers=['prime','disney'])
        approved = dict(prime,provider='prime',added='2026-12-15',source='fixture')
        data = discover.streaming(['netflix','prime'],charts,[choice,prime],[prime],
                                  [None,prime,approved,approved,dict(approved,provider='netflix'),dict(approved,source='')],
                                  dt.date(2026,12,23))
        self.assertEqual([(i['type'],i['rank']) for i in data['charts']], [('movie',2),('movie',5),('show',8)])
        self.assertEqual({i['week'] for i in data['charts']}, {'2026-12-20'})
        self.assertEqual([i['offers'] for i in data['suggestions']], [['netflix:12345678','prime']])
        self.assertEqual([i['offers'] for i in data['popular']], [['prime']])
        self.assertEqual([i['offers'] for i in data['additions']], [['prime']])
