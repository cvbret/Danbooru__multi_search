"""Build the offline directory from bounded, text-only Danbooru API responses.

Use --fetch to fill a local cache first. The tag ID ceiling fixes the scope of
the snapshot. Ratings come from the tags actually present on sampled posts.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
import gzip
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from danbooru_multi_search.danbooru.tag_search_index import build_suggestion_index


SITE = "https://danbooru.donmai.us"
DATA = Path(__file__).resolve().parents[1] / "src" / "danbooru_multi_search" / "data"
CATEGORIES = ("general", "character", "copyright", "artist")
TAG_FIELDS = "id,name,category,post_count"
POST_FIELDS = "id,rating," + ",".join(f"tag_string_{kind}" for kind in CATEGORIES)


def read_page(path: Path, endpoint: str, params: dict, fetch: bool) -> list[dict]:
    compressed = path.suffix == ".gz"
    if path.exists():
        data = path.read_bytes()
        return json.loads(gzip.decompress(data) if compressed else data)
    if not fetch:
        raise ValueError(f"Missing official API response {path}. Use --fetch to retrieve it.")
    url = SITE + f"/{endpoint}.json?" + urlencode(params)
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "DanbooruMultiSearch/0.1"})
    with urlopen(request, timeout=30) as response:
        data = response.read()
    rows = json.loads(data)
    if not isinstance(rows, list):
        raise ValueError(f"Invalid list from {url}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(data) if compressed else data)
    sleep(0.3)
    return rows


def read_tags(cache: Path, last_id: int, fetch: bool):
    for start in range(1, last_id + 1, 50000):
        end = min(start + 49999, last_id)
        cursor = start - 1
        while cursor < end:
            params = {"page": f"a{cursor}", "search[id]": f"{start}..{end}", "search[hide_empty]": "true",
                      "search[is_deprecated]": "false", "only": TAG_FIELDS, "limit": 1000}
            rows = read_page(cache / "tag-id-pages" / f"{start}-{cursor}.json.gz", "tags", params, fetch)
            ids = {row["id"] for row in rows}
            if len(rows) > 1000 or len(ids) != len(rows) or any(i <= cursor or i > end for i in ids):
                raise ValueError(f"Invalid tag IDs after {cursor}")
            for row in rows:
                if not row["name"] or row["post_count"] <= 0:
                    raise ValueError(f"Invalid tag record {row['id']}")
                yield row["name"], row["id"], row["category"], row["post_count"]
            if len(rows) < 1000:
                break
            cursor = max(ids)


def add_ratings(db: sqlite3.Connection, cache: Path, pages: int, fetch: bool) -> None:
    for rating, scope in (("g", "general"), ("e", "adult")):
        names, posts = set(), set()
        for page in range(1, pages + 1):
            params = {"tags": f"rating:{rating}", "page": page, "limit": 200, "only": POST_FIELDS}
            rows = read_page(cache / "directory" / f"rated-{rating}-{page}.json", "posts", params, fetch)
            for row in rows:
                if row["rating"] != rating:
                    raise ValueError(f"Unexpected rating on post {row['id']}")
                posts.add(row["id"])
                for category in CATEGORIES:
                    names.update(row["tag_string_" + category].split())
        db.executemany("INSERT INTO rating_tags SELECT ?,name FROM tags WHERE name=?",
                       ((scope, name) for name in sorted(names)))
        db.execute("INSERT INTO source VALUES(?,?)", ("sample_posts_" + rating, str(len(posts))))


def build(cache: Path, output: Path, last_id: int, pages: int, snapshot_date: str, fetch: bool) -> None:
    if last_id < 1 or not 1 <= pages <= 100:
        raise ValueError("Use a positive last tag ID and between 1 and 100 sample pages per rating.")
    with TemporaryDirectory(dir=output.parent) as work:
        database = Path(work) / "catalog.sqlite3"
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE tags(name TEXT PRIMARY KEY, id INTEGER NOT NULL, category INTEGER NOT NULL, "
                       "post_count INTEGER NOT NULL) WITHOUT ROWID")
            db.execute("CREATE TABLE rating_tags(scope TEXT, name TEXT, PRIMARY KEY(scope,name)) WITHOUT ROWID")
            db.execute("CREATE TABLE source(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID")
            db.executemany("INSERT INTO tags VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET id=excluded.id, "
                           "category=excluded.category, post_count=excluded.post_count", read_tags(cache, last_id, fetch))
            db.execute("CREATE INDEX tags_by_category_count ON tags(category,post_count DESC,name)")
            add_ratings(db, cache, pages, fetch)
            db.executemany("INSERT INTO source VALUES(?,?)", [
                ("directory_url", SITE + "/tags.json"), ("samples_url", SITE + "/posts.json"),
                ("retrieved", snapshot_date), ("highest_requested_id", str(last_id))])
            build_suggestion_index(db)
            db.commit()
            db.execute("VACUUM")
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Invalid catalogue database")
        database.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--last-id", type=int, required=True)
    parser.add_argument("--sample-pages", type=int, default=10)
    parser.add_argument("--snapshot-date", default=date.today().isoformat())
    parser.add_argument("--output", type=Path, default=DATA / "official_tag_catalog.sqlite3")
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    build(args.cache, args.output, args.last_id, args.sample_pages, args.snapshot_date, args.fetch)
