import unittest,datetime as dt,tempfile,json
from pathlib import Path
from unittest.mock import Mock,patch
import trakt_api as tr, providers, source
show={'ids':{'trakt':1,'slug':'demo'},'title':'Demo'}
def event(ep,date):return dict(show=show,episode=dict(season=1,number=ep),watched_at=date+'T12:00:00Z')
class API(unittest.TestCase):
 def setUp(self):
  self.events=[event(2,'2026-12-10')]
  self.hidden=[];self.paused=[]
  self.dropped=[]
  self.watched=[]
  self.progress=dict(next_episode=dict(season=2,number=4),seasons=[dict(number=1,episodes=[dict(number=2)]),dict(number=2,episodes=[dict(number=1)])])
 def get(self,path):
  if path.startswith('/users/me/history'):return self.events
  if path.startswith('/users/hidden/'):return self.dropped if '/dropped?' in path else self.hidden
  if path.startswith('/sync/watched/'):return self.watched
  if '/seasons/' in path:return dict(season=2,number=1,first_aired='2026-03-10T00:00:00Z')
  if path.startswith('/sync/playback'):return self.paused
  if path.startswith('/shows/1/progress/'):return self.progress
  if path.startswith('/shows/') and '/progress/' in path:return {}
  raise AssertionError(path)
 def queue(self):return tr.collect(self.get,tr.stamp('2026-12-13T10:00:00Z'))[0]
 def test_next(self):self.assertEqual(self.queue()[0]['episode'],4)
 def test_hidden(self):
  self.hidden=[dict(show=show)]
  self.assertFalse(self.queue())
 def test_dropped(self):
  self.dropped=[dict(show=show)]
  self.assertFalse(self.queue())
 def test_completed_episode_beats_later_pause(self):
  self.events=[event(1,'2026-12-10')]
  self.progress['seasons'][0]['episodes'][0]['completed']=True
  self.paused=[dict(show=show,episode=dict(season=1,number=2),paused_at='2026-12-12T12:00:00Z',progress=17)]
  self.assertEqual(self.queue()[0]['episode'],4)
 def test_finished(self):
  self.progress['next_episode']=None
  self.assertFalse(self.queue())
 def test_rewatches_do_not_hide_an_unfinished_show_outside_recent_history(self):
  self.events=[dict(movie={'ids':{'slug':'demo-film'}})]
  self.watched=[dict(show=dict(show, aired_episodes=5), plays=5,
                     last_watched_at='2026-12-09T12:00:00Z')]
  self.assertEqual(self.queue()[0]['episode'],4)
  self.progress['next_episode']=None
  self.assertFalse(self.queue())
 def test_recent_finished_shows_do_not_displace_unfinished_candidates(self):
  self.events=[dict(movie={'ids':{'slug':'demo-film'}})]
  self.watched=[dict(show=dict(show, aired_episodes=5), plays=4,
                     last_watched_at='2026-12-09T12:00:00Z')]
  for sid in range(2,22):
   finished=dict(show, ids=dict(trakt=sid,slug=f'finished-{sid}'), aired_episodes=5)
   self.watched.append(dict(show=finished,plays=5,last_watched_at='2026-12-10T12:00:00Z'))
  self.assertEqual(self.queue()[0]['episode'],4)
 def test_again(self):
  self.events.append(event(2,'2026-10-10'))
  self.assertEqual(self.queue()[0]['episode'],1)
  self.assertEqual(self.queue()[0]['season'],2)
 def test_pause(self):
  self.paused=[dict(show=show,episode=dict(season=1,number=3),paused_at='2026-12-12T12:00:00Z',progress=50)]
  self.assertEqual(self.queue()[0]['episode'],3)
  self.paused[0]['paused_at']='2026-11-01T10:00:00Z'
  self.assertEqual(self.queue()[0]['episode'],4)
 def test_manual(self):
  with tempfile.TemporaryDirectory() as d,patch.object(providers,'ROOT',Path(d)),patch.object(providers,'scan') as scan:
   self.assertEqual(providers.collect()[1],[])
   scan.assert_not_called()
 def test_account(self):
  with patch.object(tr,'setting',return_value='demo'),patch.object(tr,'request',return_value={'user':{'username':'different'}}):
   with self.assertRaisesRegex(tr.Unavailable,'Unexpected account'):tr.verify('app','dummy')
  with patch.object(tr,'setting',return_value='demo'),patch.object(tr,'request',return_value={'user':{'username':'Demo'}}):
   tr.verify('app','dummy')
  with patch.object(tr,'setting',return_value=''),patch.object(tr,'request') as request:
   with self.assertRaisesRegex(tr.Unavailable,'Configure the expected Trakt username'):tr.verify('app','dummy')
   request.assert_not_called()
 def test_switch(self):
  with tempfile.TemporaryDirectory() as d,patch.object(source,'ROOT',Path(d)),patch.object(source,'read_browser') as web,patch.object(tr,'read') as api:
   source.read_trakt();web.assert_called_once()
   (Path(d)/'trakt-api.enabled').touch()
   source.read_trakt();api.assert_called_once();web.assert_called_once()
 def test_browser_uses_local_profile_settings(self):
  profile={'trakt_username':'sample-user','trakt_display_name':'Sample Viewer'}
  with patch.object(source,'setting',side_effect=profile.get),patch.object(source,'browse') as browse:
   browse.side_effect=['','[{"episode":2}]','','[{"title":"Example"}]','']
   self.assertEqual(source.read_browser(),([{'episode':2}],[{'title':'Example'}]))
   self.assertEqual(browse.call_args_list[0].args,('open','https://app.trakt.tv/users/sample-user/progress','--read'))
   self.assertIn('"display": "Sample Viewer"',browse.call_args_list[1].kwargs['code'])
   self.assertEqual(browse.call_args.args,('close',))
 def test_rotate(self):
  with tempfile.TemporaryDirectory() as d,patch.object(tr,'ROOT',Path(d)),patch.object(tr,'SESSION',Path(d)/'session'):
   tr.persist('demo',dict(access_token='old',refresh_token='first',expires_in=10))
   with patch.object(tr,'request',side_effect=[dict(access_token='new',refresh_token='second',expires_in=3600),[]]) as call:
    self.assertEqual(tr.reader()('/users/me/history'),[])
    self.assertEqual(call.call_args_list[0].kwargs['body']['refresh_token'],'first')
    self.assertEqual(call.call_args_list[1].args[2],'new')
    self.assertEqual(json.loads(tr.SESSION.read_text())['refresh'],'second')
    self.assertEqual(tr.SESSION.stat().st_mode & 0o777,0o600)
 def test_unchanged(self):
  import refresh as r
  with tempfile.TemporaryDirectory() as d,patch.object(r,'ROOT',Path(d)),patch.object(r.sys,'argv',['refresh']):
   (Path(d)/'trakt-api.enabled').touch()
   r.save('daily.json',dict(date=r.now().date().isoformat(),up=[{}],picks=[{}]))
   r.save('last-trakt.json',dict(episodes='a',movies='b',paused=None))
   with patch.object(tr,'reader',return_value=lambda path:dict(episodes=dict(watched_at='a'),movies=dict(watched_at='b'))),patch.object(r,'make') as make:
    r.main();make.assert_not_called()
 def test_changed(self):
  import refresh as r
  with tempfile.TemporaryDirectory() as d,patch.object(r,'ROOT',Path(d)),patch.object(r.sys,'argv',['refresh']):
   (Path(d)/'trakt-api.enabled').touch()
   feed=dict(date=r.now().date().isoformat(),up=[{}],picks=[{}])
   r.save('daily.json',feed)
   with patch.object(tr,'reader',return_value=lambda path:dict(episodes=dict(watched_at='new'),movies={})),patch.object(r,'make',return_value=feed) as make:
    r.main();r.main();make.assert_called_once_with(True)

 def test_future(self):
  self.progress['next_episode']['first_aired']='2026-12-14T01:00:00Z'
  self.assertFalse(self.queue())
 def test_episode_receipt_reuses_exact_history_timestamp(self):
  at=int(tr.stamp('2026-12-14T12:00:00Z'))
  episode={'season':2,'number':7,'ids':{'trakt':444}}
  older={'episode':episode,'watched_at':'2026-12-01T10:00:00Z'}
  exact={'episode':episode,'watched_at':'2026-12-14T12:00:00.000Z'}
  get=Mock(side_effect=[episode,[older],{'added':{'episodes':1}},episode,[exact]])
  tr.record_episode(get,12,2,7,at)
  tr.record_episode(get,12,2,7,at)
  writes=[x.args for x in get.call_args_list if x.args[0]=='/sync/history']
  self.assertEqual(writes,[('/sync/history',{'episodes':[{'ids':{'trakt':444},'watched_at':'2026-12-14T12:00:00Z'}]})])
 def test_repeat_count(self):
  self.progress['seasons'][0]['episodes'][0]['stats']={'play_count':2}
  self.assertEqual(self.queue()[0]['episode'],1)
