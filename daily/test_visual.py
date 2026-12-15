import unittest
from unittest.mock import patch
import visual as v
def line(text,x,y):
 return dict(text=text,x=x,y=y,w=.12,h=.035,confidence=.99)
def sample():
 return [line('Sample Viewer',.7,.05),line('Continua a guardare',.06,.18),line('Demo Series',.06,.38),line('S2 E4',.06,.44),line('Popular now',.06,.49),line('Other S9 E9',.06,.51)]
class VisualTests(unittest.TestCase):
 def setUp(self):
  with_settings=patch.object(v,'setting',side_effect={'streaming_profile':'Sample Viewer','blocked_streaming_profile':'Other Viewer'}.get)
  with_settings.start()
  self.addCleanup(with_settings.stop)
 def test_boundary(self):
  self.assertEqual(v.parse(sample()),('ok',[dict(name='Demo Series',progress='S2 E4')]))
 def test_viewer(self):
  self.assertFalse(v.parse(sample()[1:])[1])
  self.assertFalse(v.parse(sample()+[line('Other Viewer',.7,.01)],True)[1])
  self.assertFalse(v.parse([line('Sign In',.7,.01)]+sample())[1])
  self.assertFalse(v.parse([line('Continue Watching for Other Viewer',.1,.18)]+sample()[2:],True)[1])
 def test_alignment(self):
  a=sample();a[3]['x']=.4
  self.assertFalse(v.parse(a)[1])
  a=sample();a[2]['confidence']=.4
  self.assertFalse(v.parse(a)[1])
 def test_two_cards(self):
  a=sample()+[line('Second Show S3 E8',.45,.4)]
  self.assertEqual(len(v.parse(a)[1]),2)
 def test_tab_changed(self):
  with patch.object(v,'APP') as app,patch.object(v.subprocess,'run') as run:
   tab=dict(id='tab-1',active=True,muted=True,profile='default',loading=False)
   run.return_value.returncode=0
   self.assertEqual(v.capture('apple',iter([tab,dict(tab,id='tab-2')]).__next__,True),('changed',[]))
 def test_fallback(self):
  import streaming as s
  with patch.object(s,'READER'),patch.object(s.subprocess,'run') as command,patch.object(s.temporary,'temporary') as tab,patch.object(s.temporary,'idle',return_value=True),patch.object(s.time,'sleep'),patch.object(s.temporary,'run',return_value='{"state":"no row"}'),patch.object(v,'capture',return_value=v.parse(sample())) as capture:
   command.return_value.returncode=0
   tab.return_value.__enter__.return_value.return_value={'loading':False}
   state,rows=s.native('netflix','https://www.netflix.com/browse')
   self.assertEqual((state,rows[0]['season'],rows[0]['episode']),('ok',2,4))
   self.assertTrue(capture.call_args.args[2])
   capture.reset_mock()
   with patch.object(s.temporary,'run',return_value='{"state":"login or picker"}'):
    self.assertFalse(s.native('netflix','https://www.netflix.com/browse')[1])
    capture.assert_not_called()
