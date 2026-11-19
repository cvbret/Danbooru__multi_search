"""User-supplied and bundled Chinese translations, keyed by original tag name."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from functools import lru_cache
from itertools import islice

from PySide6.QtCore import QObject, Signal

from danbooru_multi_search.danbooru.official_catalog import DICTIONARY_PATH, OfficialTagCatalog
from danbooru_multi_search.danbooru.tag_search_index import search_spelling, suggestion_rank
from danbooru_multi_search.danbooru.tag_index import TagIndexSnapshot
from danbooru_multi_search.danbooru.tag_types import DEFAULT_TAG_SUGGESTION_LIMIT, TagSuggestion


def _read_dictionary() -> sqlite3.Connection:
    return sqlite3.connect(DICTIONARY_PATH.as_uri() + "?mode=ro&immutable=1", uri=True)


@lru_cache(maxsize=8192)
def _bundled_names(name: str) -> tuple[str, ...]:
    with closing(_read_dictionary()) as db:
        row = db.execute("SELECT zh FROM translations WHERE name=?", (name,)).fetchone()
    return (row[0],) if row else ()


class TagTranslationStore(QObject):
    """Publish atomic immutable index replacements to interested controllers."""

    snapshotChanged = Signal()

    def __init__(
        self,
        initial_snapshot: TagIndexSnapshot | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._snapshot = initial_snapshot or TagIndexSnapshot.empty()
        self.catalog = OfficialTagCatalog()

    @property
    def snapshot(self) -> TagIndexSnapshot:
        return self._snapshot

    def chinese_names(self, tag_name: str) -> tuple[str, ...]:
        if not isinstance(tag_name, str) or not tag_name:
            return ()
        name = tag_name.casefold()
        record = self._snapshot.records_by_name.get(name)
        return record.chinese_names if record and record.chinese_names else _bundled_names(name)

    def search_translations(
        self,
        term: str,
        limit: int = DEFAULT_TAG_SUGGESTION_LIMIT,
        category: int | None = None,
        offset: int = 0,
    ) -> tuple[TagSuggestion, ...]:
        """Find names to verify on Danbooru, preferring user translations."""
        term = term.strip()
        if not term or limit <= 0 or offset < 0:
            return ()
        snapshot = self._snapshot
        local = snapshot.search_chinese(term, category=category, limit=offset + limit)
        result = list(local[offset:])
        if len(result) == limit:
            return tuple(result)
        args = {"term": term, "end": term + "\U0010ffff", "category": category}
        category_filter = "" if category is None else " AND category=:category"
        with closing(_read_dictionary()) as db:
            rows = db.execute(
                "SELECT name, zh, category FROM translations WHERE zh>=:term AND zh<:end"
                + category_filter + " ORDER BY (zh=:term) DESC, popularity DESC, name",
                args,
            )
            available = (
                TagSuggestion(name, (zh,), category=code) for name, zh, code in rows
                if not ((custom := snapshot.records_by_name.get(name)) and custom.chinese_names)
            )
            skip = max(0, offset - len(local))
            result.extend(islice(available, skip, skip + limit - len(result)))
        return tuple(result)

    def replace_snapshot(self, snapshot: TagIndexSnapshot) -> None:
        if not isinstance(snapshot, TagIndexSnapshot):
            raise TypeError("snapshot must be a TagIndexSnapshot")
        self._snapshot = snapshot
        self.snapshotChanged.emit()

    def similar_tags(
        self, text: str, snapshot: Mapping[str, TagSuggestion], *, limit: int = 12,
    ) -> tuple[TagSuggestion, ...]:
        """Return actual official tags ordered by exact, prefix, and substring matches."""
        term = search_spelling(text)
        if not term or len(term) > 128 or limit <= 0:
            return ()
        try:
            if self.catalog.available:
                names = list(self.catalog.similar_names(term, limit))
                if not term.isascii():
                    # An imported label is eligible only for an official tag.
                    user = self._snapshot
                    indices = user.chinese_exact.get(term, ())[:limit * 4]
                    names.extend(user.records[index].name for index in indices)
                    postings = [user.chinese_character_index.get(ch, ()) for ch in set(term)]
                    for index in islice(min(postings, key=len), limit * 16):
                        if any(term in search_spelling(zh) for zh in user.records[index].chinese_names):
                            names.append(user.records[index].name)
                records = self.catalog.by_names(names)
            else:
                records = snapshot
            ranked = []
            for name, record in records.items():
                translated = self.chinese_names(name)
                aliases = snapshot[name].other_names if name in snapshot else record.other_names
                rank = suggestion_rank(term, (name, *translated, *aliases))
                if rank < 3:
                    row = TagSuggestion(name, translated, record.post_count, record.category, aliases)
                    ranked.append((rank, -(record.post_count or 0), name, row))
            ranked.sort(key=lambda entry: entry[:3])
            return tuple(entry[3] for entry in ranked[:limit])
        except sqlite3.Error as exc:
            raise ValueError("标签词典或官方目录读取失败。") from exc
