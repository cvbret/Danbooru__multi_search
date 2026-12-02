from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PySide6.QtCore import QObject, Signal

from danbooru_multi_search.app.eagle_batch import EagleBatchJob
from danbooru_multi_search.app.eagle_import_types import EaglePostImportOutcome
from danbooru_multi_search.app.eagle_service import EagleResult
from danbooru_multi_search.app.eagle_tasks import EagleTaskService
from danbooru_multi_search.core.eagle_tasks import TaskOptions
from danbooru_multi_search.danbooru.query_candidate_types import CandidateCriteria, CandidateResult, CandidateSource
from danbooru_multi_search.storage.database import DatabaseError
from tests.test_favorite_controller import APPLICATION
from test_query_controller import _harness, _post


class Repository:
    def __init__(self):
        self.rows = {}
        self.fail = lambda value: False

    def create(self, record):
        assert record.task_id not in self.rows
        self.rows[record.task_id] = record
        return record

    def save(self, value, *, expected_revision):
        if self.fail(value):
            raise DatabaseError("injected disk failure")
        existing = self.rows.get(value.task_id)
        if existing is None or existing.revision != expected_revision:
            raise DatabaseError("stale task")
        saved = replace(value, revision=existing.revision + 1)
        self.rows[value.task_id] = saved
        return saved

    def get(self, task_id):
        return self.rows.get(task_id)

    def list_summaries(self, *, limit=50, offset=0):
        return tuple(self.rows.values())[offset:offset + limit]

    def delete(self, task_id, *, expected_revision):
        if self.rows[task_id].revision != expected_revision:
            raise DatabaseError("stale task")
        del self.rows[task_id]
        return True


class Candidates(QObject):
    completed = Signal(object)
    progressChanged = Signal(object)

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.calls = []
        self.auto = True
        self.closed = False

    def source_current(self, source):
        return source is self.source and not self.closed

    def prepare(self, source, criteria, token):
        self.calls.append((source, token))
        if self.auto:
            self.completed.emit(CandidateResult(token, source.posts, criteria.count, "范围已固定", True, 3, 3))
        return True

    resume_saved = prepare

    def capture_preparation(self, token, *, settle=False):
        return self.source

    def capture_source(self, source, *, settle=False):
        return source

    def cancel(self, token):
        pass

    def shutdown(self):
        self.closed = True


class ItemJob(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.runtime = SimpleNamespace(busy=False, availability=SimpleNamespace(available=True))
        self.payload = self.result = self.current_file_path = None
        self.stage = self.file_notice = ""
        self.closed = False
        self.requests = []
        self.late_state = None

    def start(self, payload):
        self.payload, self.result, self.stage = payload, None, "precheck_post"
        self.changed.emit()
        if self.payload is payload and not self.closed:
            self.requests.append(payload.post.id)
        return True

    def finish(self, state="imported", *, error="", uncertain=False, emit=True):
        self.result = EagleResult(
            "operation", error_code=error, uncertain=uncertain,
            post_started=state in {"imported", "updated", "uncertain"},
            import_result=EaglePostImportOutcome(
                state, item_identifier="confirmed-id" if state in {"imported", "updated", "skipped"} else None,
                sha256="a" * 64, uncertain=uncertain,
            ),
        )
        self.payload, self.stage = None, ""
        if emit:
            self.changed.emit()

    def cancel(self):
        self.finish("error", error="eagle_cancelled")

    def begin_shutdown(self):
        self.closed = True

    def finish_shutdown(self):
        if self.late_state:
            self.finish(self.late_state, emit=False)
        elif self.stage:
            self.finish("error", error="eagle_cancelled", emit=False)


@pytest.fixture
def context(tmp_path):
    harness = _harness()
    harness.controller.start_latest()
    harness.dispatch()
    harness.succeed(tuple(_post(number) for number in (1, 2, 3)))
    controller = harness.controller
    source = CandidateSource(
        uuid4().hex, controller.operation_id, controller.execution_id, controller.view_generation,
        harness.model.revision, harness.model.posts, (), controller.capture_checkpoint(),
        controller.last_snapshot, "原查询结果",
    )
    repository = Repository()
    services = []

    def new(repository_override=None):
        item = ItemJob()
        job = EagleBatchJob(Candidates(source), item)
        service = EagleTaskService(
            repository_override or repository, job, api_source=lambda: "https://example.invalid",
            locks_directory=tmp_path / "locks",
        )
        services.append(service)
        return service

    options = TaskOptions("https://example.invalid", "library", "folder")
    try:
        yield SimpleNamespace(repository=repository, source=source, options=options, new=new)
    finally:
        for service in services:
            service.begin_shutdown()
            service.finish_shutdown()
        controller.shutdown()
        harness.queue.shutdown()


def create(context, service):
    identifier = service.create(context.source, CandidateCriteria(count=3), context.options)
    assert identifier
    return identifier


def test_restart_reads_only_and_resume_skips_confirmed_rows(context):
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    service.job.item_job.finish()
    current = service.current_record
    assert service.pause(task_id, current.revision)
    assert [row.state for row in service.current_record.items] == ["imported", "not_started", "not_started"]
    service.begin_shutdown()
    service.finish_shutdown()
    restored = context.new()
    assert restored.job.item_job.requests == [] and restored.job.candidates.calls == []
    record = restored.get(task_id)
    assert restored.records() and restored.job.item_job.requests == []
    assert restored.resume(task_id, record.revision)
    APPLICATION.processEvents()
    assert restored.job.item_job.requests == [2]
    restored.job.item_job.finish("skipped")
    APPLICATION.processEvents()
    assert restored.job.item_job.requests == [2, 3]


def test_only_retry_failed_leaves_unstarted_rows_paused_and_resumable(context):
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    service.job.item_job.finish("error", error="eagle_file_invalid")
    assert service.pause(task_id, service.current_record.revision)
    assert service.retry_failed(task_id, service.current_record.revision)
    APPLICATION.processEvents()
    service.job.item_job.finish()
    APPLICATION.processEvents()
    assert service.job.item_job.requests == [1, 1]
    record = service.current_record
    assert record.phase == "paused" and [row.state for row in record.items] == ["imported", "not_started", "not_started"]
    assert service.statistics(record)["processed"] == 1 and record.index == 3
    assert "resume" in service.available_commands(record)
    assert service.resume(task_id, record.revision)
    APPLICATION.processEvents()
    assert service.job.item_job.requests == [1, 1, 2]


@pytest.mark.parametrize("error", ["eagle_library_changed", "eagle_folder_not_found", "eagle_connection_failed"])
def test_infrastructure_pause_resumes_the_interrupted_item(context, error):
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    service.job.item_job.finish("error", error=error)
    record = service.current_record
    assert record.phase == "paused" and record.items[0].resume_pending
    assert service.resume(task_id, record.revision)
    APPLICATION.processEvents()
    assert service.job.item_job.requests == [1, 1]


def test_other_instance_cannot_resume_or_delete_a_live_task_or_change_its_record(context):
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    before = service.current_record
    other = context.new()
    assert other.get(task_id) == before and other.available_commands(before) == frozenset()
    assert not other.resume(task_id, before.revision)
    assert not other.delete(task_id, before.revision)
    assert context.repository.get(task_id) == before
    assert not other.job.item_job.requests


def test_storage_failure_at_stage_boundary_blocks_the_request_and_exposes_error(context):
    service = context.new()
    create(context, service)
    context.repository.fail = lambda value: bool(value.items and value.items[0].state == "precheck_post")
    APPLICATION.processEvents()
    assert service.job.item_job.requests == []
    assert not service.job.busy and "injected disk failure" in service.error
    context.repository.fail = lambda value: False


@pytest.mark.parametrize("command", ["pause", "cancel"])
def test_worker_progress_under_its_write_lock_keeps_ui_and_stop_commands_responsive(context, tmp_path, command):
    from time import monotonic
    from danbooru_multi_search.storage.database import Database
    from danbooru_multi_search.storage.eagle_tasks import EagleTaskRepository

    database = Database(tmp_path / "worker-progress.sqlite3")
    database.initialize()
    repository = EagleTaskRepository(database)
    service = context.new(repository)
    task_id = create(context, service)
    APPLICATION.processEvents()
    item = service.job.item_job
    path = tmp_path / "checked.png"
    path.write_bytes(b"retained import file")
    item.payload = replace(item.payload, file_path=path)
    item.current_file_path = path
    item.stage = "import_post"
    item.changed.emit()  # The actual intent/file barrier still precedes start.
    durable = repository.get(task_id)
    assert durable.items[0].file_path == path and durable.items[0].intent_id
    item.runtime.active_request = SimpleNamespace(post_import=item.payload)
    item.runtime.busy = True
    cancellations = []
    item.cancel = lambda: cancellations.append(True)

    with database.connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        started = monotonic()
        item.display_stage = "checking_file"
        item.changed.emit()
        assert service.current_record.items[0].state == "checking_file"
        item.display_stage = "import_post"
        item.changed.emit()
        assert getattr(service, command)(task_id, service.current_record.revision)
        assert monotonic() - started < 0.5
        assert not service.error and not service._save_failed
        assert service._locks.held and service.job.busy and cancellations
        assert repository.get(task_id) == durable

    item.runtime.busy = False
    item.runtime.active_request = None
    item.finish("imported")
    saved = repository.get(task_id)
    assert saved.items[0].state == "imported" and saved.items[0].sha256 == "a" * 64
    assert saved.phase == ("paused" if command == "pause" else "cancelled")
    assert saved.revision > durable.revision and not service._locks.held
    APPLICATION.processEvents()
    assert item.requests == [1]


def test_foreign_writer_before_import_still_blocks_the_request_without_waiting(context, tmp_path):
    from time import monotonic
    from danbooru_multi_search.storage.database import Database
    from danbooru_multi_search.storage.eagle_tasks import EagleTaskRepository

    database = Database(tmp_path / "foreign-writer.sqlite3")
    database.initialize()
    repository = EagleTaskRepository(database)
    service = context.new(repository)
    task_id = create(context, service)
    APPLICATION.processEvents()
    item = service.job.item_job
    before = repository.get(task_id)
    with database.connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        item.stage = "import_post"
        started = monotonic()
        item.changed.emit()
        assert monotonic() - started < 0.5
        assert service._save_failed and "locked" in service.error
        assert not service.job.busy and service._locks.held
        assert repository.get(task_id) == before
    assert not service.resume(task_id, service.current_record.revision)
    assert not service._save_failed and not service._locks.held
    assert repository.get(task_id).items[0].state == "cancelled"


def test_stale_revision_cannot_cancel_a_new_attempt(context):
    service = context.new()
    task_id = create(context, service)
    old = service.current_record
    APPLICATION.processEvents()
    assert not service.cancel(task_id, old.revision)
    assert service.job.busy and service.job.item_job.requests == [1]


def test_shutdown_keeps_a_late_confirmed_item_and_its_hash(context):
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    service.job.item_job.late_state = "imported"
    service.begin_shutdown()
    service.finish_shutdown()
    saved = context.repository.get(task_id)
    assert saved.items[0].state == "imported" and saved.items[0].sha256 == "a" * 64
    assert saved.items[0].file_path is None and saved.phase == "paused"
    restored = context.new()
    assert restored.resume(task_id, saved.revision)
    APPLICATION.processEvents()
    assert restored.job.item_job.requests == [2]


def test_preparation_is_saved_before_requests_and_manual_resume_is_required(context):
    service = context.new()
    service.job.candidates.auto = False
    task_id = create(context, service)
    assert context.repository.get(task_id).phase == "preparing"
    service.begin_shutdown()
    service.finish_shutdown()
    saved = context.repository.get(task_id)
    assert saved.phase == "paused" and saved.items == ()
    restored = context.new()
    assert restored.job.candidates.calls == []
    assert restored.resume(task_id, saved.revision)
    assert len(restored.job.candidates.calls) == 1


def test_cancelled_history_deletes_only_the_selected_local_record(context):
    service = context.new()
    task_id = create(context, service)
    assert service.pause(task_id, service.current_record.revision)
    assert service.cancel(task_id, service.current_record.revision)
    current = context.repository.get(task_id)
    assert current.phase == "cancelled"
    assert service.delete(task_id, current.revision)
    assert context.repository.get(task_id) is None


def test_real_repository_restart_retains_targets_options_and_success_without_automatic_work(context, tmp_path):
    from danbooru_multi_search.storage.database import Database
    from danbooru_multi_search.storage.eagle_tasks import EagleTaskRepository

    database = Database(tmp_path / "tasks.sqlite3")
    database.initialize()
    repository = EagleTaskRepository(database)
    service = context.new(repository)
    task_id = create(context, service)
    APPLICATION.processEvents()
    service.job.item_job.finish()
    assert service.pause(task_id, service.current_record.revision)
    service.begin_shutdown()
    service.finish_shutdown()
    restored = context.new(EagleTaskRepository(Database(database.path)))
    summary = restored.records()[0]
    assert summary.task_id == task_id and summary.success == 1 and summary.count == 3
    record = restored.get(task_id)
    assert record.options == context.options and record.source.checkpoint == context.source.checkpoint
    assert restored.job.candidates.calls == [] and restored.job.item_job.requests == []
    assert restored.resume(task_id, record.revision)
    APPLICATION.processEvents()
    assert restored.job.item_job.requests == [2]


def test_live_ownership_is_respected_by_a_separate_process(context):
    import subprocess
    import sys

    service = context.new()
    task_id = create(context, service)
    lock_path = service._locks.directory / (task_id + ".lock")
    code = "from PySide6.QtCore import QLockFile; import sys; lock=QLockFile(sys.argv[1]); lock.setStaleLockTime(0); print(lock.tryLock(0))"
    result = subprocess.run([sys.executable, "-c", code, str(lock_path)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0 and result.stdout.strip() == "False"


def test_preparation_shutdown_reopens_exact_saved_pages_and_spent_budget(tmp_path):
    from danbooru_multi_search.app.query_candidates import QueryCandidateService
    from danbooru_multi_search.danbooru.query_execution import DanbooruMultiBranchExecutor
    from danbooru_multi_search.danbooru.query_types import QueryExecutionLimits
    from danbooru_multi_search.storage.database import Database
    from danbooru_multi_search.storage.eagle_tasks import EagleTaskRepository
    from danbooru_multi_search.tasks import TaskAttemptResult
    from test_query_controller import ControlledPageFactory

    database = Database(tmp_path / "preparing.sqlite3")
    database.initialize()
    repository = EagleTaskRepository(database)
    original = _harness(counts={"cat": 10, "dog": 20})
    original.controller.start_standard("cat OR dog", limits=QueryExecutionLimits(page_size=2))
    original.dispatch()
    original.succeed((_post(1, "cat"), _post(2, "cat")), dispatch=False)

    def service_for(harness):
        factory = ControlledPageFactory()
        executor = DanbooruMultiBranchExecutor(
            "https://example.invalid", task_queue=harness.queue, clock=harness.clock,
            scheduler=harness.scheduler, attempt_factory=factory,
        )
        candidates = QueryCandidateService(harness.controller, executor)
        job = EagleBatchJob(candidates, ItemJob())
        service = EagleTaskService(repository, job, api_source=lambda: "https://example.invalid",
                                   locks_directory=tmp_path / "locks")
        return service, factory

    service, _ = service_for(original)
    restored_harness = _harness()
    restored = None
    try:
        source = service.job.candidates.capture()
        task_id = service.create(source, CandidateCriteria(count=3), TaskOptions("https://example.invalid", "lib", None))
        assert task_id and service.current_record.phase == "preparing"
        original.clock.value = 1.25
        service.begin_shutdown()
        service.finish_shutdown()
        saved = repository.get(task_id)
        execution = saved.source.checkpoint.execution
        assert not execution.active and execution.elapsed_active_seconds == 1.25
        assert execution.counts.unique_candidates == 2
        restored, factory = service_for(restored_harness)
        assert restored.job.item_job.requests == [] and factory.attempts == []
        assert restored.resume(task_id, saved.revision)
        restored_harness.dispatch()
        assert [(attempt.tags, attempt.page) for attempt in factory.attempts] == [("dog", 1)]
        factory.attempts[-1].completion(TaskAttemptResult.success((_post(3, "dog"),)))
        assert [row.post.id for row in restored.current_record.items] == [1, 2, 3]
        assert restored.current_record.source.checkpoint.execution.limits == execution.limits
        assert restored_harness.controller.operation_id is None
    finally:
        service.begin_shutdown()
        service.finish_shutdown()
        if restored is not None:
            restored.begin_shutdown()
            restored.finish_shutdown()
        original.controller.shutdown()
        original.queue.shutdown()
        restored_harness.controller.shutdown()
        restored_harness.queue.shutdown()


def test_close_from_first_durable_notification_prevents_candidate_requests(context):
    service = context.new()

    def close_now():
        if service.current_record is not None and not service.closed:
            service.begin_shutdown()
            service.finish_shutdown()

    service.changed.connect(close_now)
    task_id = create(context, service)
    assert service.closed and not service.job.candidates.calls
    assert not service.job.item_job.requests
    assert context.repository.get(task_id).phase == "paused"


def test_confirmed_result_is_flushed_before_manual_resume_after_storage_recovers(context):
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    context.repository.fail = lambda value: bool(value.items and value.items[0].state == "imported")
    service.job.item_job.finish()
    assert not service.job.busy and service.job.items[0].state == "imported"
    old_revision = service.current_record.revision
    context.repository.fail = lambda value: False
    assert not service.resume(task_id, old_revision)
    assert service.current_record.items[0].state == "imported"
    assert service.resume(task_id, service.current_record.revision)
    APPLICATION.processEvents()
    assert service.job.item_job.requests == [1, 2]


def test_unowned_active_history_is_presented_as_awaiting_resume_without_database_write(context):
    service = context.new()
    task_id = create(context, service)
    assert service.pause(task_id, service.current_record.revision)
    paused = service.current_record
    stored = context.repository.save(replace(paused, phase="running"), expected_revision=paused.revision)
    restored = context.new()
    assert restored.get(task_id).phase == "awaiting_resume"
    assert restored.records()[0].phase == "awaiting_resume"
    assert context.repository.get(task_id) == stored
    assert restored.job.item_job.requests == []


def test_retained_retry_path_and_hash_replace_deleted_private_outcome_path(context, tmp_path):
    service = context.new()
    create(context, service)
    APPLICATION.processEvents()
    retry = tmp_path / "retry.jpg"
    retry.write_bytes(b"retained bytes")
    private = tmp_path / "gone-private.jpg"
    item = service.job.item_job
    item.current_file_path = retry
    item.finish("uncertain", error="eagle_timeout", uncertain=True, emit=False)
    item.result = replace(item.result, import_result=replace(item.result.import_result, file_path=private))
    item.changed.emit()
    row = service.current_record.items[0]
    assert row.file_path == retry and row.sha256 == "a" * 64
    assert row.uncertain and not private.exists()


def test_task_values_and_legacy_candidate_values_are_pure_in_a_fresh_process():
    import subprocess
    import sys

    code = (
        "import sys; from danbooru_multi_search.core.eagle_tasks import TaskOptions; "
        "from danbooru_multi_search.danbooru.query_candidate_types import CandidateCriteria; "
        "assert CandidateCriteria().count == 20; assert TaskOptions('https://example.invalid','lib',None).library_id == 'lib'; "
        "assert not any(name.startswith(('PySide6','danbooru_multi_search.ui','danbooru_multi_search.app')) for name in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_command_read_failure_keeps_storage_diagnostic_and_starts_no_work(context, monkeypatch):
    service = context.new()
    task_id = create(context, service)
    assert service.pause(task_id, service.current_record.revision)

    def fail(_task_id):
        raise DatabaseError("specific failed task read")

    monkeypatch.setattr(context.repository, "get", fail)
    assert not service.resume(task_id, service.current_record.revision)
    assert service.error == "specific failed task read"
    assert not service.job.item_job.requests


@pytest.mark.parametrize("operation", ["create", "other_resume"])
def test_unsaved_confirmation_blocks_replacing_record_or_transferring_its_lock(context, operation):
    historical = context.new()
    other_id = create(context, historical)
    assert historical.pause(other_id, historical.current_record.revision)
    other = historical.current_record
    service = context.new()
    task_id = create(context, service)
    APPLICATION.processEvents()
    context.repository.fail = lambda value: value.task_id == task_id and bool(value.items and value.items[0].state == "imported")
    service.job.item_job.finish()
    owner = service.current_record.owner
    if operation == "create":
        assert service.create(context.source, CandidateCriteria(count=3), context.options) == ""
    else:
        assert not service.resume(other_id, other.revision)
    assert service.current_record.task_id == task_id
    assert service.job.items[0].state == "imported"
    assert service._locks.held and service._locks.owner == owner
    assert len(context.repository.rows) == 2 and service.job.item_job.requests == [1]
    assert "injected disk failure" in service.error
    context.repository.fail = lambda value: False
