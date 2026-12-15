import unittest
from unittest.mock import patch
import streaming as s,providers as p
class StreamingTests(unittest.TestCase):
 def test_episode(self):
  for progress in ['S3 E9','Season 3, Episode 9','Stagione 3 · Episodio 9']:
   row=s.cards('prime',[dict(name='Demo',progress=progress)])[0]
   self.assertEqual((row['season'],row['episode']),(3,9))
 def test_native(self):
  rows=s.cards('apple',[dict(name=x) for x in ['More details','Watch Demo, S2 E4: Test','Demo, S2 E4','Film, 22 min remaining']],True)
  self.assertEqual([x['name'] for x in rows],['Demo','Film'])
  self.assertEqual(rows[0]['episode'],4)
  self.assertNotIn('episode',rows[1])
 def test_domain(self):
  with patch.object(p,'browse',side_effect=['','{"origin":"other.com","state":"ok","rows":[{"name":"Private"}]}','']):
   self.assertEqual(p.extract('apple',p.sites['apple'],{'id':'test'}),('redirect',[]))
 def test_netflix(self):
  row=s.cards('netflix',[dict(name='Demo',path='/title/12345678',progress='S2 E3')])[0]
  self.assertEqual(row['netflix'],'12345678')
 def test_single_native_tab(self):
  with patch.object(s.temporary,'idle',return_value=True),patch.object(s.temporary,'temporary') as tab,patch.object(s,'native',return_value=('no row',[])) as native:
   for site in ('netflix','prime','apple','disney'):
    self.assertEqual(p.scan(site),('no row',[]))
   native.assert_called_with('disney','https://www.disneyplus.com/it-it/home')
   self.assertEqual(native.call_count,4)
   tab.assert_not_called()
 def test_busy(self):
  with patch.object(s.temporary,'idle',return_value=False),patch.object(s.temporary,'temporary') as tab:
   self.assertEqual(p.scan('prime'),('busy',[]))
   tab.assert_not_called()
if __name__=='__main__':unittest.main()
