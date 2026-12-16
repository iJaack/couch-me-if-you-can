import gzip
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import catalogue
from mobile import Companion, store


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "catalogue.db"
        self.aliases = self.root / "title.akas.tsv.gz"
        with gzip.open(self.root / "title.basics.tsv.gz", "wt") as file:
            file.write("tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres\n")
            for number, (kind, title, year, adult) in enumerate([
                ("movie", "Dune", 1984, 0), ("movie", "Dune", 2021, 0),
                ("tvMiniSeries", "Dune", 2000, 0), ("tvEpisode", "Dune", 1999, 0),
                ("movie", "Hidden", 2000, 1), ("movie", "Blade Runner 2049", 2017, 0),
                ("tvSeries", "A+B", 2018, 0)
            ], 1):
                file.write(f"tt{number:07d}\t{kind}\t{title}\t{title}\t{adult}\t{year}\t-\t126\tDrama\n")
        with gzip.open(self.aliases, "wt") as file:
            file.write("titleId\tordering\ttitle\tregion\tlanguage\ttypes\tattributes\tisOriginalTitle\n")
            file.write("tt0000002\t1\tDüna\tDE\tde\t-\t-\t0\n")
        self.assertEqual(catalogue.build(self.root, self.db), 5)
        store(self.root / "lan-cache.json", {"token":"fixture"})
        self.api = Mock()
        self.api.Unavailable = RuntimeError
        self.get = self.api.reader.return_value
        self.get.return_value = ([], {"page": "1", "pages":"0"})
        self.provider = catalogue.Trakt(self.root,self.api)
        self.server = Companion(self.root, self.db, self.provider)
        self.server.call = lambda _: dict(up={},items={"m-9":{"status":"Ready"}})
        self.server.items = lambda: {"m-9":dict(name="Dune",kind="movie",imdb="tt0000002",trakt=9,year=2021)}

    def find(self, query, kind="all", page=1):
        return catalogue.search(self.db,query,kind,page)

    def test_title_year_localized_id_and_kind(self):
        self.assertEqual(self.find("duna")[0][0]["year"],2021)
        self.assertEqual(self.find("TT0000001")[0][0]["year"],1984)
        self.assertEqual(self.find("Dune (1984)")[0],self.find("1984")[0])
        self.assertEqual(self.find("Blade Runner 2049")[0][0]["year"],2017)
        self.assertEqual(self.find("A+B")[0][0]["year"],2018)
        self.assertTrue(self.find("Dune","show")[0][0]["miniseries"])
        self.assertEqual(len(self.find("Dune","movie")[0]),2)
        for query in ("Hidden", "1999", "tt0000009", '":*'):
            self.assertEqual(self.find(query),([],False))

    def test_distinct_pages_and_atomic_failed_refresh(self):
        with patch.object(catalogue,"PAGE_SIZE",2):
            first,more = self.find("Dune")
            second,done = self.find("Dune",page=2)
            self.assertTrue(more)
            self.assertFalse(done)
            self.assertEqual(len({t["imdb"] for t in first+second}),3)
        self.aliases.write_bytes(b"bad")
        with self.assertRaises(OSError):
            catalogue.build(self.root,self.db)
        self.assertEqual(len(self.find("Dune")[0]),3)

    def test_two_sources_remakes_duplicates_and_playback(self):
        row = dict(type="movie",movie=dict(title="Dune",ids=dict(trakt=9,imdb="tt0000002"),year=2021))
        self.get.return_value = ([row,row,{"type":"person"}],dict(pages="2",page="1"))
        result = self.server.search_page("Dune","all",1,"all")
        self.assertEqual(result["next"], "trakt")
        self.assertFalse(result["missing"])
        self.assertEqual(len(result["titles"]),3)
        self.assertEqual([(t["id"],t["year"]) for t in result["titles"] if t["status"]=="Ready"],[("m-9",2021)])
        self.assertIn("/search/movie,show?",self.get.call_args.args[0])
        self.get.return_value = ([],dict(page="2",pages="2"))
        self.assertIsNone(self.server.search_page("Dune","all",2,"trakt")["next"])
        self.assertIn("page=2",self.get.call_args.args[0])
        self.api.reader.assert_called_with(pagination=True)

    def test_partial_sources_and_personal_recommendations(self):
        self.get.side_effect = RuntimeError()
        result = self.server.search_page("Dune","movie",1,"all")
        self.assertEqual(result["missing"],["trakt"])
        self.assertEqual(len(result["titles"]),2)
        self.db.unlink()
        with self.assertRaises(OSError):
            self.server.search_page("Dune","movie",1,"all")
        self.get.side_effect = None
        self.assertEqual(self.server.search_page("A+B","movie",1,"all")["missing"],["imdb"])
        self.assertEqual(parse_qs(urlsplit(self.get.call_args.args[0]).query)["query"],["A+B"])
        self.get.return_value = ([dict(title="Other",ids=dict(trakt=9,imdb="tt0000001"))],{})
        result = self.server.recommendations("movie")
        self.assertTrue(self.get.call_args.args[0].startswith("/recommendations/movies?"))
        self.assertEqual(result[0]["status"],"Unavailable")
        self.assertEqual(self.provider.search("tt0000001","show",1)[0],[])
        self.assertIn("/search/imdb/tt0000001?",self.get.call_args.args[0])

    def test_only_seeded_rows(self):
        groups = [dict(seed="",cards=[dict(name="Calendar")]),dict(seed="Empty",cards=[])]
        groups.extend(dict(seed=f"Seed {i}",cards=[dict(name=f"Choice {i}"),dict(name="Dune")]) for i in range(13))
        store(self.root/"daily.json",dict(collections=groups))
        result = self.server.library()
        self.assertEqual(len(result["recommendations"]),10)
        self.assertEqual(len(result["discover"]),11)
        self.assertNotIn("Calendar",[t["name"] for t in result["discover"]])
        self.assertFalse(any(t["status"]=="Ready" for t in result["discover"]))
