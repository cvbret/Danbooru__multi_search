"""Result facts shared by task persistence and its displayed statistics."""

from danbooru_multi_search.app.eagle_import_types import EaglePostImportOutcome
from danbooru_multi_search.app.eagle_service import EagleResult
from danbooru_multi_search.core.eagle_tasks import TaskItem, TaskRecord, TaskSummary


def statistics(record: TaskRecord | TaskSummary) -> dict[str, int | str | None]:
    if isinstance(record, TaskSummary):
        return {"count": record.count, "processed": record.processed, "success": record.success,
                "skipped": record.skipped, "failed": record.failed, "current_post_id": None}
    rows = record.items
    current = next((str(row.post.id) for row in rows if row.state in {
        "precheck_post", "download", "checking_file", "import_post",
    }), None) if record.phase in {"running", "pausing", "cancelling"} else None
    return {
        "count": len(rows),
        "processed": sum(row.processed for row in rows),
        "success": sum(row.state in {"imported", "updated"} for row in rows),
        "skipped": sum(row.state == "skipped" for row in rows),
        "failed": sum(row.state in {"failed", "uncertain"} for row in rows),
        "current_post_id": current,
    }


def restored_result(row: TaskItem) -> EagleResult | None:
    if row.state not in {"imported", "updated", "skipped", "failed", "uncertain", "cancelled"}:
        return None
    state = row.state if row.state in {"imported", "updated", "skipped", "uncertain"} else "error"
    outcome = EaglePostImportOutcome(
        state, item_identifier=row.item_id, reason=row.result_reason, sha256=row.sha256,
        file_path=row.file_path, error_code=row.error_code, diagnostic=row.detail,
        post_started=row.post_started, uncertain=row.uncertain,
        actual_quality=row.actual_quality, actual_extension=row.actual_extension,
    )
    return EagleResult("", error_code=row.error_code, diagnostic=row.detail,
                       post_started=row.post_started, uncertain=row.uncertain, import_result=outcome)
