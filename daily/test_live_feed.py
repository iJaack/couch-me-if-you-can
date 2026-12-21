import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import live_feed as live
import publish
from test_live_catalog import fixtures, STREAM


class LiveFeed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.marker = self.root/'live.enabled'
        self.marker.touch()
        self.owner = self.root/'live-allowlist.json'
        self.owner.write_text(json.dumps([dict(id='News.it', stream=STREAM, access='free-to-air')]))
        self.feed = self.root/'live.json'
        self.now = live.timestamp('2026-12-21T23:45:00Z')
        self.row = dict(id='News.it', stream=STREAM, country='IT', categories=[], quality=None,
                        name='News', guide_key='1', guide_site='tv.blue.ch', schedule=[])
        self.save()

    def save(self):
        self.feed.write_text(json.dumps(dict(generated_at='2026-12-21T23:44:00Z', schema=1, channels=[self.row])))

    def test_expiry_revocation_and_disable(self):
        self.assertEqual(live.channels(self.root, {}, self.now)[0]['expiresAt'], self.now-60+live.HORIZON)
        self.assertFalse(live.channels(self.root, {}, self.now+live.HORIZON))
        self.marker.unlink()
        self.assertFalse(live.channels(self.root, {}, self.now))
        self.marker.touch()
        self.owner.write_text('[]')
        self.assertFalse(live.channels(self.root, {}, self.now))
        self.feed.write_text('{')
        self.assertFalse(live.channels(self.root, {}, self.now))

    def test_tuner_schedule_and_tv_projection(self):
        self.owner.write_text(json.dumps([dict(id='News.it', stream=STREAM, access='free-to-air', number='5')]))
        rows = [[self.now-10, self.now+100, 'News'], [self.now-5, self.now+120, 'News'],
                [1, 2, 'old'], [self.now+120, self.now+200, 'News']]
        with patch.object(publish, 'ROOT', self.root), patch('live_feed.time.time', return_value=self.now):
            tv = json.loads(publish.render(dict(up=[], guide={'5': rows})))
        self.assertEqual(tv['liveChannels'], live.channels(self.root, {'5': rows}, self.now))
        self.assertEqual(tv['liveChannels'][0]['schedule'], [[self.now-10, self.now+120, 'News'], rows[-1]])
        self.assertNotIn('guide_key', tv['liveChannels'][0])

    def test_midnight_and_guide_failure(self):
        span = dict(AvailabilityStart='2026-12-22T00:30:00+01:00', AvailabilityEnd='2026-12-22T01:10:00+01:00')
        event = dict(Kind='Broadcast', Availabilities=[span], Content=dict(Description=dict(Title='Evening')))
        channel = dict(Kind='Channel', Identifier='1', Content=dict(Nodes=dict(Items=[event])))
        raw = json.dumps(dict(Nodes=dict(Items=[channel])))
        with patch.object(live.catalog, 'read_https', return_value=raw) as get:
            self.assertEqual(live.schedule(self.row, self.now), [[self.now-900, self.now+1500, 'Evening']])
            self.assertEqual(get.call_count, 3)
        with patch.object(live.catalog, 'read_https', side_effect=TimeoutError):
            self.assertEqual(live.schedule(self.row, self.now), [])
        self.assertFalse(list(live.pages('xumo.tv', '0#1&other=42', self.now)))

    def test_xumo_exact_id(self):
        event = dict(assetId='a', start='start', end='end')
        data = dict(channels=[dict(channelId=10, schedule=[event])], assets={'a': dict(title='Match')})
        self.assertEqual(list(live.listings(data, 'xumo.tv', '50#10')), [('start','end','Match')])
        self.assertFalse(list(live.listings(data, 'xumo.tv', '50#11')))

    def test_daily_job_uses_supported_mapping_and_skips_second_run(self):
        self.feed.unlink()
        data = fixtures()
        data['guides'].append(dict(channel='News.it', feed=None, site='tv.blue.ch', site_id='1'))
        build = live.catalog.build
        def run(*args, **kwargs):
            return build(*args, **kwargs, get_dataset=data.get, probe_stream=lambda url: None)
        with patch.object(live.catalog, 'build', side_effect=run) as job, patch.object(live, 'schedule', return_value=[]):
            with patch.object(live, 'schedule', side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    live.refresh(self.root)
                self.assertFalse(self.feed.exists())
            job.reset_mock()
            live.refresh(self.root)
            live.refresh(self.root)
            self.assertEqual(job.call_count, 1)
        self.assertEqual(json.loads(self.feed.read_bytes())['channels'][0]['guide_site'], 'tv.blue.ch')

    def test_failed_probe_retries_after_one_hour_then_resumes_daily_refresh(self):
        self.feed.unlink()
        data = fixtures()
        build = live.catalog.build
        with patch.object(live.catalog, 'probe', side_effect=[TimeoutError(), None]) as probe:
            def run(*args, **kwargs):
                return build(*args, **kwargs, get_dataset=data.get, probe_stream=probe)
            with patch.object(live.catalog, 'build', side_effect=run), patch.object(live, 'schedule', return_value=[]):
                live.refresh(self.root)
                self.assertEqual(live.channels(self.root, {}), [])
                generated = live.timestamp(json.loads(self.feed.read_bytes())['generated_at'])
                with patch.object(live.time, 'time', return_value=generated + 3599):
                    live.refresh(self.root)
                    self.assertEqual(probe.call_count, 1)
                with patch.object(live.time, 'time', return_value=generated + 3600):
                    live.refresh(self.root)
                self.assertEqual([row['id'] for row in live.channels(self.root, {})], ['News.it'])
                with patch.object(live.time, 'time', return_value=generated + 7200):
                    live.refresh(self.root)
                self.assertEqual(probe.call_count, 2)

    def test_selection_change_bypasses_failed_probe_delay(self):
        self.feed.write_text(json.dumps(dict(generated_at='2026-12-21T23:44:00Z',
                                             retry_failed_probes=True, channels=[])))
        os.utime(self.owner, (self.feed.stat().st_mtime + 1,) * 2)
        with patch.object(live.time, 'time', return_value=self.now), patch.object(live.catalog, 'build') as job:
            live.refresh(self.root)
            job.assert_called_once()

    def test_pruning_during_outage_does_not_delay_replacement(self):
        self.row['id'] = 'Revoked.it'
        self.save()
        build = live.catalog.build
        with patch.object(live.catalog, 'candidates', side_effect=OSError('offline')):
            with self.assertRaises(OSError):
                build(self.feed, self.root/'live-candidates.json', self.owner)
        self.assertEqual(json.loads(self.feed.read_bytes())['channels'], [])

        def recover(*args, **kwargs):
            return build(*args, **kwargs, get_dataset=fixtures().get, probe_stream=lambda url: None)
        with patch.object(live.time, 'time', return_value=self.now), patch.object(
                live.catalog, 'build', side_effect=recover), patch.object(live, 'schedule', return_value=[]):
            live.refresh(self.root)
        snapshot = json.loads(self.feed.read_bytes())
        self.assertEqual([row['id'] for row in snapshot['channels']], ['News.it'])
        self.assertNotIn('selection_pending', snapshot)

    def test_slow_guide_does_not_block_publishing_playable_channels(self):
        import threading
        self.feed.unlink()
        build = live.catalog.build
        gate = threading.Event()
        self.addCleanup(gate.set)

        def run(*args, **kwargs):
            return build(*args, **kwargs, get_dataset=fixtures().get, probe_stream=lambda url: None)

        def stalled(*args):
            if not gate.wait(2):
                raise AssertionError('publication waited for a stalled guide')
            return []

        with patch.object(live.catalog, 'build', side_effect=run), patch.object(
                live, 'schedule', side_effect=stalled), patch.object(live, 'GUIDE_DEADLINE', 0.05, create=True):
            live.refresh(self.root)
        gate.set()
        self.assertEqual([row['id'] for row in live.channels(self.root, {})], ['News.it'])
