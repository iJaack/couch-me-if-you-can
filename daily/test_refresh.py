import datetime as dt
import os,tempfile,unittest,json
from pathlib import Path
from unittest.mock import patch
import refresh as r

class Tests(unittest.TestCase):
 def setUp(self):
  temp=tempfile.TemporaryDirectory()
  self.addCleanup(temp.cleanup)
  self.root=Path(temp.name)
  patcher=patch.object(r,'ROOT',self.root)
  patcher.start()
  self.addCleanup(patcher.stop)
 def test_official_chart_thumbnails(self):
  import base64,io
  from PIL import Image
  raw=io.BytesIO()
  Image.new('RGB',(800,450),'blue').save(raw,'JPEG')
  rows=[dict(type=kind,rank=1,netflix='12345678',img='https://dnm.nflximg.net/api/test.jpg') for kind in ('movie','show')]
  rows.append(dict(type='movie',rank=2,netflix='12345679',img='https://example.org/bad.jpg'))
  with patch.object(r,'discovery',return_value=rows),patch('source.get',return_value=raw.getvalue()) as get:
   picks=r.refresh_charts()
  self.assertEqual(get.call_count,2)
  charts=r.read('netflix-italy.json',[])
  self.assertEqual([x['type'] for x in charts],['movie','show','movie'])
  for card,pick in zip(charts[:2],picks):
   self.assertLessEqual(len(card['jpeg']),18000)
   self.assertEqual(Image.open(io.BytesIO(base64.b64decode(card['jpeg']))).size,(320,180))
   self.assertEqual(Image.open(io.BytesIO(base64.b64decode(pick['jpeg']))).size,(768,432))
   self.assertNotIn('chart_jpeg',pick)
  self.assertNotIn('jpeg',charts[2])
  self.assertFalse(any('img' in x for x in charts))
 def test_priority(self):
  old=[dict(name='One',season=1,episode=1),dict(name='Two',season=1,episode=1)]
  first,ids=r.sort_activity(old,[])
  self.assertEqual(first,old)
  old[1]['episode']=2
  second,ids=r.sort_activity(old,ids)
  self.assertEqual(second[0]['name'],'Two')
  self.assertEqual(r.sort_activity(old,ids)[0],second)
  old.pop()
  self.assertEqual(r.sort_activity(old,ids)[0],old)
 def test_deduplicate_trakt_activity(self):
  q=[dict(name='Some series',season=5,episode=12),dict(name='Some Series',season=5,episode=13)]
  first,ids=r.sort_activity(q,[])
  self.assertEqual(first,q[:1])
  self.assertEqual(r.sort_activity([],ids),([],[]))
 def test_new_episode_changes_activity_marker_only_after_airtime(self):
  current=dt.datetime.fromisoformat('2026-12-23T12:00:00+01:00')
  rows=[
   dict(first_aired='2026-12-23T11:15:00Z',episode=dict(ids=dict(trakt=91))),
   dict(first_aired='2026-12-22T11:15:00Z',episode=dict(ids=dict(trakt=14))),
  ]
  def get(path):
   if path=='/sync/last_activities':
    return {'episodes':{},'movies':{}}
   self.assertEqual(path,'/calendars/my/shows/2026-12-22/3')
   return rows
  with patch.object(r,'now',return_value=current):
   before=r.activity_marker(get)
  with patch.object(r,'now',return_value=current+dt.timedelta(minutes=30)):
   after=r.activity_marker(get)
   rows.reverse()
   self.assertEqual(after,r.activity_marker(get))
  self.assertNotEqual(before['aired'],after['aired'])
  self.assertEqual(after['aired'],r.hashlib.sha256(json.dumps([14,91]).encode()).hexdigest())

 def test_calendar_outage_leaves_watch_activity_available(self):
  def get(path):
   if path=='/sync/last_activities':
    return {'episodes':{'watched_at':'recent'},'movies':{}}
   raise OSError('calendar unavailable')
  self.assertEqual(r.activity_marker(get),dict(episodes='recent',movies=None,paused=None))

 def test_signed_out(self):
  r.save('daily.json',{'up':[dict(name='An example',season=2,episode=2)],'picks':[]})
  with patch.object(r,'read_trakt',side_effect=RuntimeError):
   self.assertRaises(RuntimeError,r.make)
   self.assertEqual(r.read('daily.json',{})['up'][0]['episode'],2)
 def test_seen(self):
  q=[dict(name='Derry Girls',season='1',episode='2',slug='derry-girls')]
  with patch.object(r,'read_trakt',return_value=(q,{'camera-cafe':4,'derry-girls':1,'klaus-2019':1})),patch.object(r,'discovery',return_value=[{'name':'Fiction','netflix':'80183187'}]),patch.object(r,'images'),patch.object(r,'refresh',side_effect=lambda _,rows:list(range(len(rows)))):
   data=r.make()
   self.assertEqual(data['up'][0]['episode'],2)
   self.assertEqual(data['upSource'],'trakt')
   self.assertFalse({'Camera Café','Derry Girls','Klaus'} & {t['name'] for t in data['picks']})
 def test_failure_retains(self):
  r.save('daily.json',{'date':'2025-01-02'})
  with patch.object(r,'make',side_effect=ValueError),patch.object(r.sys,'argv',['refresh','--generate']):r.main()
  self.assertEqual(r.read('daily.json',{})['date'],'2025-01-02')
 def test_once(self):
  r.save('daily.json',{'date':r.now().date().isoformat()})
  with patch.object(r,'make') as gen:r.main();gen.assert_not_called()
 def test_home_event_updates_only_queue_and_coalesces_marker(self):
  import trakt_api as tr
  (self.root/'trakt-api.enabled').touch()
  (self.root/'enabled').touch()
  (self.root/'delivery').touch()
  old=dict(name='Example',slug='example',season=1,episode=1,episodeTitle='First chapter',
           target=['example',1,1,'98765432'])
  picks=[{'name':'Other','netflix':'12345678'}]
  provider=dict(name='Provider series',slug='provider-max',provider='max')
  r.save('daily.json',dict(date='2026-12-14',up=[provider,old],picks=picks))
  r.save('resume.json',[provider])
  next_episode=dict(old,episode=2,episodeTitle='Second chapter')
  reader=lambda path:{'episodes':{'watched_at':'new'},'movies':{}}
  with patch.object(tr,'reader',return_value=reader),patch.object(tr,'exclusions',return_value={}),patch.object(tr,'collect',return_value=([next_episode],{})) as collect,patch.object(r,'deliver') as deliver,patch.object(r,'refresh') as rank:
   self.assertTrue(r.event_refresh())
   self.assertFalse(r.event_refresh())
   collect.assert_called_once()
   deliver.assert_called_once_with(enrich=False)
   rank.assert_not_called()
  feed=r.read('daily.json',{})
  self.assertEqual(len(feed['up']),1)
  self.assertEqual(feed['upSource'],'trakt')
  self.assertEqual(feed['up'][0]['episode'],2)
  self.assertEqual(feed['up'][0]['episodeTitle'],'Second chapter')
  self.assertNotIn('target',feed['up'][0])
  self.assertEqual(feed['picks'],picks)
 def test_delivery(self):
  r.save('daily.json',{'date':'2026-01-02','up':[]})
  with patch.object(r,'setting',side_effect={'tv_ssh_target':'tv-user@tv.example','tv_ssh_host_key_alias':'tv.example'}.get),patch('subprocess.run') as cmd:
   cmd.return_value.returncode=1
   self.assertRaises(RuntimeError,r.deliver)
   self.assertFalse((self.root/'delivered.json').exists())
   cmd.return_value.returncode=0
   cmd.return_value.stdout=r.hashlib.sha256((self.root/'daily.json').read_bytes()).hexdigest().encode()
   r.deliver();r.deliver();self.assertEqual(cmd.call_count,2)
   self.assertEqual(cmd.call_args.args[0][-3:],['--','tv-user@tv.example','letto-feed'])
if __name__=='__main__':unittest.main()
