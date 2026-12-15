import datetime as dt,unittest
from unittest.mock import patch
import discover as d
import rank
import trakt_api
NOW=dt.datetime(2026,12,13,12,tzinfo=dt.timezone.utc)
SHOW=dict(title='Example',ids=dict(slug='example',trakt=4,tmdb=42),aired_episodes=11)
EP=dict(season=2,number=1)
EVENT=dict(show=SHOW,episode=EP,first_aired='2026-12-12T10:00:00Z')
class Discovery(unittest.TestCase):
 def test_search_deduplicates_by_type_and_keeps_unlisted_titles(self):
  future=dict(SHOW,year=2027,images={'poster':['https://other.invalid/img','media.trakt.tv/shows/4/medium/poster.webp']})
  rows=d.search_titles([{'type':'show','show':future},{'type':'show','show':future},{'type':'movie','movie':SHOW}])
  self.assertEqual([(r['type'],r['trakt']) for r in rows],[('show',4),('movie',4)])
  self.assertEqual(rows[0]['year'],2027)
  self.assertEqual(rows[0]['poster'],'https://media.trakt.tv/shows/4/medium/poster.webp')
 def test_page(self):
  older=dict(SHOW,title='Older',ids=dict(trakt=6,slug='older'),genres=['western'])
  def get_page(path):
   if '/movies?' in path:
    return [dict(movie=SHOW,plays=1)],dict(page='1',pages='1',items='1')
   if 'page=1' in path:
    return [dict(show=SHOW,plays=1)],dict(page='1',pages='2',items='2')
   return [dict(show=older,plays=9)],dict(page='2',pages='2',items='2')
  catalog=trakt_api.watched_catalog(get_page)
  self.assertIn(d.digest('Older'),d.watched(catalog))
  profile=rank.viewing_profile(catalog,[],NOW.timestamp())
  self.assertIn('western',profile['shows']['genres'])
  self.assertIn('Older',profile['shows']['recent'])
  self.assertEqual(profile['movies']['recent'],['Example'])

 def test_incomplete_history_is_rejected(self):
  def get_page(path):
   if 'page=1' in path:
    return [dict(show=SHOW)],dict(page='1',pages='2',items='2')
   return [],dict(page='2',pages='2',items='2')
  with self.assertRaisesRegex(trakt_api.Unavailable,'Incomplete Trakt history'):
   trakt_api.watched_catalog(get_page)

 def test_watchlist_art_uses_only_trakt_image_paths(self):
  film=dict(images={
   'fanart':['https://other.invalid/example.webp'],
   'poster':['media.trakt.tv/movies/42/medium/poster.webp'],
  })
  self.assertIsNone(d.trakt_art(film,'movie','fanart'))
  self.assertEqual(d.trakt_art(film,'movie','poster'),'https://media.trakt.tv/movies/42/medium/poster.webp')
  self.assertIsNone(d.trakt_art(film,'show','poster'))
 def test_offers(self):
  urls='<a href="https://click.justwatch.com/a?r=https%3A%2F%2Fwww.netflix.com%2Ftitle%2F123&uct_country=it">'
  page='justwatch.com/it/<h3>Stream</h3><ul>'+urls+'</ul>'
  self.assertEqual(d.offers(page),['netflix'])
  for bad in [page.replace('Stream','Buy'),page.replace('=it','=us'),page.replace('netflix.com','netflix.com.bad')]:
   self.assertEqual(d.offers(bad),[])
 def test_freshness(self):
  q=[dict(slug='example',season=2,episode=1)]
  def get(path):
   if 'hidden' in path:return []
   if 'calendar' in path:return [EVENT]
   if 'progress' in path:return dict(next_episode=EP)
   return SHOW
  self.assertFalse(d.releases(get,q,NOW))
  self.assertEqual(q[0]['fresh'],'2026-12-12')
  self.assertEqual(d.releases(get,[],NOW)[0][1]['season'],2)
  self.assertFalse(d.releases(get,[],NOW-dt.timedelta(days=3)))
  self.assertFalse(d.releases(lambda p:[dict(show=SHOW)] if 'hidden' in p else get(p),[],NOW))
 def test_promote_stremio_release_once(self):
  def get(path):
   if 'calendar' in path:return [EVENT]
   if 'progress' in path:return dict(next_episode=EP)
   if 'related' in path:return []
   return dict(SHOW,images=dict(fanart=['media.trakt.tv/shows/12/medium/fanart.webp']))
  queue=[dict(name='Seed',slug='seed')]
  with patch('stremio_sources.lookup',return_value='toastflix'),patch.object(d,'cover_queue'):
   groups=d.build(get,queue,set(),NOW,[],{'42':['max']},hidden={},stremio={})
  self.assertFalse(groups)
  self.assertEqual(queue[1]['watchSource'],'toastflix')
  self.assertEqual(queue[1]['episode'],1)
  self.assertIn('media.trakt.tv/',queue[1]['img'])
 def test_exclude(self):
  q=[dict(slug='seed',name='Seed')]
  def get(path):return [SHOW,SHOW] if 'related' in path else []
  self.assertEqual(d.build(get,q,{d.digest('Example')},NOW,[],{}),[])
  groups=d.build(get,q,set(),NOW,[],{'42':['max']})
  self.assertEqual(len(groups[0]['cards']),1)
  self.assertEqual(groups[0]['seed'],'Seed')
  with patch.object(d,'lookup',return_value=None):
   self.assertFalse(d.build(get,q,set(),NOW,[],{}))
 def test_cover(self):
  q=[dict(slug="test"),dict(slug="skip",jpeg="existing")]
  d.cover_queue(lambda p:dict(images=dict(fanart=["media.trakt.tv/shows/12/medium/fanart.webp"])),q)
  self.assertTrue(q[0]["img"].startswith("https://media.trakt.tv/"))
  self.assertNotIn("img",q[1])
 def test_fit(self):
  data=dict(up=[],picks=[dict(name='Keep',jpeg='x'*2700000)])
  self.assertEqual(d.fit(data)['picks'],[dict(name='Keep')])
