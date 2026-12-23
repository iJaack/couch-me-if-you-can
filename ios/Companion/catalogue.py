"""Personal, local-only movie and series index. No IMDb data ships with the app.

Information courtesy of IMDb (https://www.imdb.com). Used with permission.
Build from the official title.basics.tsv.gz and title.akas.tsv.gz files.
"""
import argparse
import contextlib
import fcntl
import gzip
import http.client
import itertools
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unicodedata
from urllib.parse import urlencode

TYPES = {"movie":"movie", "tvMovie":"movie", "short":"movie", "tvShort":"movie",
         "tvSpecial":"movie", "video":"movie", "tvSeries":"show", "tvMiniSeries":"show"}
IMDB = re.compile(r"tt[0-9]{7,10}", re.I)
PAGE_SIZE = 25


def parse_query(query):
    if IMDB.fullmatch(query):
        return query.lower(), None
    match = re.fullmatch(r"(.+\S|\S)\s+\(?(18[89]\d|19\d\d|20\d\d|21\d\d)\)?", query)
    return (match[1], int(match[2])) if match else (query, None)


def rows(path, header):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        if source.readline().rstrip().split("\t") != header.split():
            raise ValueError(f"Unexpected columns in {path.name}")
        for line in source:
            yield line.rstrip("\r\n").split("\t")


def words(value):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def build(folder, target):
    """Replace the live file only after both gzip streams and the index are complete."""
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        path = Path(temp)/"catalogue.db"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.executescript("""
                PRAGMA journal_mode=OFF;
                PRAGMA synchronous=OFF;
                PRAGMA cache_size=-98304;
                CREATE TABLE titles(id INTEGER PRIMARY KEY, title TEXT, type TEXT, year INTEGER,
                                    runtime INTEGER, primary_name TEXT, mini INTEGER);
                CREATE TABLE labels(id INTEGER PRIMARY KEY, names TEXT);
                CREATE VIRTUAL TABLE idx USING fts5(names, content='', tokenize='unicode61 remove_diacritics 2');
            """)
            basics = rows(folder/"title.basics.tsv.gz",
                          "tconst titleType primaryTitle originalTitle isAdult startYear endYear runtimeMinutes genres")
            count = 0
            for row in basics:
                if len(row) != 9 or row[1] not in TYPES or row[4] != "0" or not IMDB.fullmatch(row[0]):
                    continue
                identity = int(row[0][2:])
                name = words(row[2])
                original = words(row[3])
                db.execute("INSERT INTO titles VALUES(?,?,?,?,?,?,?)",
                           (identity, row[2], TYPES[row[1]], int(row[5]) if row[5].isdigit() else None,
                            int(row[7]) if row[7].isdigit() else None, name, row[1]=="tvMiniSeries"))
                db.execute("INSERT INTO labels VALUES(?,?)",
                           (identity, name if original == name else name+" "+original))
                count += 1
            if not count:
                raise ValueError("No movie or series titles")
            db.commit()
            print(f"{count:,} movies and series", flush=True)
            aliases = rows(folder/"title.akas.tsv.gz",
                           "titleId ordering title region language types attributes isOriginalTitle")
            # A temporary table handles gaps and out-of-order alias groups without keeping
            # millions of titles or translated names in RAM.
            found_alias = False
            for code, group in itertools.groupby(aliases, key=lambda row:row[0]):
                if not IMDB.fullmatch(code):
                    continue
                identity = int(code[2:])
                if not db.execute("SELECT 1 FROM labels WHERE id=?", (identity,)).fetchone():
                    continue
                names = {words(row[2]) for row in group if len(row) == 8 and row[2] != r"\N"}
                if names:
                    found_alias = True
                    db.execute("UPDATE labels SET names=names||' '||? WHERE id=?",
                               (" ".join(sorted(names)), identity))
            if not found_alias:
                raise ValueError("No matching alternative titles")
            db.execute("INSERT INTO idx(rowid,names) SELECT id,names FROM labels")
            db.execute("INSERT INTO idx(idx) VALUES('integrity-check')")
            db.execute("DROP TABLE labels")
            db.execute("CREATE INDEX release ON titles(year, type)")
            db.execute("CREATE INDEX canonical ON titles(primary_name)")
            db.commit()
        os.replace(path, target)
    return count


def search(path, query, kind, page):
    """Return one deterministic page, keeping remakes distinct by IMDb tconst."""
    name, year = parse_query(query)
    normalized = words(name)
    clauses, args = [], []
    source = "titles t"
    order = "t.id"
    if IMDB.fullmatch(name):
        clauses.append("t.id=?")
        args.append(int(name[2:]))
    elif re.fullmatch(r"(?:18[89]|19\d|20\d|21\d)\d", name) and not year:
        clauses.append("(t.year=? OR t.primary_name=?)")
        args.extend([int(name),name])
        order = "(t.primary_name=?) DESC, (t.runtime>=60) DESC, t.id"
    elif normalized:
        source = "idx JOIN titles t ON t.id=idx.rowid"
        clauses.append("idx MATCH ?")
        args.append(" ".join('"'+term+'"*' for term in normalized.split()))
        order = "(t.primary_name=?) DESC, (t.runtime>=60) DESC, t.year DESC, t.id"
    else:
        clauses.append("t.title=?")
        args.append(name)
    if kind != "all":
        clauses.append("t.type=?")
        args.append(kind)
    if year:
        # A trailing number can be a year or part of the name (Blade Runner 2049).
        clauses.append("(t.year=? OR t.primary_name=?)")
        args.extend([year, words(query)])
    if "?" in order:
        args.append(normalized)
    sql = f"""SELECT t.id,t.title,t.type,t.year,t.runtime,t.mini FROM {source}
              WHERE {' AND '.join(clauses)} ORDER BY {order} LIMIT ? OFFSET ?"""
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        records = db.execute(sql, (*args,PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return [dict(imdb=f"tt{identity:07d}", name=title, type=media, year=release, runtime=runtime,
                 miniseries=bool(mini))
            for identity,title,media,release,runtime,mini in records[:PAGE_SIZE]], len(records)>PAGE_SIZE


class Trakt:
    """Use the installed daily reader and its normal cross-process refresh lock."""

    def __init__(self, base, api, *, alexa=False):
        self.alexa = alexa
        self.base, self.api = base, api

    def fetch(self, path, params):
        try:
            with (self.base / "job.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                get = self.api.reader(pagination=True,alexa=True) if self.alexa else self.api.reader(pagination=True)
            rows, headers = get(path + "?" + urlencode(params))
        except (self.api.Unavailable, http.client.HTTPException, KeyError) as error:
            raise OSError("Trakt unavailable") from error
        if not isinstance(rows, list):
            raise ValueError("Invalid catalogue response")
        return rows, headers

    @staticmethod
    def title(item, kind):
        if not isinstance(item, dict):
            return None
        ids = item.get("ids") if isinstance(item.get("ids"),dict) else {}
        trakt = ids.get("trakt")
        title = item.get("title")
        if type(trakt) is not int or trakt <= 0 or not isinstance(title, str) or not title.strip():
            return None
        images = item.get("images")
        paths = images.get("poster") or [] if isinstance(images,dict) else []
        pattern = rf"media\.trakt\.tv/{kind}s/\d+/(?:medium|thumb)/poster\.webp"
        poster = next(("https://" + p for p in paths if isinstance(p,str) and re.fullmatch(pattern,p)),None)
        imdb = str(ids.get("imdb"))
        return dict(name=title, type=kind, trakt=trakt, year=item.get("year"),
                    runtime=item.get("runtime"), rating=item.get("rating"), summary=item.get("overview"), poster=poster,
                    imdb=imdb.lower() if IMDB.fullmatch(imdb) else None)

    def search(self, query, kind, page):
        name, year = parse_query(query)
        types = "movie,show" if kind == "all" else kind
        params = dict(page=page, limit=PAGE_SIZE, extended="full,images")
        lookup = IMDB.fullmatch(name)
        if lookup:
            path = "/search/imdb/" + name
            params["type"] = types
        else:
            path = "/search/" + types
            params["query"] = name
            if year:
                params["years"] = year
        rows, headers = self.fetch(path, params)
        results = []
        for row in rows:
            media = row.get("type") if isinstance(row, dict) else None
            if media in ("movie", "show") and kind in ("all", media):
                item = self.title(row.get(media), media)
                if item and (not lookup or item["imdb"] == name):
                    results.append(item)
        if headers.get("page") and int(headers["page"]) != page:
            raise ValueError("Unexpected Trakt page")
        more = int(headers["pages"]) > page if headers.get("pages") else len(rows) == PAGE_SIZE
        return results, bool(rows and more and not lookup)

    def recommendations(self, kind):
        rows, _ = self.fetch("/recommendations/"+kind+"s",
                             dict(limit=20, extended="full,images", ignore_watchlisted="true"))
        return [title for row in rows if (title := self.title(row,kind))]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--target", type=Path, default=Path(__file__).with_name("catalogue.db"))
    options = parser.parse_args()
    os.umask(0o077)
    build(options.folder, options.target)
