"""Build the offline lookup from the two MIT sources pinned in its license notice.

Usage: python scripts/build_tag_translations.py upstream/tag.sqlite community/tags
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src/danbooru_multi_search/data"
sys.path.insert(0, str(ROOT / "src"))
from danbooru_multi_search.danbooru.tag_types import chinese_translation


def build(upstream: Path, community: Path, destination: Path) -> None:
    rows: dict[str, tuple[str, int, int]] = {}
    with closing(sqlite3.connect(upstream.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        for name, zh, category, count in source.execute(
            "SELECT name, cn_name, category, post_count FROM tags WHERE post_count > 0"
        ):
            if translation := chinese_translation(name, zh or ""):
                rows[name] = (translation, category, count)

    for filename in ("general", "artist", "character", "copyright", "meta"):
        with (community / f"{filename}.csv").open(encoding="utf-8-sig", newline="") as file:
            for record in csv.DictReader(file):
                name, zh = record["tag"], record["zh"].strip()
                count = int(record["count"] or 0)
                if count > 0 and (translation := chinese_translation(name, zh)):
                    rows[name] = (translation, int(record["category"]), count)

    catalog = json.loads((DATA / "official_tags.json").read_text(encoding="utf8"))
    official = {tag["name"]: tag for tag in catalog["tags"]}
    reviewed = json.loads((DATA / "tag_translations.reviewed.json").read_text(encoding="utf8"))
    for name, zh in reviewed.items():
        tag = official[name]
        if not zh or chinese_translation(name, zh) != zh:
            raise ValueError(f"Untranslated reviewed entry: {name}")
        rows[name] = (zh, tag["category"], tag["post_count"])

    with TemporaryDirectory(dir=destination.parent) as tmp:
        database = Path(tmp) / "tags.sqlite3"
        with closing(sqlite3.connect(database)) as output, output:
            output.execute(
                "CREATE TABLE translations (name TEXT PRIMARY KEY, zh TEXT NOT NULL, "
                "category INTEGER NOT NULL, popularity INTEGER NOT NULL) WITHOUT ROWID"
            )
            output.executemany(
                "INSERT INTO translations VALUES (?, ?, ?, ?)",
                ((name, *rows[name]) for name in sorted(rows)),
            )
            output.execute("CREATE INDEX translations_zh ON translations(zh)")
        database.replace(destination)
    print(f"{len(rows):,} translations, {destination.stat().st_size:,} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("community", type=Path)
    parser.add_argument("--output", type=Path, default=DATA / "tag_translations.sqlite3")
    args = parser.parse_args()
    build(args.upstream, args.community, args.output)
