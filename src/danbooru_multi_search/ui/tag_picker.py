"""QML-facing tag browser, selection and shared favorite actions."""

from __future__ import annotations

from itertools import islice
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Property, QTimer, Signal, Slot

from danbooru_multi_search.app.tag_suggestions import TagSuggestionService
from danbooru_multi_search.app.tag_directory import TagDirectory
from danbooru_multi_search.core.favorites import FavoriteError, FavoriteTagCategory
from danbooru_multi_search.danbooru.query_language import QueryParseError, format_tag_name, parse_query_expression
from danbooru_multi_search.danbooru.query_planning import QueryPlanError, build_standard_query_plan
from danbooru_multi_search.danbooru.official_tags import load_official_tags, official_tag_names_for_rating
from danbooru_multi_search.danbooru.tag_catalog import (
    CATEGORY_CODES, CATEGORY_NAMES, browse_tags, gallery_tags, selection_expression, selection_groups,
)
from danbooru_multi_search.danbooru.tag_types import TagSuggestion, format_tag_label, merge_tag_aliases
from danbooru_multi_search.storage.favorites import FavoriteRepository
from danbooru_multi_search.ui.favorites import FavoriteController
from danbooru_multi_search.ui.gallery import DanbooruPostListModel

if TYPE_CHECKING:
    from danbooru_multi_search.ui.query_state import M2QueryBridgeController


_PAGE_SIZE = 24


class TagPickerController(QObject):
    changed = Signal()
    pagingChanged = Signal()
    suggestionsChanged = Signal()
    selectionChanged = Signal()
    noticeChanged = Signal()
    rawQueryChanged = Signal()

    def __init__(
        self, repository: FavoriteRepository, favorites: FavoriteController, gallery: DanbooruPostListModel,
        lookup: TagSuggestionService, parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._repository, self._favorites, self._gallery, self._lookup = repository, favorites, gallery, lookup
        self._store = lookup.translation_store
        self._translation_revision = 0
        self._store.snapshotChanged.connect(self._translations_changed)
        self._category, self._term, self._notice = "general", "", ""
        self._limit, self._more_local_rows, self._closed = _PAGE_SIZE, False, False
        self._scope = "all"
        self._showing_snapshot = True
        self._snapshot = {item.name: item for item in load_official_tags()}
        self._directory = TagDirectory(lookup, self._snapshot, self)
        self._catalog = self._store.catalog
        self._suggestion_text = ""
        self._suggestions: tuple[TagSuggestion, ...] = ()
        self._suggestion_error = ""
        self._suggestion_timer = QTimer(self)
        self._suggestion_timer.setSingleShot(True)
        self._suggestion_timer.setInterval(120)
        self._suggestion_timer.timeout.connect(self._load_suggestions)
        self._catalog_rows: dict[str, TagSuggestion] = {}
        self._catalog_offset = 0
        self._catalog_end = False
        self._catalog_extras: tuple[str, ...] | None = None
        self._selected: dict[str, TagSuggestion] = {}
        self._groups: dict[str, str] = {}
        self._query: M2QueryBridgeController | None = None
        self._draft: tuple[str, bool] | None = None
        self._simple = True
        self._pending: dict[str, str] | None = None
        self._raw_query_text = ""
        self._raw_query_notice = ""
        self._raw_query_tags: tuple[str, ...] = ()
        self._raw_query_expression: str | None = None
        self._raw_query_revision = 0
        self._saved: dict[str, TagSuggestion] = {}
        self._visible: dict[str, TagSuggestion] = {}
        self._gallery_tags = gallery_tags(gallery.posts)
        self._saved_error = ""
        self._reload_favorites()
        favorites.collectionChanged.connect(self._reload_favorites)
        gallery.revisionChanged.connect(self._gallery_changed)
        self._store.snapshotChanged.connect(self._refresh)
        self._directory.changed.connect(self._refresh)
        self._directory.statusChanged.connect(self._lookup_status)

    def bindQuery(self, query: M2QueryBridgeController) -> None:
        """Follow every change to the shared query draft, including history restores."""
        if self._query is not None:
            self._query.draftChanged.disconnect(self._sync_draft)
        self._query = query
        self._draft = None
        query.draftChanged.connect(self._sync_draft)
        self._sync_draft()

    def _sync_draft(self) -> None:
        if self._closed or self._query is None:
            return
        text = self._query.advancedText
        draft = (text, self._query.visualEditingEnabled)
        if self._raw_query_expression == text and self._query.loaded_history_definition is None:
            groups = self._pending if self._pending is not None else self._groups
        elif self._pending is not None and text == selection_expression(self._pending):
            groups = self._pending
        elif draft == self._draft and self._query.loaded_history_definition is None:
            return
        else:
            if self._raw_query_expression is not None or self._raw_query_text or self._raw_query_notice:
                self._raw_query_expression = None
                self._raw_query_tags = ()
                self._raw_query_text = self._raw_query_notice = ""
                self._raw_query_revision += 1
                self.rawQueryChanged.emit()
                if self._closed or self._query.advancedText != text or self._raw_query_expression is not None:
                    return
            groups = selection_groups(self._query.canonicalExpression) if draft[1] else ({} if not text else None)
        self._draft = draft
        self._show_groups(groups)

    def _show_groups(self, groups: dict[str, str] | None) -> None:
        simple = groups is not None
        proposed = groups or {}
        if self._simple == simple and tuple(self._groups.items()) == tuple(proposed.items()):
            return
        self._simple = simple
        self._selected = {
            name: (self._visible.get(name) or self._selected.get(name) or self._store.snapshot.records_by_name.get(name)
                   or self._saved.get(name) or self._gallery_tags.get(name) or self._snapshot.get(name) or TagSuggestion(name))
            for name in proposed
        }
        self._groups = proposed
        self._publish_selection()

    def _apply_groups(self, groups: dict[str, str]) -> bool:
        if self._raw_query_expression is not None:
            return self._apply_raw_query(groups, self._raw_query_tags, self._raw_query_text)
        if self._query is None:
            self._show_groups(groups)
            return True
        expression = selection_expression(groups)
        if self._simple and self._query.advancedText == expression and (expression or not self._query.canonicalExpression):
            self._show_groups(groups)
            return True
        self._pending = groups
        try:
            if expression:
                self._query.applyAdvancedText(expression)
            else:
                self._query.clearDraftExpression()
        finally:
            self._pending = None
        return self._query.advancedText == expression and self._groups == groups and self._simple

    @Property(str, notify=rawQueryChanged)
    def rawQueryText(self) -> str:
        return self._raw_query_text

    @Property(str, notify=rawQueryChanged)
    def rawQueryNotice(self) -> str:
        return self._raw_query_notice

    @Slot(str)
    def setRawQueryText(self, text: str) -> None:
        if self._closed or text == self._raw_query_text:
            return
        if not text.strip() and self._raw_query_expression is not None:
            self._apply_raw_query(dict(self._groups), (), text)
            return
        self._raw_query_text, self._raw_query_notice = text, ""
        self._raw_query_revision += 1
        self.rawQueryChanged.emit()

    def _raw_query_error(self, message: str) -> bool:
        self._raw_query_notice = message
        self.rawQueryChanged.emit()
        return False

    @Slot(str, result=bool)
    def searchRawQuery(self, text: str) -> bool:
        """Search the user's actual terms; suggestions never rewrite this input."""
        query = self._query
        if self._closed or query is None or query.closing:
            return False
        original_operation = query.currentOperationId
        revision = self._raw_query_revision
        needs_update = self._raw_query_text != text
        self.setRawQueryText(text)
        if (self._closed or self._query is not query or self._raw_query_text != text
                or needs_update and self._raw_query_revision != revision + 1):
            return False
        if not self._simple:
            return self._raw_query_error("已保留当前高级条件，请使用高级查询按钮执行，或明确清空后搜索原词。")
        names = tuple(dict.fromkeys(text.split()))
        if not names and (not self._groups or set(self._groups.values()) == {"exclude"}):
            return self._raw_query_error("请输入搜索词或选择标签。")
        if not self._apply_raw_query(dict(self._groups), names, text):
            return False
        if self._closed or query.closing or query.currentOperationId != original_operation:
            return False
        return query.executeStandard()

    def _apply_raw_query(self, groups: dict[str, str], names: tuple[str, ...], text: str) -> bool:
        query = self._query
        if self._closed or query is None or query.closing:
            return False
        try:
            parts = [format_tag_name(name) for name in names if groups.get(name) != "all"]
            selected = selection_expression(groups)
            if not names and groups and set(groups.values()) == {"exclude"}:
                selected = ""
            if selected:
                parts.insert(0, f"({selected})")
            expression = parse_query_expression(" AND ".join(parts)).normalized_text if parts else ""
            if expression:
                build_standard_query_plan(parse_query_expression(expression), post_counts={})
        except ValueError as exc:
            return self._raw_query_error(str(exc))
        self._raw_query_revision += 1
        revision = self._raw_query_revision
        self._raw_query_expression = expression
        self._raw_query_tags, self._raw_query_text = names, text
        self._raw_query_notice = ""
        self._pending = groups
        try:
            accepted = query.applyAdvancedText(expression) if expression else query.clearDraftExpression()
        finally:
            if self._pending is groups:
                self._pending = None
        if self._closed or self._query is not query or revision != self._raw_query_revision:
            return False
        if not accepted or query.advancedText != expression or self._groups != groups:
            return self._raw_query_error(query.errorText or "查询条件已经改变，请重新搜索。")
        self.rawQueryChanged.emit()
        return not self._closed and self._query is query and revision == self._raw_query_revision

    def _reload_favorites(self) -> None:
        if self._closed:
            return
        try:
            self._saved = {
                name: TagSuggestion(name, category=CATEGORY_CODES[category.value])
                for name, category in self._repository.list_tag_names()
            }
            self._saved_error = ""
        except (FavoriteError, ValueError) as exc:
            self._saved_error = f"标签收藏读取失败：{exc}"
        self._refresh()
        self.noticeChanged.emit()

    def _gallery_changed(self) -> None:
        if not self._closed:
            self._gallery_tags = gallery_tags(self._gallery.posts)
            self._refresh()

    def _refresh(self) -> None:
        if self._closed:
            return
        self._showing_snapshot = self._directory.use_snapshot
        official = self._snapshot if self._showing_snapshot else self._directory.records
        rating = self._scope != "all"
        if self._category != "favorites" and self._catalog.available:
            self._load_catalog_rows()
            live = self._directory.rating_records[self._scope] if rating else self._directory.records
            official = dict(live)
            official.update((name, row) for name, row in self._catalog_rows.items() if name not in live)
        elif rating:
            names = official_tag_names_for_rating(self._scope)
            cached = {n: row for n, row in self._snapshot.items() if n in names}
            official = {**self._directory.rating_records[self._scope], **cached}
        records = browse_tags("rating" if rating else self._category, self._term, self._saved, official,
                              self._store.chinese_names)
        page = tuple(islice(records, self._limit + 1))
        self._more_local_rows = len(page) > self._limit
        self._visible = {item.name: item for item in page[:self._limit]}
        self.changed.emit()
        self.pagingChanged.emit()

    def _load_catalog_rows(self) -> None:
        """Fetch only additional indexed pages needed for the current selection."""
        category = CATEGORY_CODES[self._category] if self._scope == "all" else None
        term = self._term.strip().casefold()
        if self._catalog_extras is None:
            extras = [row.name for row in self._snapshot.values() if term and
                      any(term in alias.casefold() for alias in row.other_names)]
            if term and not term.isascii():
                custom = self._store.snapshot
                extras.extend(row.name for row in custom.search_chinese(term, category=category, limit=len(custom.records)))
            self._catalog_extras = tuple(dict.fromkeys(extras))
        while not self._catalog_end and len(self._catalog_rows) <= self._limit:
            rows = self._catalog.page(category, self._scope, term, self._catalog_offset, _PAGE_SIZE,
                                      self._catalog_extras)
            self._catalog_offset += len(rows)
            self._catalog_end = len(rows) < _PAGE_SIZE
            page = {}
            for row in rows:
                cached = self._snapshot.get(row.name)
                if cached and cached.category == row.category and cached.other_names:
                    row = replace(row, other_names=cached.other_names)
                page[row.name] = row
            if term:
                # Imported names override the bundled dictionary. A dictionary
                # hit may no longer match the label the user will actually see.
                matching = browse_tags("rating" if self._scope != "all" else self._category,
                                       term, {}, page, self._store.chinese_names)
                page = {row.name: row for row in matching}
            self._catalog_rows.update(page)

    def _reset_catalog_rows(self) -> None:
        self._catalog_rows.clear()
        self._catalog_offset = 0
        self._catalog_end = False
        self._catalog_extras = None

    def _lookup_status(self) -> None:
        if self._directory.use_snapshot != self._showing_snapshot:
            self._refresh()
        else:
            self.pagingChanged.emit()
        self.noticeChanged.emit()

    def _row(self, item: TagSuggestion) -> dict:
        chinese = self._store.chinese_names(item.name) or item.chinese_names
        if self._category == "favorites" and item.name in self._saved:
            origin = "favorite"
        elif item.name in self._directory.records or item.name in self._directory.rating_records.get(self._scope, {}):
            origin = "site"
        elif item.name in self._catalog_rows or item.name in self._snapshot:
            origin = "snapshot"
        elif item.name in self._gallery_tags:
            origin = "gallery"
        elif item.name in self._saved:
            origin = "favorite"
        else:
            origin = "local"
        official = self._directory.records.get(item.name) or self._catalog_rows.get(item.name) or self._snapshot.get(item.name)
        aliases = merge_tag_aliases(official.other_names if official else item.other_names)
        return {
            "key": item.name, "name": item.name, "chinese": "、".join(chinese),
            "otherNames": list(aliases),
            "postCount": official.post_count if official else item.post_count, "source": origin,
            "displayText": format_tag_label(item.name, chinese),
            "aliasDisplayText": "、".join(
                alias if alias in chinese else format_tag_label(alias, chinese) for alias in aliases
            ),
            "category": CATEGORY_NAMES.get(item.category, ""), "favorite": item.name in self._saved,
            "selected": item.name in self._groups, "group": self._groups.get(item.name, ""),
        }

    @Property("QVariantList", notify=changed)
    def rows(self) -> list[dict]:
        return [self._row(item) for item in self._visible.values()]

    @Property("QVariantList", notify=changed)
    def selectedRows(self) -> list[dict]:
        return [self._row(item) for item in self._selected.values()]

    translationChanged = Signal()

    def _translations_changed(self) -> None:
        self._reset_catalog_rows()
        if self._suggestion_text.strip() and not self._closed:
            self._suggestions = ()
            self.suggestionsChanged.emit()
            self._suggestion_timer.start()
        self._translation_revision += 1
        self.translationChanged.emit()

    @Property(str, notify=suggestionsChanged)
    def suggestionText(self) -> str:
        return self._suggestion_text

    @Property(str, notify=suggestionsChanged)
    def suggestionError(self) -> str:
        return self._suggestion_error

    @Property("QVariantList", notify=suggestionsChanged)
    def suggestionRows(self) -> list[dict]:
        return [{
            "key": row.name, "name": row.name, "displayText": format_tag_label(row.name, row.chinese_names),
            "chinese": "、".join(row.chinese_names), "otherNames": list(row.other_names),
            "category": CATEGORY_NAMES.get(row.category, ""), "categoryText": row.category_text,
        } for row in self._suggestions]

    @Slot(str)
    def setSuggestionText(self, text: str) -> None:
        if self._closed or text == self._suggestion_text:
            return
        self._suggestion_text = text
        self._suggestions, self._suggestion_error = (), ""
        self._suggestion_timer.stop()
        if text.strip():
            self._suggestion_timer.start()
        self.suggestionsChanged.emit()

    @Slot()
    def stopSuggestions(self) -> None:
        self.setSuggestionText("")

    @Slot()
    def _load_suggestions(self) -> None:
        if self._closed or not self._suggestion_text.strip():
            return
        try:
            self._suggestions = self._store.similar_tags(self._suggestion_text, self._snapshot)
        except (ValueError, OSError) as exc:
            self._suggestions, self._suggestion_error = (), str(exc)
        self.suggestionsChanged.emit()

    @Property(int, notify=translationChanged)
    def translationRevision(self) -> int:
        return self._translation_revision

    @Slot(str, result=str)
    def displayName(self, name: str) -> str:
        return format_tag_label(name, self._store.chinese_names(name))

    @Property(str, notify=selectionChanged)
    def expression(self) -> str:
        return selection_expression(self._groups)

    @Property(bool, notify=selectionChanged)
    def simpleEditable(self) -> bool:
        return self._simple

    @Property(str, notify=changed)
    def category(self) -> str:
        return self._category

    @Property(str, notify=changed)
    def searchText(self) -> str:
        return self._term

    @Property(bool, notify=pagingChanged)
    def hasMore(self) -> bool:
        return self._more_local_rows or self._directory.can_load_more

    @Property(str, notify=noticeChanged)
    def noticeText(self) -> str:
        return self._notice or self._saved_error or self._directory.error

    @Property(bool, notify=noticeChanged)
    def lookupBusy(self) -> bool:
        return self._directory.busy

    @Property(bool, notify=noticeChanged)
    def canRetryLookup(self) -> bool:
        return bool(self._directory.error and not self.lookupBusy)

    @Slot()
    def retryLookup(self) -> None:
        if not self._closed:
            self._directory.retry()

    @Property(str, notify=changed)
    def scope(self) -> str:
        return self._scope

    @Slot(str)
    def setScope(self, scope: str) -> None:
        if not self._closed and self._category == "general" and scope != self._scope and scope in {"all", "general", "adult"}:
            self._scope = scope
            self._search()

    @Property(str, notify=changed)
    def section(self) -> str:
        return "all_ages" if self._scope == "general" else "adult" if self._scope == "adult" else self._category

    @Slot(str)
    def setSection(self, section: str) -> None:
        if self._closed or section == self.section:
            return
        if section in {"all_ages", "adult"}:
            self._category, self._scope = "general", "general" if section == "all_ages" else "adult"
        elif section in CATEGORY_CODES or section == "favorites":
            self._category, self._scope = section, "all"
        else:
            return
        self._search()

    @Property(bool, notify=pagingChanged)
    def canExtendRating(self) -> bool:
        return self._directory.can_extend_rating(self._scope)

    @Slot()
    def extendRating(self) -> None:
        if not self._closed:
            self._directory.extend_rating(self._scope)

    @Property(str, notify=changed)
    def sourceText(self) -> str:
        if self._category == "favorites":
            return "本机收藏的标签"
        if self._scope != "all":
            return "这些标签出现在 Danbooru 对应分级的作品中"
        if self._catalog.available:
            return "Danbooru 官方标签目录及站点更新"
        if not self._showing_snapshot:
            return "Danbooru 实时标签目录"
        return "Danbooru 标签快照"

    def _search(self) -> None:
        self._reset_catalog_rows()
        self._limit, self._notice = _PAGE_SIZE, ""
        self._directory.reset(CATEGORY_CODES.get(self._category) if self._scope == "all" else None, self._term)
        self.noticeChanged.emit()

    @Slot(str)
    def setCategory(self, value: str) -> None:
        if value in CATEGORY_CODES or value == "favorites":
            self.setSection(value)

    @Slot(str)
    def setSearchText(self, text: str) -> None:
        if not self._closed and text != self._term:
            self._term = text
            self._search()

    @Slot()
    def showMore(self) -> None:
        if self._closed or not self.hasMore:
            return
        self._limit += _PAGE_SIZE
        if not self._more_local_rows:
            self._directory.more()
        self._refresh()

    @Slot(str, str, result=bool)
    def toggleTag(self, name: str, group: str) -> bool:
        item = self._visible.get(name) or self._selected.get(name)
        if self._closed or not self._simple or item is None or group not in {"all", "any", "exclude"}:
            return False
        if self._groups.get(name) == group:
            return self.removeTag(name)
        proposed = self._groups | {name: group}
        try:
            build_standard_query_plan(parse_query_expression(selection_expression(proposed)), post_counts={})
        except (QueryParseError, QueryPlanError) as exc:
            if exc.code != "pure_negative_expression":
                self._notice = str(exc)
                self.noticeChanged.emit()
                return False
        return self._apply_groups(proposed)

    @Slot(str, result=bool)
    def removeTag(self, name: str) -> bool:
        if self._closed or not self._simple or name not in self._groups:
            return False
        return self._apply_groups({key: value for key, value in self._groups.items() if key != name})

    @Slot(result=bool)
    def clearSelection(self) -> bool:
        if self._closed or not self._simple or not self._groups:
            return False
        return self._apply_groups({})

    @Slot(result=bool)
    def resetToPicker(self) -> bool:
        """Explicitly replace a handwritten expression that the picker cannot represent."""
        return not self._closed and not self._simple and self._apply_groups({})

    def _publish_selection(self) -> None:
        self._notice = ("请再选择一个包含的标签。" if self._groups and set(self._groups.values()) == {"exclude"} else "")
        self.changed.emit()
        self.selectionChanged.emit()
        self.noticeChanged.emit()

    @Slot(str, bool, result=bool)
    def setFavorite(self, name: str, desired: bool) -> bool:
        item = self._visible.get(name) or self._selected.get(name)
        if self._closed or not item or item.category not in CATEGORY_NAMES:
            return False
        if self._saved_error:
            self._reload_favorites()
            if self._saved_error:
                return False
        saved = self._favorites.set_tag(
            name, FavoriteTagCategory(CATEGORY_NAMES[item.category]), desired,
            guard=lambda: not self._closed,
        )
        self._notice = "" if saved else self._favorites.noticeText
        self.noticeChanged.emit()
        return saved

    @Slot()
    def stopLookup(self) -> None:
        self._directory.hide()

    @Slot()
    def resumeLookup(self) -> None:
        if not self._closed:
            self._directory.show()

    def shutdown(self) -> None:
        self.stopSuggestions()
        self._closed = True
        self._lookup.shutdown()
