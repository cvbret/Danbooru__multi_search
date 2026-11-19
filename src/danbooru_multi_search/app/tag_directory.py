"""Read official Danbooru tag pages and verify local translation matches by name."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from PySide6.QtCore import QObject, Signal

from danbooru_multi_search.app.tag_suggestions import TagSuggestionService
from danbooru_multi_search.danbooru.tags import CATALOG_PAGE_SIZE, RatingTagPage, TagCatalogRequest
from danbooru_multi_search.danbooru.tag_types import TagSuggestion, merge_tag_aliases


class TagDirectory(QObject):
    changed = Signal()
    statusChanged = Signal()

    def __init__(
        self, lookup: TagSuggestionService, snapshot: Mapping[str, TagSuggestion], parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.lookup = lookup
        self._snapshot = snapshot
        self.records: dict[str, TagSuggestion] = {}
        self.received = False
        self.visible = False
        self._category: int | None = 0
        self._term = ""
        self._site_page: int | None = 1
        self._dictionary_offset: int | None = None
        self._request: TagCatalogRequest | None = None
        self._next_offset: int | None = None
        self.rating_records: dict[str, dict[str, TagSuggestion]] = {"general": {}, "adult": {}}
        self._rating_pages = {"general": 1, "adult": 1}
        self._rating_cursors: dict[str, int | None] = {"general": None, "adult": None}
        lookup.catalogPageReceived.connect(self._accept)
        lookup.viewChanged.connect(self.statusChanged)
        lookup.remoteStateChanged.connect(self.statusChanged)
        lookup.noticeTextChanged.connect(self.statusChanged)

    @property
    def can_load_more(self) -> bool:
        return (
            self.visible and self._request is None and not self.lookup.closed and self._category is not None
            and (self._site_page is not None or self._dictionary_offset is not None)
        )

    @property
    def busy(self) -> bool:
        return self.visible and (self.lookup.debounce_pending or self.lookup.remote_busy)

    @property
    def error(self) -> str:
        return self.lookup.notice_text if self._request is not None and self.visible else ""

    @property
    def use_snapshot(self) -> bool:
        return not self.received or (not self.records and bool(self.error or self.busy))

    def reset(self, category: int | None, term: str) -> None:
        self._request = None
        generation = self.lookup.invalidate_request()
        if not self.lookup.is_current_request(generation):
            return
        self._category, self._term = category, term.strip()
        self.records.clear()
        self.received = False
        self._site_page = 1
        self._dictionary_offset = 0 if self._term and not self._term.isascii() else None
        self.more()
        self.changed.emit()

    def show(self) -> None:
        if self.visible:
            return
        self.visible = True
        if self._request is not None:
            self._dispatch(self._request)
        elif not self.received:
            self.more()

    def hide(self) -> None:
        self.visible = False
        self.lookup.invalidate_request()
        self.statusChanged.emit()

    def more(self) -> None:
        if not self.can_load_more:
            return
        if self._site_page is not None:
            self._dispatch(TagCatalogRequest(self._category, self._site_page, self._term))
        else:
            self._translated_names()

    def retry(self) -> None:
        if self.visible and self.error and not self.busy:
            self._dispatch(self._request)

    def can_extend_rating(self, scope: str) -> bool:
        return (self.visible and not self.lookup.closed and self._request is None
                and 1 <= self._rating_pages.get(scope, 0) <= 1000)

    def extend_rating(self, scope: str) -> None:
        if self.can_extend_rating(scope):
            self._dispatch(TagCatalogRequest(0, self._rating_pages[scope], rating_scope=scope,
                                             before_id=self._rating_cursors[scope]))

    def _dispatch(self, request: TagCatalogRequest) -> None:
        generation = self.lookup.invalidate_request()
        if not self.visible or not self.lookup.is_current_request(generation):
            return
        self._request = request
        self.lookup.browse(request, generation=generation)

    def _translated_names(self) -> None:
        if self._dictionary_offset is None:
            return
        original = (self._term,) if (
            self._dictionary_offset == 0 and "," not in self._term
            and not any(ch.isspace() for ch in self._term) and len(self._term) <= 255
        ) else ()
        count = CATALOG_PAGE_SIZE - len(original)
        hits = self.lookup.translation_store.search_translations(
            self._term, limit=count + 1, offset=self._dictionary_offset, category=self._category,
        )
        self._next_offset = self._dictionary_offset + count if len(hits) > count else None
        names = tuple(dict.fromkeys((*original, *(hit.name for hit in hits[:count] if "," not in hit.name))))
        if names:
            self._dispatch(TagCatalogRequest(self._category, 1, self._term, names))
        else:
            self._dictionary_offset = self._next_offset

    def _accept(self, generation: int, request: TagCatalogRequest, records: tuple[TagSuggestion, ...] | RatingTagPage) -> None:
        if not self.visible or request is not self._request or not self.lookup.is_current_request(generation):
            return
        self._request = None
        if isinstance(records, RatingTagPage):
            scope = request.rating_scope
            known = self.lookup.translation_store.catalog.by_names(tag.name for tag in records.tags)
            earlier = self.rating_records[scope]
            additions = {tag.name: known.get(tag.name, tag) for tag in records.tags if tag.name not in earlier}
            self.rating_records[scope] = additions | earlier
            cursor = records.next_before_id
            more = cursor is not None and (request.before_id is None or cursor < request.before_id)
            self._rating_pages[scope] = request.page + 1 if more else 0
            self._rating_cursors[scope] = cursor
            self.changed.emit()
            self.statusChanged.emit()
            return
        self.received = True
        for item in records:
            if item.category == request.category and (not request.names or item.name in request.names):
                cached = self._snapshot.get(item.name)
                if cached is not None and cached.category == item.category and cached.other_names:
                    item = replace(item, other_names=merge_tag_aliases(item.other_names, cached.other_names))
                self.records[item.name] = item
        if self._term and not self._term.isascii():
            # Two official searches contribute here: related aliases and exact
            # canonical names matched through the Chinese dictionary.
            ordered = sorted(self.records.values(), key=lambda item: (-(item.post_count or 0), item.name))
            self.records = {item.name: item for item in ordered}
        if request.names:
            self._dictionary_offset = self._next_offset
        else:
            self._site_page = request.page + 1 if len(records) >= CATALOG_PAGE_SIZE and request.page < 1000 else None
            self._translated_names()
        self.changed.emit()
        self.statusChanged.emit()
