"""SQLite JSON payloads for an Eagle task's original search and item metadata."""

from __future__ import annotations

import json
from dataclasses import asdict, fields
from pathlib import Path

from danbooru_multi_search.core.eagle_tasks import TaskItem, TaskOptions
from danbooru_multi_search.danbooru.query_candidate_types import (
    CandidateCriteria, CandidateSelectionMode, CandidateSource,
)
from danbooru_multi_search.danbooru.query_types import (
    QueryBranchPosition, QueryBranchProgress, QueryExecutionCounts, QueryExecutionErrorCode,
    QueryExecutionFailure, QueryExecutionSnapshot, QueryExecutionState, QueryLimitReason,
)
from danbooru_multi_search.danbooru.result_processing import PostFileCategory
from danbooru_multi_search.storage.checkpoint_serialization import decode_checkpoint, encode_checkpoint
from danbooru_multi_search.storage.post_snapshot import decode_post_snapshot, encode_post_snapshot


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def encode_criteria(criteria: CandidateCriteria) -> str:
    data = asdict(criteria)
    for key in ("file_categories", "ratings"):
        if data[key] is not None:
            data[key] = sorted(data[key])
    return _json(data)


def decode_criteria(encoded: str) -> CandidateCriteria:
    data = json.loads(encoded)
    data["mode"] = CandidateSelectionMode(data["mode"])
    if data["file_categories"] is not None:
        data["file_categories"] = frozenset(PostFileCategory(value) for value in data["file_categories"])
    if data["ratings"] is not None:
        data["ratings"] = frozenset(data["ratings"])
    return CandidateCriteria(**data)


def encode_options(options: TaskOptions) -> str:
    return _json(asdict(options))


def decode_options(encoded: str) -> TaskOptions:
    return TaskOptions(**json.loads(encoded))


def encode_item(item: TaskItem) -> str:
    data = {f.name: getattr(item, f.name) for f in fields(item) if f.name not in {"state", "post", "file_path"}}
    data["post"] = encode_post_snapshot(item.post)
    data["file_path"] = str(item.file_path) if item.file_path is not None else None
    return _json(data)


def decode_item(state: str, encoded: str) -> TaskItem:
    data = json.loads(encoded)
    if set(data) != {field.name for field in fields(TaskItem) if field.name != "state"}:
        raise ValueError("采集作品记录缺少字段或含有未知字段。")
    data["post"] = decode_post_snapshot(data["post"])
    if data["file_path"] is not None:
        data["file_path"] = Path(data["file_path"])
    data["translations"] = tuple((tag, tuple(aliases)) for tag, aliases in data["translations"])
    return TaskItem(state=state, **data)


def encode_source(source: CandidateSource) -> str:
    """Reference unchanged checkpoint posts by ID, preserving original display order."""
    checkpoint = source.checkpoint
    known = {post.id: post for post in checkpoint.execution.candidates}

    def references(posts):
        return [post.id if post == known.get(post.id) else encode_post_snapshot(post) for post in posts]

    snapshot = source.snapshot
    return _json({
        "identifier": source.identifier, "operation_id": source.operation_id,
        "execution_id": source.execution_id, "view_generation": source.view_generation,
        "model_revision": source.model_revision, "posts": references(source.posts),
        "selected_keys": source.selected_keys, "range_description": source.range_description,
        "checkpoint": encode_checkpoint(checkpoint),
        "snapshot": {
            "execution_id": snapshot.execution_id, "state": snapshot.state,
            "counts": asdict(snapshot.counts), "posts": references(snapshot.posts),
            "branch_progress": [asdict(branch) for branch in snapshot.branch_progress],
            "limit_reason": snapshot.limit_reason, "failure": asdict(snapshot.failure) if snapshot.failure else None,
            "persistence_error": snapshot.persistence_error,
        },
    })


def decode_source(encoded: str) -> CandidateSource:
    data = json.loads(encoded)
    checkpoint = decode_checkpoint(data["checkpoint"])
    known = {post.id: post for post in checkpoint.execution.candidates}

    def posts(references):
        return tuple(known[value] if type(value) is int else decode_post_snapshot(value) for value in references)

    snapshot = data["snapshot"]
    failure = snapshot["failure"]
    if failure is not None:
        failure["position"] = QueryBranchPosition(**failure["position"])
        failure["error_code"] = QueryExecutionErrorCode(failure["error_code"])
        failure = QueryExecutionFailure(**failure)
    data["snapshot"] = QueryExecutionSnapshot(
        execution_id=snapshot["execution_id"], state=QueryExecutionState(snapshot["state"]),
        counts=QueryExecutionCounts(**snapshot["counts"]), posts=posts(snapshot["posts"]),
        branch_progress=tuple(QueryBranchProgress(**item) for item in snapshot["branch_progress"]),
        limit_reason=QueryLimitReason(snapshot["limit_reason"]) if snapshot["limit_reason"] else None,
        failure=failure, persistence_error=snapshot["persistence_error"],
    )
    data["checkpoint"] = checkpoint
    data["posts"] = posts(data["posts"])
    data["selected_keys"] = tuple(data["selected_keys"])
    return CandidateSource(**data)
