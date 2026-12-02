"""Immutable snapshots of bounded Eagle collection tasks."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from uuid import uuid4

from danbooru_multi_search.danbooru.models import DanbooruPost, MediaQuality
from danbooru_multi_search.danbooru.query_candidate_types import CandidateCriteria, CandidateSource
from danbooru_multi_search.danbooru.query_checkpoint import source_identity


_PHASES = frozenset({
    "preparing", "running", "pausing", "paused", "cancelling", "cancelled",
    "completed", "stopped", "awaiting_resume",
})
_ITEM_STATES = frozenset({
    "waiting", "precheck_post", "download", "checking_file", "import_post", "imported",
    "updated", "skipped", "failed", "uncertain", "cancelled", "not_started",
})


@dataclass(frozen=True, slots=True)
class TaskOptions:
    source: str
    library_id: str
    folder_id: str | None
    library_name: str = ""
    folder_name: str = ""
    update_duplicates: bool = False
    include_general: bool = False
    include_meta: bool = False
    include_chinese: bool = False
    query_text: str = ""
    requested_quality: str = "original"
    fallback_quality: str | None = None

    def __post_init__(self) -> None:
        if self.source != source_identity(self.source) or not self.library_id.strip():
            raise ValueError("采集任务需要有效的 API 来源和 Eagle 素材库。")
        if self.folder_id is not None and not self.folder_id.strip():
            raise ValueError("采集任务文件夹编号无效。")
        if any(type(value) is not bool for value in (
            self.update_duplicates, self.include_general, self.include_meta, self.include_chinese,
        )):
            raise ValueError("采集任务的元数据选项无效。")
        quality = MediaQuality(self.requested_quality)
        if self.fallback_quality is not None and (
            MediaQuality(self.fallback_quality) == MediaQuality.ORIGINAL or quality != MediaQuality.ORIGINAL
        ):
            raise ValueError("只有原图可以回退至较大图片或预览图。")


@dataclass(frozen=True, slots=True)
class TaskItem:
    post: DanbooruPost
    state: str = "waiting"
    detail: str = ""
    error_code: str = ""
    item_id: str | None = None
    uncertain: bool = False
    file_path: Path | None = None
    actual_quality: str | None = None
    actual_extension: str | None = None
    translations: tuple[tuple[str, tuple[str, ...]], ...] = ()
    pool_text: str = ""
    result_reason: str = ""
    post_started: bool = False
    sha256: str | None = None
    intent_id: str = field(default_factory=lambda: uuid4().hex)
    resume_pending: bool = False
    failure_kind: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.post, DanbooruPost) or self.state not in _ITEM_STATES:
            raise ValueError("采集任务作品或处理状态无效。")
        if self.state in {"imported", "updated", "skipped"} and not self.item_id:
            raise ValueError("已确认的作品缺少 Eagle 素材编号。")
        if self.actual_quality is not None:
            MediaQuality(self.actual_quality)
        if self.sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("采集结果的 SHA256 无效。")
        if not re.fullmatch(r"[0-9a-f]{32}", self.intent_id):
            raise ValueError("作品导入操作编号无效。")
        if self.file_path is not None and not isinstance(self.file_path, Path):
            raise ValueError("采集文件路径无效。")
        if any(type(value) is not bool for value in (self.uncertain, self.post_started, self.resume_pending)):
            raise ValueError("采集作品的写入确认状态无效。")
        if self.failure_kind not in {"", "download", "import"}:
            raise ValueError("采集失败类别无效。")
        if not isinstance(self.translations, tuple) or any(
            not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], str)
            or not isinstance(pair[1], tuple) or any(not isinstance(alias, str) or not alias for alias in pair[1])
            for pair in self.translations
        ):
            raise ValueError("采集作品的中文标签无效。")

    @property
    def processed(self) -> bool:
        """Count actual item results, including cancellation of an active request."""
        return self.state in {"imported", "updated", "skipped", "failed", "uncertain"} or (
            self.state == "cancelled" and bool(self.error_code or self.post_started)
        )


@dataclass(frozen=True, slots=True)
class TaskRecord:
    task_id: str
    revision: int
    owner: str
    phase: str
    created_at: str
    updated_at: str
    started_at: str | None
    ended_at: str | None
    source: CandidateSource
    criteria: CandidateCriteria
    options: TaskOptions
    items: tuple[TaskItem, ...]
    index: int
    planned: int
    scope: str
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, CandidateSource) or not isinstance(self.criteria, CandidateCriteria):
            raise ValueError("采集任务缺少原查询或候选条件。")
        if self.source.checkpoint.source != self.options.source:
            raise ValueError("采集任务与查询的 API 来源不匹配。")
        if self.phase not in _PHASES or type(self.revision) is not int or not 0 <= self.revision <= 2**63 - 1:
            raise ValueError("采集任务状态或修订号无效。")
        if not isinstance(self.items, tuple) or type(self.index) is not int or type(self.planned) is not int:
            raise ValueError("采集任务的条目或数量无效。")
        if not 0 <= self.index <= len(self.items) <= self.planned <= 100:
            raise ValueError("采集任务超出已确定的作品数量。")
        if len({item.post.id for item in self.items}) != len(self.items):
            raise ValueError("采集任务含有重复的作品编号。")


@dataclass(frozen=True, slots=True)
class TaskSummary:
    task_id: str
    revision: int
    owner: str
    phase: str
    created_at: str
    updated_at: str
    started_at: str | None
    ended_at: str | None
    index: int
    planned: int
    count: int
    success: int
    skipped: int
    failed: int
    scope: str
    reason: str
    library_name: str
    folder_name: str
    processed: int = 0
