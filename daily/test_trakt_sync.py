from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cache_policy
import trakt_sync as sync


class ActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.service = SimpleNamespace(directory=base, state=cache_policy.State(base/'state.json', base),
            reader=lambda: self.request, stop=Mock(), condition=Mock(), home=Mock())
        self.service.stop.is_set.return_value = self.service.stop.wait.return_value = False
        self.plays = []
        self.sent = []
        self.uuid = 'first'
        self.next = 0
        setting = patch.object(sync, 'setting', return_value='fixture')
        setting.start()
        self.addCleanup(setting.stop)
        self.activity = sync.Activity(self.service)
        self.activity.flush()
        self.account = self.activity.snapshot()['account']

    def request(self, path, body=None):
        if path == '/users/settings':
            return dict(user=dict(username='fixture', ids=dict(uuid=self.uuid)))
        if path.startswith('/shows/42/'):
            return dict(ids=dict(trakt=98), season=2, number=1)
        if path.startswith('/sync/history') and not body:
            return self.plays[:]
        if body:
            self.sent.append((path, body))
            if path == '/sync/history':
                movie = body['movies'][0]
                self.plays.append(dict(movie=dict(title='Film', **movie), id=2**59+len(self.plays),
                                       watched_at=movie['watched_at']))
            if path == '/sync/history/remove':
                self.plays[:] = [p for p in self.plays if p['id'] not in body['ids']]
                return dict(deleted=dict(movies=1))
            if path.startswith('/scrobble'):
                return dict(action=path.split('/')[-1])
            return dict(added={next(iter(body)): 1})
        return []

    def event(self, op, key='m-5', **kw):
        self.next += 1
        return dict(dict(account=self.account, request='stable-sample-%d' % self.next,
                         key=key, op=op, at=time.time(), source='iPhone'), **kw)

    def test_receipt_reboot_retry_and_specific_rewatch(self):
        first = self.event('watch', at=time.time()-1000)
        self.activity.accept(first)
        self.activity = sync.Activity(self.service)
        self.assertTrue(self.activity.accept(first)['ok'])
        sync.post_action(self.request, first)  # remote accepted, local ack was lost
        self.activity.accept(self.event('watch'))
        self.activity.flush()
        history = self.activity.snapshot()['history']
        self.assertEqual(len(history), 2)
        self.assertEqual(history[1]['historyId'], str(2**59+1))
        self.assertFalse(self.activity.accept(self.event('remove', 'm-6', historyId=history[0]['historyId']))['ok'])
        self.activity.accept(self.event('remove', historyId=history[0]['historyId']))
        self.activity.flush()
        self.assertEqual(self.activity.snapshot()['history'], history[1:])

    def test_family_and_rating_targets(self):
        for op, key in [('save', 'e-42-2-1'), ('rate', 's-42'), ('rate', 'e-42-2-1')]:
            self.activity.accept(self.event(op, key, rating=9))
        self.activity.flush()
        self.assertEqual(self.sent, [
            ('/sync/watchlist', {'shows': [{'ids': {'trakt': 42}}]}),
            ('/sync/ratings', {'shows': [{'ids': {'trakt': 42}, 'rating': 9}]}),
            ('/sync/ratings', {'episodes': [{'ids': {'trakt': 98}, 'rating': 9}]})])

    def test_different_account_and_unmatched(self):
        self.assertFalse(self.activity.accept(self.event('save', account='other'))['ok'])
        self.activity.accept(self.event('save', 'show-tt1000000'))
        self.uuid = 'other'
        with self.assertRaises(sync.trakt_api.Unavailable):
            self.activity.flush()
        self.assertEqual(self.activity.snapshot()['pending'], 1)
        self.uuid = 'first'
        self.activity.flush()
        self.assertEqual(self.activity.snapshot()['unmatched'], ['show-tt1000000'])
        self.assertEqual(self.sent, [])

    def test_pause_even_at_90_and_exact_shared_position(self):
        self.activity.accept(self.event('pause', position=90, duration=100))
        self.activity.accept(self.event('position', position=90.12, duration=100))
        self.activity.flush()
        self.assertEqual(self.service.state.resume('m-5')['resume']['position'], 90.12)
        self.assertEqual([p for p, _ in self.sent], ['/scrobble/pause'])
        self.assertFalse(self.activity.accept(self.event('pause', position=1, duration=150))['ok'])

    def test_no_silent_rewind_after_tv_session(self):
        now = time.time()
        self.service.state.db['resume'] = {'m-5': dict(point=dict(position=58, duration=100),
            source='TV', at=now-20, session='tv-session', step=3)}
        for event in (self.event('finish', offline=True, base=now-80),
                      self.event('position', position=5, duration=100, at=now-30),
                      self.event('finish', source='TV', session='old-session')):
            self.assertEqual(self.activity.accept(event)['reason'], 'conflict')
        self.assertEqual(self.activity.snapshot()['progress']['m-5']['position'], 58)
        self.assertTrue(self.activity.accept(self.event('finish', base=now))['ok'])
        self.assertIsNone(self.service.state.resume('m-5')['resume'])

    def test_accepted_edit_visible_while_refresh_is_offline(self):
        self.activity.accept(self.event('rate', rating=9))
        with patch.object(self.activity, 'refresh', side_effect=OSError):
            with self.assertRaises(OSError):
                self.activity.flush()
        self.activity = sync.Activity(self.service)
        change, = self.activity.snapshot()['changes']
        self.assertEqual((change['account'], change['rating']), (self.account, 9))
        self.activity.flush()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.activity.snapshot()['pending'], 0)

    def test_newer_external_progress_is_shared_and_protected(self):
        now = time.time()
        self.activity.db['external'] = {'m-5': dict(position=24, duration=60, at=now-20, source='Trakt')}
        self.assertEqual(self.activity.shared_resume('m-5'), {'m-5': dict(position=24, duration=60)})
        event = self.event('pause', offline=True, base=now-100, position=5, duration=60)
        self.assertEqual(self.activity.accept(event)['reason'], 'conflict')
        self.assertTrue(self.activity.accept(self.event('finish'))['ok'])
        self.assertEqual(self.activity.shared_resume('m-5'), {'m-5': None})

    def test_invalid_inputs(self):
        for event in [self.event('watch', 's-42'), self.event('rate', rating=0),
                      self.event('save', 'unknown'), self.event('rate', rating=True)]:
            with self.assertRaises(ValueError):
                self.activity.accept(event)


if __name__ == '__main__':
    unittest.main()
