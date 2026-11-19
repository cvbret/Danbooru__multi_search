"""Danbooru tag models, strict parsing, and cancellable API requests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any, Callable

from PySide6.QtCore import QObject, QUrl, QUrlQuery, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from danbooru_multi_search.danbooru.http_diagnostics import read_reply_diagnostics
from danbooru_multi_search.danbooru.client import (
    DEFAULT_TIMEOUT_MS,
    USER_AGENT,
    RequestErrorKind,
)
from danbooru_multi_search.danbooru.tag_syntax import (
    normalize_tag_fragment,
    normalize_tag_name,
)
from danbooru_multi_search.danbooru.tag_types import (
    DEFAULT_TAG_SUGGESTION_LIMIT,
    MAX_TAG_RESPONSE_BYTES,
    TagSuggestion,
    merge_tag_aliases,
)
from danbooru_multi_search.tasks import TaskAttemptResult


class TagErrorKind:
    INVALID_REQUEST = RequestErrorKind.INVALID_REQUEST
    HTTP = RequestErrorKind.HTTP
    TIMEOUT = RequestErrorKind.TIMEOUT
    NETWORK = RequestErrorKind.NETWORK
    INVALID_RESPONSE = RequestErrorKind.INVALID_RESPONSE
    RESPONSE_TOO_LARGE = "response_too_large"


class TagParseError(ValueError):
    """Raised when a tag response cannot form strict suggestion models."""


CATALOG_PAGE_SIZE = 24


@dataclass(frozen=True, slots=True)
class TagCatalogRequest:
    category: int
    page: int
    term: str = ""
    names: tuple[str, ...] = ()
    rating_scope: str = ""
    before_id: int | None = None


@dataclass(frozen=True, slots=True)
class RatingTagPage:
    tags: tuple[TagSuggestion, ...]
    next_before_id: int | None


_RATINGS = {"general": "g", "adult": "e"}
_POST_TAG_FIELDS = {"tag_string_general": 0, "tag_string_artist": 1, "tag_string_character": 4, "tag_string_copyright": 3}


def build_tags_request(
    base_url: str,
    fragment: str,
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    category: int | None = None,
) -> QNetworkRequest:
    """Build the fixed M1-002 ``tags.json`` prefix query."""

    if timeout_ms <= 0 or isinstance(timeout_ms, bool):
        raise ValueError("timeout_ms must be greater than zero")
    normalized_fragment = normalize_tag_fragment(fragment)
    return _tag_request(base_url, normalized_fragment, category, 1, DEFAULT_TAG_SUGGESTION_LIMIT, timeout_ms)


def build_catalog_request(base_url: str, catalog: TagCatalogRequest, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> QNetworkRequest:
    """Request tag metadata from one bounded, popularity-ordered Danbooru page."""
    if type(catalog.page) is not int or not 1 <= catalog.page <= 1000:
        raise ValueError("标签分类或页码无效。")
    if catalog.rating_scope:
        if catalog.rating_scope not in _RATINGS or (catalog.before_id is not None and
                (type(catalog.before_id) is not int or catalog.before_id <= 0)):
            raise ValueError("分级作品标签的范围或页码无效。")
        query = QUrlQuery()
        query.addQueryItem("only", ",".join(("id", "rating", *_POST_TAG_FIELDS)))
        query.addQueryItem("tags", "rating:" + _RATINGS[catalog.rating_scope])
        query.addQueryItem("limit", str(CATALOG_PAGE_SIZE))
        if catalog.before_id is not None:
            query.addQueryItem("page", f"b{catalog.before_id}")
        return _metadata_request(base_url, "posts", query, timeout_ms)
    if catalog.category not in {0, 1, 3, 4}:
        raise ValueError("标签分类无效。")
    if len(catalog.names) > CATALOG_PAGE_SIZE or any("," in name for name in catalog.names):
        raise ValueError("标签名称核对范围无效。")
    term = catalog.term.strip()
    if term and term.isascii() and not catalog.names:
        if "*" in term or any(not char.isprintable() for char in term):
            raise ValueError("请输入标签名称，不需要通配符。")
        term = term.casefold().replace(" ", "_")
    return _tag_request(base_url, term, catalog.category, catalog.page, CATALOG_PAGE_SIZE, timeout_ms, catalog=catalog)


def _tag_request(
    base_url: str, fragment: str, category: int | None, page: int, limit: int, timeout_ms: int,
    *, catalog: TagCatalogRequest | None = None,
) -> QNetworkRequest:
    query = QUrlQuery()
    if catalog is not None:
        query.addQueryItem("only", "name,category,post_count,wiki_page[other_names],artist[other_names]")
    if catalog is not None and catalog.names:
        query.addQueryItem("search[name_normalize]", ",".join(catalog.names))
    elif fragment and not fragment.isascii():
        association = "artist" if category == 1 else "wiki_page"
        query.addQueryItem(f"search[{association}][other_names_include_any]", fragment)
    elif fragment:
        query.addQueryItem("search[name_matches]", f"{fragment}*")
    if category is not None:
        if type(category) is not int or category not in {0, 1, 3, 4, 5}:
            raise ValueError("标签分类无效。")
        query.addQueryItem("search[category]", str(category))
    query.addQueryItem("search[hide_empty]", "true")
    query.addQueryItem("search[is_deprecated]", "false")
    query.addQueryItem("search[order]", "count")
    query.addQueryItem("page", str(page))
    query.addQueryItem("limit", str(limit))
    return _metadata_request(base_url, "tags", query, timeout_ms)


def _metadata_request(base_url: str, resource: str, query: QUrlQuery, timeout_ms: int) -> QNetworkRequest:
    endpoint = QUrl(f"{base_url.rstrip('/')}/{resource}.json")
    if not endpoint.isValid() or endpoint.scheme() not in {"http", "https"} or not endpoint.host():
        raise ValueError("Danbooru base URL must be a valid HTTP or HTTPS URL.")
    # Rails decodes a literal '+' in the query string as a space.
    endpoint.setQuery(query.toString(QUrl.ComponentFormattingOption.FullyEncoded).replace("+", "%2B"))

    request = QNetworkRequest(endpoint)
    request.setRawHeader(b"User-Agent", USER_AGENT.encode("ascii"))
    request.setRawHeader(b"Accept", b"application/json")
    request.setAttribute(QNetworkRequest.Attribute.Http2AllowedAttribute, False)
    request.setTransferTimeout(timeout_ms)
    return request


def parse_tags_response(payload: bytes, *, catalog: bool = False) -> tuple[TagSuggestion, ...]:
    """Strictly parse the fields used from a Danbooru tag response."""

    raw = _response_array(payload)
    if catalog and len(raw) > CATALOG_PAGE_SIZE:
        raise TagParseError("Danbooru 返回的标签数量超过本页上限。")

    suggestions: list[TagSuggestion] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise TagParseError(f"Tag at index {index} must be a JSON object.")
        suggestions.append(_parse_tag(item, index, catalog=catalog))
    return tuple(suggestions)


def _response_array(payload: bytes) -> list:
    try:
        raw = json.loads(payload, parse_constant=_reject_json_constant)
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        RecursionError,
        ValueError,
    ) as exc:
        raise TagParseError("Danbooru tag response is not valid JSON.") from exc

    if not isinstance(raw, list):
        raise TagParseError("Danbooru tag response root must be a JSON array.")
    return raw


def _rating_page(payload: bytes, scope: str) -> RatingTagPage:
    posts = _response_array(payload)
    if len(posts) > CATALOG_PAGE_SIZE:
        raise TagParseError("分级作品标签超过本页请求数量。")
    tags = {}
    ids = []
    for post in posts:
        if not isinstance(post, dict) or type(post.get("id")) is not int or post["id"] <= 0:
            raise TagParseError("分级作品标签缺少有效的作品编号。")
        ids.append(post["id"])
        if post.get("rating") != _RATINGS[scope]:
            continue
        for field, category in _POST_TAG_FIELDS.items():
            names = post.get(field, "")
            if not isinstance(names, str):
                raise TagParseError("分级作品标签格式无效。")
            for name in names.split():
                if name.isprintable():
                    tags[name] = TagSuggestion(name, category=category)
    return RatingTagPage(tuple(tags.values()), min(ids) if len(posts) == CATALOG_PAGE_SIZE else None)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-standard JSON constant is not allowed: {value}")


def _parse_tag(raw: Mapping[str, Any], index: int, *, catalog: bool) -> TagSuggestion:
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise TagParseError(
            f"Tag at index {index} field 'name' must be a non-empty string."
        )
    try:
        normalized_name = name if catalog else normalize_tag_name(name)
        if catalog and any(char.isspace() or not char.isprintable() for char in name):
            raise ValueError("Invalid tag name.")
    except ValueError as exc:
        raise TagParseError(
            f"Tag at index {index} field 'name' is invalid: {exc}"
        ) from exc

    post_count = raw.get("post_count")
    if post_count is not None and (
        not isinstance(post_count, int)
        or isinstance(post_count, bool)
        or post_count < 0
    ):
        raise TagParseError(
            f"Tag at index {index} field 'post_count' must be a non-negative "
            "integer or null."
        )

    category = raw.get("category")
    if category is not None and (
        not isinstance(category, int) or isinstance(category, bool)
    ):
        raise TagParseError(
            f"Tag at index {index} field 'category' must be an integer or null."
        )

    aliases = []
    if catalog:
        for key in ("artist", "wiki_page"):
            related = raw.get(key)
            if related is None:
                continue
            if not isinstance(related, dict) or not isinstance(related.get("other_names", []), list):
                raise TagParseError(f"Tag at index {index} has invalid other_names.")
            aliases.extend(alias.strip() for alias in related.get("other_names", []) if isinstance(alias, str) and alias.strip())
    return TagSuggestion(
        name=normalized_name,
        post_count=post_count,
        category=category,
        other_names=merge_tag_aliases(aliases),
    )


class QtTagsRequestAttempt(QObject):
    """Read one bounded tag response and convert it to a queue result."""

    def __init__(
        self,
        manager: QNetworkAccessManager,
        request: QNetworkRequest,
        completion: Callable[[TaskAttemptResult], None],
        parent: QObject,
        *,
        maximum_bytes: int = MAX_TAG_RESPONSE_BYTES,
        catalog: bool = False,
        rating_scope: str = "",
    ) -> None:
        super().__init__(parent)
        if maximum_bytes <= 0 or isinstance(maximum_bytes, bool):
            raise ValueError("maximum_bytes must be greater than zero")
        self._completion: Callable[[TaskAttemptResult], None] | None = completion
        self._maximum_bytes = maximum_bytes
        self._catalog = catalog
        self._rating_scope = rating_scope
        self._payload = bytearray()
        self._reply: QNetworkReply | None = manager.get(request)
        self._finishing = False
        self._reply.metaDataChanged.connect(self._metadata_changed)
        self._reply.readyRead.connect(self._ready_read)
        self._reply.finished.connect(self._finished)
        self._metadata_changed()

    def abort(self) -> None:
        self._completion = None
        reply = self._reply
        self._reply = None
        self._payload.clear()
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self.deleteLater()

    @Slot()
    def _metadata_changed(self) -> None:
        reply = self._reply
        if reply is None or self._completion is None:
            return
        raw_length = bytes(reply.rawHeader("Content-Length")).strip()
        if not raw_length:
            return
        try:
            content_length = int(raw_length)
        except ValueError:
            return
        if content_length > self._maximum_bytes:
            self._force_failure(
                TaskAttemptResult.failure(
                    "Danbooru tag response exceeds the configured size limit.",
                    error_code=TagErrorKind.RESPONSE_TOO_LARGE,
                )
            )

    @Slot()
    def _ready_read(self) -> None:
        reply = self._reply
        if reply is None or self._completion is None:
            return
        chunk = bytes(reply.readAll())
        if not chunk:
            return
        if len(self._payload) + len(chunk) > self._maximum_bytes:
            self._force_failure(
                TaskAttemptResult.failure(
                    "Danbooru tag response exceeds the configured size limit.",
                    error_code=TagErrorKind.RESPONSE_TOO_LARGE,
                )
            )
            return
        self._payload.extend(chunk)

    def _force_failure(self, result: TaskAttemptResult) -> None:
        if self._completion is None:
            return
        reply = self._reply
        self._reply = None
        self._finishing = True
        self._complete(result)
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self.deleteLater()

    @Slot()
    def _finished(self) -> None:
        if self._finishing:
            return
        reply = self._reply
        if reply is None:
            return
        self._ready_read()
        if self._completion is None or self._reply is None:
            return

        self._finishing = True
        self._reply = None
        diagnostics = read_reply_diagnostics(reply)
        http_status = diagnostics.http_status
        reply.deleteLater()

        if diagnostics.failure_kind == "http":
            result = TaskAttemptResult.failure(
                f"Danbooru 标签请求返回 HTTP {http_status}。",
                error_code=TagErrorKind.HTTP,
                http_status=http_status,
                retry_after=diagnostics.retry_after,
                retryable=diagnostics.retryable_get,
            )
        elif diagnostics.failure_kind is not None:
            if diagnostics.failure_kind == "timeout":
                error_code = TagErrorKind.TIMEOUT
                message = "Danbooru 标签请求超时。"
            else:
                error_code = TagErrorKind.NETWORK
                message = f"Danbooru 标签网络错误：{diagnostics.network_error_text}"
            result = TaskAttemptResult.failure(
                message,
                error_code=error_code,
                http_status=http_status,
                retryable=diagnostics.retryable_get,
            )
        else:
            try:
                suggestions = (_rating_page(bytes(self._payload), self._rating_scope) if self._rating_scope else
                               parse_tags_response(bytes(self._payload), catalog=self._catalog))
            except TagParseError as exc:
                result = TaskAttemptResult.failure(
                    str(exc),
                    error_code=TagErrorKind.INVALID_RESPONSE,
                    http_status=http_status,
                )
            else:
                result = TaskAttemptResult.success(
                    suggestions,
                    http_status=http_status,
                )

        self._complete(result)
        self.deleteLater()

    def _complete(self, result: TaskAttemptResult) -> None:
        completion = self._completion
        self._completion = None
        self._payload.clear()
        if completion is not None:
            completion(result)
