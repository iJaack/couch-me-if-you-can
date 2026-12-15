import unittest,datetime as dt
from unittest.mock import patch
import extras as x, discover as d
class Extra(unittest.TestCase):
 def test_events(self):
  now=x.epoch('14-12-2026 00:01')
  row=dict(date_start='13-12-2026 23:30',date_end='14-12-2026 00:30',program={'title':'Sera'})
  self.assertEqual(x.events({'events':[row,{},dict(row,program=None)]},now),[[now-1860,now+1740,'Sera']])
  self.assertFalse(x.events({'events':[row]},now+1740))
  self.assertEqual(x.epoch('01-07-2026 12:00'),int(dt.datetime(2026,7,1,10,tzinfo=dt.timezone.utc).timestamp()))
 def test_cached(self):
  now=dt.datetime.now(x.ROME)
  cache={'day':now.date().isoformat(),'at':int(now.timestamp()),'cinema':[{'name':'Same'},{'name':'Other'}]}
  with patch.object(x,'fetch',side_effect=AssertionError):
   data=x.supplement(dict(up=[dict(name='Same')],picks=[]),now,lambda k,v:cache if k=='extras.json' else [],lambda *args:None)
   self.assertEqual(data['cinema'],[dict(name='Other')])
 def test_target(self):
  from urllib.parse import quote
  def webpage(link):
   return 'justwatch.com/it/<h3>Stream</h3><ul><a href="https://click.justwatch.com/?r='+quote(link,safe='')+'&uct_country=it"></a></ul>'
  ident='amzn1.dv.gti.cab87ab1-2772-b65b-8b76-075d24da4054'
  self.assertEqual(d.offers(webpage('https://app.primevideo.com/detail?gti='+ident)),['prime:'+ident])
  self.assertEqual(d.offers(webpage('https://app.primevideo.com/detail?gti=untrusted')),['prime'])
  self.assertEqual(d.offers(webpage('https://tv.apple.com/it/episode/title?showId=umc.cmc.apzybj6eqf6pzccd97kev7bs')),['apple:umc.cmc.apzybj6eqf6pzccd97kev7bs'])
