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
 def test_priority(self):
  old=[dict(name='One',season=1,episode=1),dict(name='Two',season=1,episode=1)]
  hint=[dict(name='Example',date='2026-12-13',until='2026-12-20')]
  def resolve(prior,day):return r.sort_activity(old,[],hint,prior,'2026-12-'+str(day))
  first,ids=resolve([],13)
  self.assertEqual(first[0]['name'],'Example')
  old[1]['episode']=2
  second,ids=resolve(ids,14)
  self.assertEqual(second[0]['name'],'Two')
  self.assertEqual(resolve(ids,15)[0],second)
  self.assertEqual(len(resolve(ids,20)[0]),2)
  old.pop()
  self.assertEqual(resolve(ids,21)[0],old)
 def test_rewatch(self):
  q=[dict(name='Some series',season=5,episode=12)]
  provider=[dict(name='Some Series',provider='max',progress='S1 E2')]
  first,ids=r.sort_activity(q,provider,[],[],'2026-12-13')
  self.assertEqual(len(first),1)
  self.assertEqual(first[0],q[0])
  self.assertEqual(r.sort_activity([],provider,[],[],'2026-12-13')[0],provider)
 def test_signed_out(self):
  r.save('daily.json',{'up':[dict(name='An example',season=2,episode=2)],'picks':[]})
  with patch.object(r.providers,'collect',return_value=({'max':'login'},[])),patch.object(r,'read_trakt',side_effect=RuntimeError):
   self.assertRaises(RuntimeError,r.make)
   self.assertEqual(r.read('daily.json',{})['up'][0]['episode'],2)
 def test_seen(self):
  q=[dict(name='Derry Girls',season='1',episode='2',slug='derry-girls')]
  with patch.object(r.providers,'collect',return_value=({},[])),patch.object(r,'read_trakt',return_value=(q,{'camera-cafe':4,'derry-girls':1,'klaus-2019':1})),patch.object(r,'discovery',return_value=[{'name':'Fiction','netflix':'80183187'}]),patch.object(r,'images'),patch.object(r,'refresh',side_effect=lambda _,rows:list(range(len(rows)))):
   data=r.make()
   self.assertEqual(data['up'][0]['episode'],2)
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
  old=dict(name='Example',slug='example',season=1,episode=1,target=['example',1,1,'98765432'])
  picks=[{'name':'Other','netflix':'12345678'}]
  r.save('daily.json',dict(date='2026-12-14',up=[old],picks=picks))
  next_episode=dict(old,episode=2)
  reader=lambda path:{'episodes':{'watched_at':'new'},'movies':{}}
  with patch.object(tr,'reader',return_value=reader),patch.object(tr,'exclusions',return_value={}),patch.object(tr,'collect',return_value=([next_episode],{})) as collect,patch.object(r,'deliver') as deliver,patch.object(r,'refresh') as rank,patch.object(r.providers,'collect') as providers:
   self.assertTrue(r.event_refresh())
   self.assertFalse(r.event_refresh())
   collect.assert_called_once()
   deliver.assert_called_once_with(enrich=False)
   rank.assert_not_called()
   providers.assert_not_called()
  feed=r.read('daily.json',{})
  self.assertEqual(feed['up'][0]['episode'],2)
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
