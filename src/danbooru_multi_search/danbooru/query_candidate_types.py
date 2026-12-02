"""Pure bounded query selection values and gallery-order restrictions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from danbooru_multi_search.danbooru.models import DanbooruPost
from danbooru_multi_search.danbooru.query_checkpoint import QueryCheckpoint
from danbooru_multi_search.danbooru.query_types import (
    DEFAULT_CANDIDATE_LIMIT, QueryExecutionSnapshot, QueryExecutionState,
)
from danbooru_multi_search.danbooru.result_processing import (
    PostFileCategory, matches_file_category,
)


DEFAULT_CANDIDATE_COUNT = 20
MAX_CANDIDATE_COUNT = 100


class CandidateSelectionMode(StrEnum):
    FIRST = "first"
    FROM_POSITION = "from_position"
    SELECTED = "selected"


@dataclass(frozen=True, slots=True)
class CandidateCriteria:
    mode: CandidateSelectionMode = CandidateSelectionMode.FIRST
    count: int = DEFAULT_CANDIDATE_COUNT
    start: int = 1
    file_categories: frozenset[PostFileCategory] | None = None
    ratings: frozenset[str] | None = None
    minimum_score: int | None = None
    minimum_fav_count: int | None = None
    allow_more: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.mode, CandidateSelectionMode):
            raise ValueError("候选选择方式无效。")
        if type(self.count) is not int or not 1 <= self.count <= MAX_CANDIDATE_COUNT:
            raise ValueError("单次采集数量必须为 1 至 100 的整数。")
        if type(self.start) is not int or not 1 <= self.start <= DEFAULT_CANDIDATE_LIMIT:
            raise ValueError(f"起始位置必须为 1 至 {DEFAULT_CANDIDATE_LIMIT} 的整数。")
        if self.file_categories is not None and (
            not isinstance(self.file_categories, frozenset)
            or not self.file_categories
            or any(not isinstance(value, PostFileCategory) for value in self.file_categories)
        ):
            raise ValueError("文件类型必须为至少一种有效类型。")
        if self.ratings is not None and (
            not isinstance(self.ratings, frozenset)
            or not self.ratings
            or any(type(value) is not str or value not in {"g", "s", "q", "e"} for value in self.ratings)
        ):
            raise ValueError("内容分级无效。")
        if self.minimum_score is not None and type(self.minimum_score) is not int:
            raise ValueError("最低得分必须为整数。")
        if self.minimum_fav_count is not None and (
            type(self.minimum_fav_count) is not int or self.minimum_fav_count < 0
        ):
            raise ValueError("最低收藏数必须为非负整数。")
        if type(self.allow_more) is not bool:
            raise ValueError("补页选项必须为布尔值。")


@dataclass(frozen=True, slots=True)
class CandidateSource:
    identifier: str
    operation_id: int
    execution_id: int
    view_generation: int
    model_revision: int
    posts: tuple[DanbooruPost, ...]
    selected_keys: tuple[str, ...]
    checkpoint: QueryCheckpoint
    snapshot: QueryExecutionSnapshot
    range_description: str

    @property
    def partial(self) -> bool:
        return self.checkpoint.execution.state is not QueryExecutionState.COMPLETE

    @property
    def can_load_more(self) -> bool:
        execution = self.checkpoint.execution
        return execution.active or not execution.resume_reason


@dataclass(frozen=True, slots=True)
class CandidateResult:
    token: str
    posts: tuple[DanbooruPost, ...]
    requested_count: int
    reason: str
    partial: bool
    scanned_candidates: int
    remote_rows: int
    error_code: str = ""


def select_candidates(
    posts: tuple[DanbooruPost, ...],
    criteria: CandidateCriteria,
    *,
    selected_keys: tuple[str, ...] = (),
) -> tuple[DanbooruPost, ...]:
    """Apply extra restrictions in gallery order, keeping the first row per ID.

    The 1-based start belongs to the original deduplicated gallery, before the
    additional restrictions. Manual selection never discovers unselected rows.
    """
    if not isinstance(criteria, CandidateCriteria):
        raise TypeError("criteria must be CandidateCriteria")
    if not isinstance(posts, tuple) or any(not isinstance(post, DanbooruPost) for post in posts):
        raise TypeError("posts must be a tuple of DanbooruPost values")
    by_id: dict[int, DanbooruPost] = {}
    for post in posts:
        by_id.setdefault(post.id, post)
    unique = tuple(by_id.values())
    if criteria.mode is CandidateSelectionMode.SELECTED:
        keys = frozenset(selected_keys)
        if not 1 <= len(keys) <= MAX_CANDIDATE_COUNT:
            raise ValueError("请勾选 1 至 100 张作品。")
        ordered = tuple(post for post in unique if str(post.id) in keys)
    else:
        ordered = unique[criteria.start - 1:] if criteria.mode is CandidateSelectionMode.FROM_POSITION else unique
    output = []
    for post in ordered:
        extension = post.file_ext.casefold()
        if criteria.file_categories is not None and not matches_file_category(extension, criteria.file_categories):
            continue
        if criteria.ratings is not None and post.rating not in criteria.ratings:
            continue
        if criteria.minimum_score is not None and (post.score is None or post.score < criteria.minimum_score):
            continue
        if criteria.minimum_fav_count is not None and (post.fav_count is None or post.fav_count < criteria.minimum_fav_count):
            continue
        output.append(post)
        if criteria.mode is not CandidateSelectionMode.SELECTED and len(output) >= criteria.count:
            break
    return tuple(output)
