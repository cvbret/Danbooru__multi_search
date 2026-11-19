"""Immutable tag suggestion values shared by parsing, indexes and views."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace


DEFAULT_TAG_SUGGESTION_LIMIT = 20
MAX_TAG_RESPONSE_BYTES = 1024 * 1024

_CATEGORY_LABELS = {
    0: "普通标签",
    1: "画师",
    3: "作品系列",
    4: "角色",
    5: "元数据",
}

_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f]")
_KANA_OR_HANGUL = re.compile(r"[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\uff66-\uff9f\uac00-\ud7a3]")


def chinese_translation(name: str, value: str) -> str:
    """Keep the Chinese label and discard any appended Japanese reading."""
    value = value.strip()
    core = re.split(r"[（(]", value, maxsplit=1)[0].strip()
    if not _HAN.search(core) or _KANA_OR_HANGUL.search(core):
        return ""
    if _KANA_OR_HANGUL.search(value):
        value = core
    if not value.isprintable() or value.casefold() == name.casefold():
        return ""
    return "" if value in {"未翻译", "待翻译", "暂无中文名", "暂无中文译名"} else value


def format_tag_label(name: str, chinese_names: tuple[str, ...]) -> str:
    """Format a display label without changing the tag or its translations."""
    if chinese_names:
        return f"{name}（{'、'.join(chinese_names)}）"
    if not name or all(_HAN.fullmatch(char) for char in name):
        return name
    return f"{name}（暂无中文译名）"


def merge_tag_aliases(*sources: Iterable[str]) -> tuple[str, ...]:
    """Keep unique official spellings, showing non-ASCII signatures first."""
    names = dict.fromkeys(name for source in sources for name in source)
    return tuple(sorted(names, key=str.isascii))


@dataclass(frozen=True, slots=True)
class TagSuggestion:
    name: str
    chinese_names: tuple[str, ...] = ()
    post_count: int | None = None
    category: int | None = None
    other_names: tuple[str, ...] = ()

    @property
    def chinese_name(self) -> str | None:
        return self.chinese_names[0] if self.chinese_names else None

    @property
    def chinese_name_text(self) -> str:
        return "、".join(self.chinese_names) if self.chinese_names else "暂无中文名称"

    @property
    def category_text(self) -> str:
        return _CATEGORY_LABELS.get(self.category, "未知分类")

    @property
    def post_count_text(self) -> str:
        return str(self.post_count) if self.post_count is not None else "暂无数据"

    @property
    def has_known_category(self) -> bool:
        return self.category in _CATEGORY_LABELS

    def prefer_chinese_name(self, name: str | None) -> TagSuggestion:
        if not name or name not in self.chinese_names:
            return self
        return replace(
            self,
            chinese_names=(name,) + tuple(
                current for current in self.chinese_names if current != name
            ),
        )
