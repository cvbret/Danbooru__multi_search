"""User-supplied and bundled Chinese translations, keyed by original tag name."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from functools import lru_cache
from itertools import islice
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from danbooru_multi_search.danbooru.tag_index import TagIndexSnapshot
from danbooru_multi_search.danbooru.tag_types import DEFAULT_TAG_SUGGESTION_LIMIT, TagSuggestion


_DICTIONARY = Path(__file__).resolve().parents[1] / "data" / "tag_translations.sqlite3"


def _read_dictionary() -> sqlite3.Connection:
    return sqlite3.connect(_DICTIONARY.as_uri() + "?mode=ro&immutable=1", uri=True)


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
