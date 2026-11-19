"""Indexed reads from the packaged Danbooru tag export and rated post samples."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3

from .tag_types import TagSuggestion
from .tag_search_index import indexed_names


DATA_DIRECTORY = Path(__file__).resolve().parents[1] / "data"
CATALOG_PATH = DATA_DIRECTORY / "official_tag_catalog.sqlite3"
DICTIONARY_PATH = DATA_DIRECTORY / "tag_translations.sqlite3"


def _uri(path: Path) -> str:
    return path.as_uri() + "?mode=ro&immutable=1"


class OfficialTagCatalog:
    """Read one popularity-ordered slice without loading the catalogue into memory."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else CATALOG_PATH
        self.available = self.path.is_file()

    @lru_cache(maxsize=48)
    def page(
        self, category: int | None, scope: str, term: str, offset: int, limit: int,
        extra_names: tuple[str, ...] = (),
    ) -> tuple[TagSuggestion, ...]:
        if not self.available or limit <= 0:
            return ()
        term = term.strip().casefold().replace(" ", "_")
        args = {"category": category, "scope": scope, "term": term, "end": term + "\U0010ffff",
                "limit": limit, "offset": offset}
        filters = ["t.category = :category"] if category is not None else ["t.category IN (0,1,3,4)"]
        source = "tags AS t"
        with closing(sqlite3.connect(_uri(self.path), uri=True)) as db:
            if term:
                candidates = ["SELECT name FROM tags WHERE name >= :term AND name < :end"]
                if not term.isascii():
                    db.execute("ATTACH DATABASE ? AS dictionary", (_uri(DICTIONARY_PATH),))
                    candidates.append("SELECT name FROM dictionary.translations WHERE zh >= :term AND zh < :end")
                if extra_names:
                    args["extras"] = json.dumps(extra_names)
                    candidates.append("SELECT value FROM json_each(:extras)")
                source = "(" + " UNION ".join(candidates) + ") AS hits CROSS JOIN tags AS t"
                filters.append("t.name = hits.name")
            if scope in {"general", "adult"}:
                if not term:
                    source = "rating_tags AS r CROSS JOIN tags AS t"
                    filters.extend(("r.scope = :scope", "t.name = r.name"))
                else:
                    filters.append("EXISTS (SELECT 1 FROM rating_tags r WHERE r.scope=:scope AND r.name=t.name)")
            rows = db.execute(
                f"SELECT t.name,t.category,t.post_count FROM {source} WHERE "
                + " AND ".join(filters) + " ORDER BY t.post_count DESC,t.name LIMIT :limit OFFSET :offset", args,
            )
            return tuple(TagSuggestion(name, category=code, post_count=count) for name, code, count in rows)

    def by_names(self, names: Iterable[str]) -> dict[str, TagSuggestion]:
        keys = tuple(dict.fromkeys(names))
        if not keys or not self.available:
            return {}
        with closing(sqlite3.connect(_uri(self.path), uri=True)) as db:
            rows = db.execute("SELECT name, category, post_count FROM tags WHERE name IN (SELECT value FROM json_each(?))",
                              (json.dumps(keys),))
            return {name: TagSuggestion(name, category=code, post_count=count) for name, code, count in rows}

    @lru_cache(maxsize=64)
    def similar_names(self, term: str, limit: int) -> tuple[str, ...]:
        """Match indexed spellings plus original names from the entire official database."""
        if not self.available or not term:
            return ()
        with closing(sqlite3.connect(_uri(self.path), uri=True)) as db:
            names = dict.fromkeys(indexed_names(db, term, limit * 4))
            args = (term, term + "\U0010ffff", limit * 4)
            names.update((name, None) for (name,) in db.execute(
                "SELECT name FROM tags WHERE name >= ? AND name < ? ORDER BY name LIMIT ?", args))
            if not term.isascii():
                db.execute("ATTACH DATABASE ? AS dictionary", (_uri(DICTIONARY_PATH),))
                names.update((name, None) for (name,) in db.execute(
                    "SELECT name FROM dictionary.translations WHERE zh >= ? AND zh < ? ORDER BY zh,name LIMIT ?", args))
            return tuple(names)
