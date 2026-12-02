"""Revision-checked local history for bounded Eagle collection tasks."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace

from danbooru_multi_search.core.eagle_tasks import TaskRecord, TaskSummary
from danbooru_multi_search.storage import eagle_task_codec as codec
from danbooru_multi_search.storage.database import Database, DatabaseError


def _header(record: TaskRecord) -> dict:
    return dict(
        task_id=record.task_id, owner=record.owner, phase=record.phase,
        created_at=record.created_at, updated_at=record.updated_at,
        started_at=record.started_at, ended_at=record.ended_at,
        next_index=record.index, planned=record.planned, scope=record.scope, reason=record.reason,
        criteria_json=codec.encode_criteria(record.criteria), options_json=codec.encode_options(record.options),
    )


class EagleTaskRepository:
    """History reads never execute a task. All writes fail promptly on a busy database."""

    def __init__(self, database: Database) -> None:
        self._database = database
        # Keep the running task even when the user opens another task's history.
        self._last_saved: TaskRecord | None = None
        self._last_read: TaskRecord | None = None

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            with closing(self._database.connect(busy_timeout_ms=0)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
        except (sqlite3.Error, OSError, OverflowError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise DatabaseError(f"采集任务记录读写失败：{exc}") from exc

    def _cached(self, task_id: str, revision: int) -> TaskRecord | None:
        for cached in (self._last_saved, self._last_read):
            if cached is not None and cached.task_id == task_id and cached.revision == revision:
                return cached
        return None

    def create(self, record: TaskRecord) -> TaskRecord:
        """Insert the complete preparation before the app sends any requests."""
        if record.revision != 0:
            raise DatabaseError("新采集任务的修订号必须为零。")
        header = _header(record)
        source = codec.encode_source(record.source)
        items = tuple(
            (record.task_id, pos, item.state, item.processed, codec.encode_item(item))
            for pos, item in enumerate(record.items)
        )
        with self._connection(write=True) as conn:
            conn.execute(
                """INSERT INTO eagle_tasks(task_id, revision, owner, phase, created_at, updated_at,
                    started_at, ended_at, next_index, planned, scope, reason, criteria_json, options_json)
                   VALUES(:task_id, 0, :owner, :phase, :created_at, :updated_at, :started_at, :ended_at,
                    :next_index, :planned, :scope, :reason, :criteria_json, :options_json)""", header,
            )
            conn.execute("INSERT INTO eagle_task_sources VALUES (?, ?)", (record.task_id, source))
            conn.executemany("INSERT INTO eagle_task_items VALUES (?, ?, ?, ?, ?)", items)
        self._last_saved = record
        return record

    def save(self, record: TaskRecord, *, expected_revision: int) -> TaskRecord:
        """Atomically commit the changed source, item rows and head at the expected revision."""
        if type(expected_revision) is not int or record.revision != expected_revision:
            raise DatabaseError("采集任务修订号不匹配。")
        previous = self._cached(record.task_id, expected_revision) or self.get(record.task_id)
        if previous is None or previous.revision != expected_revision:
            raise DatabaseError("采集任务已经改变或删除。")
        if previous.items and tuple((i.post.id, i.intent_id) for i in previous.items) != tuple(
            (i.post.id, i.intent_id) for i in record.items
        ):
            raise DatabaseError("固定候选后不能更改作品编号、导入操作编号或顺序。")
        source = None
        if previous.source is not record.source:
            if (previous.source.identifier, previous.source.checkpoint.definition, previous.source.selected_keys) != (
                record.source.identifier, record.source.checkpoint.definition, record.source.selected_keys,
            ):
                raise DatabaseError("不能更改任务的原查询或勾选范围。")
            source = codec.encode_source(record.source)
        items = [
            (record.task_id, pos, item.state, item.processed, codec.encode_item(item))
            for pos, item in enumerate(record.items)
            if pos >= len(previous.items) or item != previous.items[pos]
        ]
        header = _header(record)
        with self._connection(write=True) as conn:
            changed = conn.execute(
                """UPDATE eagle_tasks SET revision=revision+1, owner=:owner, phase=:phase, updated_at=:updated_at,
                    started_at=:started_at, ended_at=:ended_at, next_index=:next_index, planned=:planned,
                    scope=:scope, reason=:reason WHERE task_id=:task_id AND revision=:expected
                    AND created_at=:created_at AND criteria_json=:criteria_json AND options_json=:options_json""",
                {**header, "expected": expected_revision},
            )
            if changed.rowcount != 1:
                raise DatabaseError("采集任务已被修改或删除，或保存的来源选项已改变。")
            if source is not None:
                conn.execute("UPDATE eagle_task_sources SET source_json=? WHERE task_id=?", (source, record.task_id))
            conn.executemany(
                """INSERT INTO eagle_task_items VALUES (?,?,?,?,?) ON CONFLICT(task_id, position)
                   DO UPDATE SET state=excluded.state, processed=excluded.processed, item_json=excluded.item_json""", items,
            )
        self._last_saved = replace(record, revision=expected_revision + 1)
        return self._last_saved

    def get(self, task_id: str) -> TaskRecord | None:
        """Read one task's source and detailed results from a single SQLite snapshot."""
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM eagle_tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            cached = self._cached(task_id, row["revision"])
            if cached is not None and cached.owner == row["owner"] and cached.created_at == row["created_at"]:
                return cached
            source = conn.execute("SELECT source_json FROM eagle_task_sources WHERE task_id=?", (task_id,)).fetchone()
            if source is None:
                raise DatabaseError("采集任务缺少原查询记录。")
            items = conn.execute(
                "SELECT state, item_json FROM eagle_task_items WHERE task_id=? ORDER BY position", (task_id,),
            )
            self._last_read = TaskRecord(
                task_id, row["revision"], row["owner"], row["phase"], row["created_at"], row["updated_at"],
                row["started_at"], row["ended_at"], codec.decode_source(source[0]),
                codec.decode_criteria(row["criteria_json"]), codec.decode_options(row["options_json"]),
                tuple(codec.decode_item(state, encoded) for state, encoded in items),
                row["next_index"], row["planned"], row["scope"], row["reason"],
            )
            return self._last_read

    def list_summaries(self, *, limit: int = 50, offset: int = 0) -> tuple[TaskSummary, ...]:
        """Read only the selected page's headers and item counts."""
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise DatabaseError("历史任务分页范围无效。")
        with self._connection() as conn:
            rows = conn.execute(
                """WITH page AS (
                     SELECT * FROM eagle_tasks ORDER BY created_at DESC, task_id DESC LIMIT ? OFFSET ?
                   )
                   SELECT p.task_id, p.revision, p.owner, p.phase, p.created_at, p.updated_at, p.started_at, p.ended_at,
                     p.next_index AS [index], p.planned, count(i.position) AS count,
                     count(CASE WHEN i.state IN ('imported','updated') THEN 1 END) AS success,
                     count(CASE WHEN i.state='skipped' THEN 1 END) AS skipped,
                     count(CASE WHEN i.state IN ('failed','uncertain') THEN 1 END) AS failed,
                     p.scope, p.reason, json_extract(p.options_json,'$.library_name') AS library_name,
                     json_extract(p.options_json,'$.folder_name') AS folder_name,
                     coalesce(sum(i.processed), 0) AS processed
                   FROM page p LEFT JOIN eagle_task_items i ON p.task_id=i.task_id
                   GROUP BY p.task_id ORDER BY p.created_at DESC, p.task_id DESC""", (limit, offset),
            )
            return tuple(TaskSummary(**row) for row in rows)

    def delete(self, task_id: str, *, expected_revision: int) -> bool:
        """Delete only this task's own history rows, leaving files and import associations intact."""
        with self._connection(write=True) as conn:
            deleted = conn.execute("DELETE FROM eagle_tasks WHERE task_id=? AND revision=?", (task_id, expected_revision))
        if deleted.rowcount:
            if self._last_saved is not None and self._last_saved.task_id == task_id:
                self._last_saved = None
            if self._last_read is not None and self._last_read.task_id == task_id:
                self._last_read = None
        return deleted.rowcount == 1
