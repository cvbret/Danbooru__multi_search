"""Build and query a bounded substring index for the offline official directory."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
import sqlite3
from unicodedata import normalize

from .official_tags import load_official_tags


def search_spelling(text: str) -> str:
    return "_".join(normalize("NFKC", text).strip().casefold().split())


def _token(prefix: str, chars: str) -> str:
    return prefix + chars.encode("utf8").hex()


def _substrings(text: str) -> set[str]:
    if len(text) == 1:
        return {_token("u", text)}
    return {_token("b", text[i:i+2]) for i in range(len(text) - 1)}


def _tokens(text: str) -> str:
    tokens = _substrings(text) | {_token("u", ch) for ch in text}
    tokens.update(_token("p", text[:length]) for length in (1, 2))
    return " ".join(sorted(tokens))


def build_suggestion_index(db: sqlite3.Connection) -> None:
    """Index frequent spellings. The full tag primary key still serves exact and prefix lookups."""
    from .official_catalog import DICTIONARY_PATH

    db.execute("CREATE TABLE tag_search_labels(id INTEGER PRIMARY KEY, name TEXT NOT NULL, label TEXT NOT NULL)")
    db.execute("CREATE VIRTUAL TABLE tag_search_grams USING fts5(tokens,content='',detail=none,columnsize=0,tokenize='ascii')")
    aliases = {record.name: record.other_names for record in load_official_tags()}
    popular = {}
    for category in (0, 1, 3, 4):
        popular.update(db.execute("SELECT name,post_count FROM tags WHERE category=? ORDER BY post_count DESC,name LIMIT 6000",
                                  (category,)))
    for name in aliases:
        if name not in popular:
            row = db.execute("SELECT post_count FROM tags WHERE name=?", (name,)).fetchone()
            if row:
                popular[name] = row[0]
    with closing(sqlite3.connect(DICTIONARY_PATH.as_uri() + "?mode=ro&immutable=1", uri=True)) as dictionary:
        # Include translated tags beyond the per-category leaders, with a fixed
        # upper bound even when the packaged catalogue contains millions of tags.
        for (name,) in dictionary.execute("SELECT name FROM translations ORDER BY popularity DESC,name LIMIT 16000"):
            if name not in popular:
                row = db.execute("SELECT post_count FROM tags WHERE name=?", (name,)).fetchone()
                if row:
                    popular[name] = row[0]
        identifier = 0
        for name in sorted(popular, key=lambda key: (-popular[key], key)):
            row = dictionary.execute("SELECT zh FROM translations WHERE name=?", (name,)).fetchone()
            spellings = (name, *(row or ()), *aliases.get(name, ()))
            for label in dict.fromkeys(map(search_spelling, spellings)):
                if label:
                    identifier += 1
                    db.execute("INSERT INTO tag_search_labels VALUES(?,?,?)", (identifier, name, label))
                    db.execute("INSERT INTO tag_search_grams(rowid,tokens) VALUES(?,?)", (identifier, _tokens(label)))
    db.execute("CREATE INDEX tag_search_exact ON tag_search_labels(label,id)")
    db.execute("INSERT INTO tag_search_grams(tag_search_grams) VALUES('optimize')")


def indexed_names(db: sqlite3.Connection, term: str, limit: int) -> tuple[str, ...]:
    """Read exact, leading, then internal matches. Returned labels must contain the original term."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='tag_search_grams'").fetchone():
        return ()
    names = {}
    exact = db.execute("SELECT name FROM tag_search_labels WHERE label=? ORDER BY id", (term,))
    for (name,) in exact:
        names[name] = None
        if len(names) == limit:
            return tuple(names)
    tokens = " AND ".join(sorted(_substrings(term)))
    for prefix in (True, False):
        match = _token("p", term[:2]) + " AND " + tokens if prefix else tokens
        predicate = "substr(l.label,1,length(?))=?" if prefix else "instr(l.label,?)>0"
        args = (match, term, term) if prefix else (match, term)
        rows = db.execute(
            "SELECT l.name FROM tag_search_grams AS g CROSS JOIN tag_search_labels AS l ON l.id=g.rowid "
            "WHERE tag_search_grams MATCH ? AND " + predicate + " ORDER BY g.rowid", args,
        )
        for (name,) in rows:
            names[name] = None
            if len(names) == limit:
                return tuple(names)
    return tuple(names)


def suggestion_rank(term: str, spellings: Iterable[str]) -> int:
    rank = 3
    for spelling in spellings:
        label = search_spelling(spelling)
        if term == label:
            return 0
        if label.startswith(term):
            rank = 1
        elif term in label:
            rank = min(rank, 2)
    return rank
