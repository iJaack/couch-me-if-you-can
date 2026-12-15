import unittest
from unittest.mock import patch
import temporary as t
class Tests(unittest.TestCase):
 def test_parse(self):
  self.assertEqual(t.parse(['Watch Sample. Season 2, Episode 8: Finale. 1 of 2. 1 h 12 min remaining.', 'Add to List']),[dict(name='Sample',season=2,episode=8,minutes=72)])
  self.assertEqual(t.parse(['Watch Movie. 2 of 2. 7 min remaining.']),[dict(name='Movie',minutes=7)])
 def test_unknown(self):
  self.assertFalse(t.personal([dict(name='Other')],[dict(name='Sample')]))
  self.assertTrue(t.personal([dict(name='Sample')],[dict(name='sample')]))
 def test_busy(self):
  with patch.object(t,'tabs',return_value=[dict(id='tab-user',active=True,profile='default',playingAudio=False)]),patch.object(t,'idle',return_value=False),patch.object(t,'run') as command:
   self.assertRaises(RuntimeError,t.capture)
   command.assert_not_called()
 def test_failure_cleanup(self):
  user=dict(id='tab-original',active=True,profile='default',playingAudio=False)
  own=dict(user,id='tab-temp',active=False,pinned=False)
  state=[user]
  def command(*args):
   if args[2]=='open':
    state.append(own)
    return '{"results":[{"tabs":["tab-temp"]}]}'
   if args[2]=='mute':own.update(muted=True,playingAudio=True,url='https://www.netflix.com/browse')
   if args[2]=='activate':
    for tab in state:tab['active']=tab['id']==args[3]
   if args[2]=='close':
    self.assertEqual(args[3],own['id'])
    state.remove(own)
  with patch.object(t,'tabs',side_effect=lambda:list(state)),patch.object(t,'run',side_effect=command),patch.object(t,'idle',return_value=True):
   with self.assertRaises(ValueError):
    with t.temporary('https://www.hbomax.com/',True):raise ValueError()
   with t.temporary('https://www.netflix.com/browse',True) as check:
    self.assertTrue(check()['muted'])
   self.assertEqual(state,[user])
   self.assertTrue(user['active'])
if __name__=='__main__':unittest.main()
