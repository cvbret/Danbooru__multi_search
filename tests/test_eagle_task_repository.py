from dataclasses import replace
from uuid import uuid4

import pytest

from danbooru_multi_search.core.eagle_tasks import TaskItem, TaskOptions, TaskRecord
from danbooru_multi_search.danbooru.query_candidate_types import CandidateCriteria, CandidateSelectionMode, CandidateSource
from danbooru_multi_search.danbooru.query_types import QueryExecutionSnapshot
from danbooru_multi_search.danbooru.result_processing import PostFileCategory
from danbooru_multi_search.storage import database as database_module, eagle_task_codec as codec
from danbooru_multi_search.storage.database import Database, DatabaseError
from danbooru_multi_search.storage.eagle_imports import EagleImportRecord, EagleImportRepository
from danbooru_multi_search.storage.eagle_tasks import EagleTaskRepository
from tests.test_query_checkpoints import checkpoint


@pytest.fixture
def data(tmp_path):
    db = Database(tmp_path / "历史.sqlite3")
    db.initialize()
    cp = checkpoint()
    execution = cp.execution
    first, second = execution.candidates
    snapshot = QueryExecutionSnapshot(8, execution.state, execution.counts, (first,), execution.branches)
    source = CandidateSource(
        uuid4().hex, 3, 8, 9, 12, (replace(first, score=32),), ("1",), cp, snapshot, "原查询",
    )
    criteria = CandidateCriteria(
        CandidateSelectionMode.FROM_POSITION, 2, 2, frozenset({PostFileCategory.STATIC}), frozenset({"g"}),
        minimum_score=1, minimum_fav_count=3, allow_more=False,
    )
    options = TaskOptions(cp.source, "library-a", "folder", "我的库", "图集", True, True, True, True,
                          "a AND b", "original", "preview")
    now = "2026-11-18T10:00:00.000000+00:00"
    record = TaskRecord(uuid4().hex, 0, uuid4().hex, "preparing", now, now, now, None,
                        source, criteria, options, (), 0, 2, "原查询", "")
    first_row = TaskItem(
        first, "uncertain", "等待核实", "network", None, True, tmp_path / "待核实.jpg",
        "preview", "jpg", (("tag", ("中文", "别名")),), "作品池", "来源地址", True, "ab" * 32,
        resume_pending=True, failure_kind="import",
    )
    return db, record, (first_row, TaskItem(second))


def test_reopens_progress_options_and_detailed_results_without_touching_files(data):
    db, record, items = data
    repo = EagleTaskRepository(db)
    assert repo.create(record) == record
    source = replace(record.source, model_revision=14, range_description="补页后")
    record = repo.save(replace(record, source=source), expected_revision=0)
    record = repo.save(replace(record, items=items, phase="paused", reason="等待核实"), expected_revision=1)
    reopened = EagleTaskRepository(Database(db.path))
    assert reopened.get(record.task_id) == record
    assert not items[0].file_path.exists()
    (summary,) = reopened.list_summaries()
    assert (summary.revision, summary.count, summary.failed, summary.library_name, summary.folder_name) == (
        2, 2, 1, "我的库", "图集",
    )


def test_steady_item_saves_do_not_encode_source_or_unchanged_siblings_and_list_reads_no_payloads(data, monkeypatch):
    db, record, items = data
    repo = EagleTaskRepository(db)
    record = repo.create(replace(record, items=items, phase="running"))
    original = codec.encode_item
    encoded_ids = []

    def item(value):
        encoded_ids.append(value.post.id)
        return original(value)

    def unexpected(*args):
        pytest.fail("Source or item decoded during a summary read, or unchanged source encoded during save")

    monkeypatch.setattr(codec, "encode_source", unexpected)
    monkeypatch.setattr(codec, "encode_item", item)
    monkeypatch.setattr(codec, "decode_source", unexpected)
    monkeypatch.setattr(codec, "decode_item", unexpected)
    updated = replace(items[0], state="imported", item_id="eagle-id", uncertain=False)
    saved = repo.save(replace(record, items=(updated, items[1]), index=1), expected_revision=0)
    assert encoded_ids == [updated.post.id]
    summary = EagleTaskRepository(db).list_summaries()[0]
    assert (summary.revision, summary.index, summary.success, summary.failed, summary.processed) == (saved.revision, 1, 1, 0, 1)


def test_summary_counts_cancelled_requests_only_when_the_item_has_a_result(data):
    db, record, items = data
    repo = EagleTaskRepository(db)
    rows = (replace(items[0], state="cancelled"), replace(items[1], state="cancelled"))
    saved = repo.create(replace(record, phase="cancelled", items=rows, index=2))
    summary = repo.list_summaries()[0]
    assert summary.index == 2
    assert summary.processed == sum(row.processed for row in saved.items) == 1


def test_atomic_failure_stale_revision_and_busy_writer_preserve_previous_record(data):
    db, record, items = data
    repo = EagleTaskRepository(db)
    record = repo.create(record)
    peer = EagleTaskRepository(Database(db.path))
    earlier = peer.get(record.task_id)
    with db.connect() as conn:
        conn.execute("""CREATE TRIGGER reject_last_item BEFORE INSERT ON eagle_task_items WHEN NEW.position=1
                        BEGIN SELECT RAISE(ABORT, 'last item failed'); END""")
    with pytest.raises(DatabaseError, match="last item failed"):
        repo.save(replace(record, items=items, phase="paused"), expected_revision=0)
    assert EagleTaskRepository(db).get(record.task_id) == record
    with db.connect() as conn:
        conn.execute("DROP TRIGGER reject_last_item")
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(DatabaseError, match="locked"):
            repo.save(replace(record, items=items), expected_revision=0)
        conn.rollback()
    saved = repo.save(replace(record, items=items), expected_revision=0)
    with pytest.raises(DatabaseError):
        peer.save(replace(earlier, owner=uuid4().hex), expected_revision=0)
    assert not peer.delete(earlier.task_id, expected_revision=0)
    assert peer.get(saved.task_id) == saved
    with pytest.raises(DatabaseError, match="固定候选"):
        repo.save(replace(saved, items=tuple(reversed(items))), expected_revision=1)
    with pytest.raises(DatabaseError, match="保存的来源选项"):
        repo.save(replace(saved, options=replace(saved.options, library_id="different")), expected_revision=1)


def test_delete_only_selected_history_with_pagination(data):
    db, record, items = data
    repo = EagleTaskRepository(db)
    file = items[0].file_path
    file.write_bytes(b"retained")
    chosen = repo.create(replace(record, items=items))
    other = repo.create(replace(record, task_id=uuid4().hex, created_at="2026-11-17T10:00:00.000000+00:00"))
    assert [s.task_id for s in repo.list_summaries(limit=1)] == [chosen.task_id]
    assert [s.task_id for s in repo.list_summaries(limit=1, offset=1)] == [other.task_id]
    imports = EagleImportRepository(db)
    mapping = EagleImportRecord("lib", 12, "item", "https://example.invalid/posts/12", "12" * 32)
    imports.save(mapping)
    token = imports.begin_attempt("lib", 13, "13" * 32, file_path=file)
    assert repo.delete(chosen.task_id, expected_revision=chosen.revision)
    assert not repo.delete(chosen.task_id, expected_revision=chosen.revision)
    assert repo.get(chosen.task_id) is None and repo.get(other.task_id) == other
    assert imports.find_by_post("lib", 12) == mapping
    assert imports.find_attempts("lib", 13)[0].token == token and file.read_bytes() == b"retained"
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM eagle_task_items").fetchone()[0] == 0
        assert conn.execute("SELECT task_id FROM eagle_task_sources").fetchone()[0] == other.task_id


@pytest.mark.parametrize("fail", [False, True])
def test_version_fourteen_preserves_confirmed_and_uncertain_eagle_imports(tmp_path, monkeypatch, fail):
    migrations = database_module.MIGRATIONS[:14]
    monkeypatch.setattr(database_module, "MIGRATIONS", migrations[:13])
    db = Database(tmp_path / "v13.sqlite3")
    assert db.initialize() == 13
    imports = EagleImportRepository(db)
    mapping = EagleImportRecord("library", 1, "item", "https://example.invalid/posts/1", "ab" * 32)
    imports.save(mapping)
    token = imports.begin_attempt("library", 2, "cd" * 32, file_path=tmp_path / "old.jpg")
    if fail:
        broken = replace(migrations[13], statements=migrations[13].statements + ("invalid statement",))
        monkeypatch.setattr(database_module, "MIGRATIONS", migrations[:13] + (broken,))
        with pytest.raises(DatabaseError):
            db.initialize()
        assert db.current_version() == 13
        with db.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'eagle_task%'").fetchone()[0] == 0
    else:
        monkeypatch.setattr(database_module, "MIGRATIONS", migrations)
        assert db.initialize() == db.initialize() == 14
        assert EagleTaskRepository(db).list_summaries() == ()
    assert imports.find_by_post("library", 1) == mapping
    assert imports.find_attempts("library", 2)[0].token == token
