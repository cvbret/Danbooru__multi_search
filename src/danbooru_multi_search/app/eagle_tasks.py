"""Persist user-owned Eagle jobs and explicitly resume their saved scope."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

from PySide6.QtCore import QObject, Signal

from danbooru_multi_search.app.eagle_batch import BatchImportItem, EagleBatchJob, ITEM_FAILURE_CODES
from danbooru_multi_search.app.eagle_import_types import EaglePostImportRequest
from danbooru_multi_search.app.eagle_task_locks import TaskProcessLocks
from danbooru_multi_search.app.eagle_task_state import restored_result, statistics
from danbooru_multi_search.core.eagle_tasks import TaskItem, TaskOptions, TaskRecord, TaskSummary
from danbooru_multi_search.danbooru.models import DanbooruPost
from danbooru_multi_search.danbooru.query_candidate_types import (
    CandidateCriteria, CandidateSelectionMode, CandidateSource,
)
from danbooru_multi_search.danbooru.query_checkpoint import source_identity
from danbooru_multi_search.storage.database import DatabaseError
from danbooru_multi_search.storage.eagle_tasks import EagleTaskRepository


_CONFIRMED = frozenset({"imported", "updated", "skipped"})
_UNFINISHED = frozenset({"waiting", "not_started", "cancelled", "uncertain", "precheck_post", "download", "checking_file", "import_post"})
_TaskView = TypeVar("_TaskView", TaskRecord, TaskSummary)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class EagleTaskService(QObject):
    """Use revision CAS plus a live process lock before any executable step.

    Loading records does not recover or start them. A live task keeps its lock
    until its physical worker has stopped and its final state has been saved.
    The repository stores values only; callbacks and scheduling stay here.
    """

    changed = Signal()

    def __init__(
        self, repository: EagleTaskRepository, batch_job: EagleBatchJob, *,
        api_source: Callable[[], str], locks_directory: Path,
        metadata_for: Callable[[DanbooruPost, TaskOptions], tuple[tuple[tuple[str, tuple[str, ...]], ...], str]] = lambda _post, _options: ((), "未取得"),
        is_single_busy: Callable[[], bool] = lambda: False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.repository, self.job = repository, batch_job
        self._api_source = api_source
        self._locks = TaskProcessLocks(locks_directory)
        self._metadata_for, self._is_single_busy = metadata_for, is_single_busy
        self._record: TaskRecord | None = None
        self._deferred_source: CandidateSource | None = None
        self._save_failed = False
        self._recovering = False
        self._closed = self._finishing = False
        self._finished = False
        self.error = ""
        batch_job.before_change = self._job_changed
        batch_job.candidates.progressChanged.connect(self._preparation_progress)

    @property
    def active_task_id(self) -> str:
        return self._record.task_id if self._record is not None else ""

    @property
    def current_record(self) -> TaskRecord | None:
        return self._record

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def shutdown_completed(self) -> bool:
        return self._finished and not self._save_failed and not self.job.busy and not self._locks.held

    def records(self, *, limit: int = 50, offset: int = 0) -> tuple[TaskSummary, ...]:
        """Read paged summaries without decoding all candidate checkpoints."""
        if self._closed:
            return ()
        try:
            return tuple(self._present(record) for record in self.repository.list_summaries(limit=limit, offset=offset))
        except (DatabaseError, ValueError, OSError) as exc:
            self._failed(exc)
            return ()

    def get(self, task_id: str) -> TaskRecord | None:
        if self._closed:
            return None
        try:
            record = self.repository.get(task_id)
            return self._present(record) if record is not None else None
        except (DatabaseError, ValueError, OSError) as exc:
            self._failed(exc)
            return None

    def _failed(self, exc: Exception) -> None:
        self.error = str(exc)
        if not self._closed:
            self.changed.emit()

    def _present(self, record: _TaskView) -> _TaskView:
        active = record.phase in {"preparing", "running", "pausing", "cancelling"}
        own_active = self._record is not None and record.owner == self._record.owner and self.job.busy
        if active and not own_active and self._can_claim(record.task_id):
            return replace(record, phase="awaiting_resume")
        return record

    @staticmethod
    def statistics(record: TaskRecord | TaskSummary) -> dict[str, int | str | None]:
        """Count actual results, excluding unstarted rows skipped by a cursor."""
        return statistics(record)

    def _available(self) -> bool:
        runtime = self.job.item_job.runtime
        availability = getattr(runtime, "availability", None)
        return (
            not self._closed and not self.job.closed and not self.job.busy
            and not self._save_failed
            and not self._is_single_busy() and not runtime.busy
            and (availability is None or availability.available)
        )

    def _can_claim(self, task_id: str) -> bool:
        try:
            return self._locks.available(task_id)
        except OSError:
            return False

    def available_commands(self, record: TaskRecord | TaskSummary) -> frozenset[str]:
        if self._closed or record is None:
            return frozenset()
        task_id = record.task_id
        if self._record is not None and task_id == self._record.task_id and self.job.busy:
            return frozenset({"cancel"} if self.job.phase in {"pausing", "cancelling"} else {"pause", "cancel"})
        if not self._can_claim(task_id):
            return frozenset()
        commands = {"delete"}
        if record.phase not in {"completed", "cancelled"}:
            commands.add("cancel")
        if self._save_failed:
            if self._record is not None and record.task_id == self._record.task_id:
                commands.add("resume")
                return frozenset(commands)
            return frozenset()
        if self._available():
            if record.phase not in {"completed", "cancelled"}:
                commands.add("resume")
            failed = getattr(record, "failed", None)
            if failed is None:
                failed = any(item.state in {"failed", "uncertain"} for item in record.items)
            if failed:
                commands.add("retry_failed")
        return frozenset(commands)

    def _release(self, owner: str) -> None:
        self._locks.release(owner)

    def _persist(self, value: TaskRecord) -> bool:
        expected = self._record
        if expected is None or value.owner != expected.owner:
            return False
        try:
            saved = self.repository.save(replace(value, updated_at=_now()), expected_revision=expected.revision)
        except (DatabaseError, ValueError, OSError) as exc:
            self._save_failed = True
            self._failed(exc)
            return False
        self._record = saved
        if self._deferred_source is not None and saved.source == self._deferred_source:
            self._deferred_source = None
        if not self._closed:
            self.changed.emit()
        return self._record is saved and (not self._closed or self._finishing)

    def _new_record(
        self, source: CandidateSource, criteria: CandidateCriteria,
        options: TaskOptions,
    ) -> TaskRecord | None:
        if self._save_failed:
            self._failed(ValueError("上个任务的结果尚未保存，请先继续该任务以补存结果。\n" + self.error))
            return None
        if not self._available():
            self._failed(ValueError("另一个采集或 Eagle 操作仍在运行，当前不能开始任务。"))
            return None
        if options.source != source_identity(self._api_source()):
            self._failed(ValueError("保存的 API 来源与当前来源不同。"))
            return None
        task_id, owner, now = uuid4().hex, uuid4().hex, _now()
        try:
            if not self._locks.claim(task_id, owner):
                raise ValueError("任务正在另一个窗口中运行。")
            planned = len(source.selected_keys) if criteria.mode is CandidateSelectionMode.SELECTED else criteria.count
            record = TaskRecord(
                task_id=task_id, revision=0, owner=owner, phase="preparing",
                created_at=now, updated_at=now, started_at=now, ended_at=None,
                source=source, criteria=criteria, options=options, items=(),
                index=0, planned=planned, scope=source.range_description, reason="",
            )
            record = self.repository.create(record)
            if self._closed or self.job.closed:
                self._release(owner)
                return None
        except (DatabaseError, ValueError, OSError) as exc:
            self._release(owner)
            self._failed(exc)
            return None
        self._record = record
        self._deferred_source = None
        self._save_failed, self.error = False, ""
        return record

    def create(self, source: CandidateSource, criteria: CandidateCriteria, options: TaskOptions) -> str:
        """Persist a preparation before it can start metadata requests."""
        if not self.job.candidates.source_current(source):
            self._failed(ValueError("查询来源已经改变，请重新选择。"))
            return ""
        record = self._new_record(source, criteria, options)
        if record is None:
            return ""
        self.job.start(source, criteria, self._payload, token=record.owner)
        return record.task_id

    def _payload(self, post: DanbooruPost) -> EaglePostImportRequest:
        record = self._record
        if record is None or self._closed or self._save_failed or record.owner != self.job.token:
            raise ValueError("任务归属已经失效。")
        row = next(item for item in record.items if item.post.id == post.id)
        options = record.options
        return EaglePostImportRequest(
            options.library_id, options.folder_id, post, options.source + f"/posts/{post.id}",
            file_path=row.file_path, update_duplicates=options.update_duplicates,
            include_general=options.include_general, include_meta=options.include_meta,
            include_chinese=options.include_chinese, translations=row.translations,
            query_text=options.query_text, pool_text=row.pool_text,
            requested_quality=options.requested_quality, fallback_quality=options.fallback_quality,
            intent_id=row.intent_id,
        )

    def _snapshot(self) -> TaskRecord:
        record, job = self._record, self.job
        previous = {row.post.id: row for row in record.items}
        rows = []
        for entry in job.items:
            row = previous.get(entry.post.id)
            if row is None:
                aliases, pool_text = self._metadata_for(entry.post, record.options)
                row = TaskItem(post=entry.post, state="waiting", translations=aliases, pool_text=pool_text,
                               intent_id=uuid4().hex)
            result = entry.result
            outcome = result.import_result if result else None
            payload = job.item_job.payload
            path = row.file_path
            if payload is not None and payload.post.id == entry.post.id:
                path = job.item_job.current_file_path or payload.file_path or path
            elif result is not None and result is job.item_job.result:
                path = job.item_job.current_file_path or (outcome.file_path if outcome else None) or path
            elif outcome is not None:
                path = outcome.file_path or path
            if path is not None and not path.is_file():
                path = None
            rows.append(replace(
                row, state=entry.state, detail=entry.detail, file_path=path,
                error_code=result.error_code if result else row.error_code,
                item_id=outcome.item_identifier if outcome else row.item_id,
                uncertain=result.uncertain if result else row.uncertain,
                post_started=result.post_started if result else row.post_started,
                result_reason=outcome.reason if outcome else row.result_reason,
                sha256=outcome.sha256 if outcome and outcome.sha256 else row.sha256,
                resume_pending=(result.error_code not in ITEM_FAILURE_CODES and result.error_code != "eagle_cancelled")
                if result and (result.error_code or result.uncertain) else row.resume_pending if result is None else False,
                failure_kind=("download" if result.error_code == "eagle_media_download" else "import")
                if result and result.error_code and result.error_code != "eagle_cancelled" else row.failure_kind,
                actual_quality=str(outcome.actual_quality) if outcome and outcome.actual_quality else row.actual_quality,
                actual_extension=outcome.actual_extension if outcome else row.actual_extension,
            ))
        phase = "paused" if job.phase == "stopped" else job.phase
        if self._closed and rows and all(row.state in _CONFIRMED | {"failed"} for row in rows):
            phase = "completed"
        if phase == "completed" and any(row.state in _UNFINISHED or row.resume_pending for row in rows):
            phase = "paused"
        return replace(record, source=self._deferred_source or record.source,
                       items=tuple(rows), index=job.index, planned=job.planned,
                       phase=phase, scope=job.scope, reason=job.reason,
                       ended_at=_now() if phase in {"completed", "cancelled"} else None)

    def _job_changed(self) -> bool:
        record = self._record
        if record is None:
            return True
        if record.owner != self.job.token:
            return False
        if self._closed and not self._finishing:
            return True
        if self._save_failed:
            return False
        try:
            value = self._snapshot()
        except (ValueError, OSError) as exc:
            self._save_failed = True
            self._failed(exc)
            return False
        item_job = self.job.item_job
        active_request = getattr(item_job.runtime, "active_request", None)
        if (
            item_job.payload is not None
            and item_job.runtime.busy
            and active_request is not None
            and active_request.post_import is item_job.payload
        ):
            # Worker progress is observational. Its own import transaction may
            # hold SQLite's writer lock; persist after that worker returns.
            # The request's intent and file were saved before runtime.start().
            self._record = value
            if not self._closed:
                self.changed.emit()
            return self._record is value and (not self._closed or self._finishing)
        saved = self._persist(value)
        if saved and not self.job.busy:
            self._release(record.owner)
        return saved

    def _preparation_progress(self, source: CandidateSource) -> None:
        record = self._record
        if record is None or self._closed or record.owner != self.job.token or self.job.phase != "preparing":
            return
        if not self._persist(replace(record, source=source)):
            self._deferred_source = self.job.candidates.capture_preparation(record.owner, settle=True) or source
            self.job.pause(record.owner)

    def _take(self, task_id: str, revision: int, command: str) -> TaskRecord | None:
        if self._recovering or self._closed:
            return None
        if self._save_failed and self._record is not None and self._record.task_id != task_id:
            self._failed(ValueError("上个任务的结果尚未保存，请先继续该任务以补存结果。\n" + self.error))
            return None
        if self._save_failed and self._record is not None and self._record.task_id == task_id and not self.job.busy:
            self._recovering = True
            try:
                self._save_failed = False
                if self._persist(self._snapshot()):
                    self._release(self._record.owner)
                    self.error = "已补存最后确认的结果，请重新选择任务后操作。"
                    self.changed.emit()
            finally:
                self._recovering = False
            return None
        try:
            stored = self.repository.get(task_id)
            record = self._present(stored) if stored is not None else None
        except (DatabaseError, ValueError, OSError) as exc:
            self._failed(exc)
            return None
        if self._closed:
            return None
        if record is None or type(revision) is not int or record.revision != revision:
            self._failed(ValueError("任务记录已经改变，请重新选择。"))
            return None
        if command not in self.available_commands(record):
            self._failed(ValueError("任务仍在运行或当前操作不可用，请等待并重新选择。"))
            return None
        return record

    def _capture_preparing(self, record: TaskRecord) -> TaskRecord:
        if self._deferred_source is not None:
            return replace(record, source=self._deferred_source)
        source = self.job.candidates.capture_preparation(record.owner, settle=True)
        if source is None:
            source = self.job.candidates.capture_source(record.source, settle=True)
        return replace(record, source=source)

    def pause(self, task_id: str, revision: int) -> bool:
        record = self._take(task_id, revision, "pause")
        if record is None or self._record is None or record.owner != self._record.owner:
            return False
        if self.job.phase == "preparing" and not self._persist(self._capture_preparing(record)):
            self.job.pause(record.owner)
            return False
        return self.job.pause(record.owner)

    def cancel(self, task_id: str, revision: int) -> bool:
        record = self._take(task_id, revision, "cancel")
        if record is None:
            return False
        if self._record is not None and record.owner == self._record.owner and self.job.busy:
            return self.job.cancel(record.owner)
        try:
            with self._locks.exclusive(task_id) as acquired:
                if not acquired:
                    raise ValueError("任务仍在另一个窗口中运行。")
                rows = tuple(replace(row, state="cancelled") if row.state in _UNFINISHED else row for row in record.items)
                saved = self.repository.save(replace(record, items=rows, phase="cancelled", ended_at=_now(), updated_at=_now()), expected_revision=revision)
        except (DatabaseError, ValueError, OSError) as exc:
            self._failed(exc)
            return False
        if self._record is not None and self._record.task_id == task_id:
            self._record = saved
        self.changed.emit()
        return True

    def resume(self, task_id: str, revision: int) -> bool:
        return self._resume(task_id, revision, only_failed=False)

    def retry_failed(self, task_id: str, revision: int) -> bool:
        return self._resume(task_id, revision, only_failed=True)

    def _resume(self, task_id: str, revision: int, *, only_failed: bool) -> bool:
        command = "retry_failed" if only_failed else "resume"
        record = self._take(task_id, revision, command)
        if record is None:
            return False
        if record.options.source != source_identity(self._api_source()):
            self._failed(ValueError("当前 API 来源与保存的任务不同，不能继续。"))
            return False
        owner = uuid4().hex
        try:
            if not self._locks.claim(task_id, owner):
                raise ValueError("任务正在另一个窗口中运行。")
            rows = tuple(
                replace(row, state="waiting", detail="", error_code="", resume_pending=False)
                if (row.state in {"failed", "uncertain"} if only_failed else row.state in _UNFINISHED or row.resume_pending)
                else replace(row, state="not_started") if only_failed and row.state == "waiting" else row
                for row in record.items
            )
            value = replace(record, owner=owner, items=rows, phase="running" if rows else "preparing",
                            index=0, ended_at=None, reason="", updated_at=_now())
            value = self.repository.save(value, expected_revision=revision)
            if self._closed or self.job.closed:
                self._release(owner)
                return False
        except (DatabaseError, ValueError, OSError) as exc:
            self._release(owner)
            self._failed(exc)
            return False
        self._record = value
        self._save_failed, self.error = False, ""
        if value.items:
            items = [BatchImportItem(row.post, row.state, restored_result(row), row.detail) for row in rows]
            return self.job.run_items(items, self._payload, token=owner, planned=value.planned,
                                      scope=value.scope, started=value.started_at or "")
        return self.job.start(value.source, value.criteria, self._payload, token=owner, saved=True)

    def delete(self, task_id: str, revision: int) -> bool:
        record = self._take(task_id, revision, "delete")
        if record is None:
            return False
        try:
            with self._locks.exclusive(task_id) as acquired:
                if not acquired:
                    raise ValueError("任务仍在另一个窗口中运行，不能删除。")
                deleted = self.repository.delete(task_id, expected_revision=revision)
        except (DatabaseError, ValueError, OSError) as exc:
            self._failed(exc)
            return False
        if deleted and self._record is not None and self._record.task_id == task_id:
            self._record = None
        self.changed.emit()
        return deleted

    def begin_shutdown(self) -> None:
        if self._closed:
            return
        record = self._record
        if record is not None and self.job.phase == "preparing":
            self._record = self._capture_preparing(record)
        self._closed = True
        self.job.begin_shutdown()

    def finish_shutdown(self) -> None:
        """Run after import worker/foreign SQLite writer shutdown has completed."""
        if self._finished:
            return
        self._finishing = True
        try:
            self._save_failed = False
            self.job.finish_shutdown()
            if self._record is not None and self._locks.held:
                value = self._snapshot()
                if value.phase not in {"completed", "cancelled"}:
                    value = replace(value, phase="paused")
                self._persist(value)
        finally:
            self._finishing = False
            self._release(self._locks.owner)
            self._finished = True
        if self._save_failed:
            raise DatabaseError(self.error)
