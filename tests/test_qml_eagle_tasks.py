from threading import Event

from PySide6.QtCore import QObject, QPointF
from PySide6.QtTest import QSignalSpy, QTest

from danbooru_multi_search.storage.eagle_imports import EagleImportRepository
from tests.m2_qml_harness import close_m2_qml_test_engine
from tests.test_qml_eagle import press
from tests.test_qml_eagle_batch import gallery_servers
from tests.test_eagle_client import eagle_server
from tests.test_qml_favorites import click, item, wait


def test_history_pauses_active_batch_and_only_manual_actions_resume_retry_and_delete(gallery_servers, monkeypatch):
    env = gallery_servers
    blocked, release = Event(), Event()

    def hold_second(_item_id, url, _note, _offset, _limit):
        if url and url.endswith("/posts/102"):
            blocked.set()
            assert release.wait(8)

    env.remote.search_hook = hold_second
    engine, bridge = env.open_engine()
    session, root = bridge.parent(), engine.rootObjects()[0]
    panel = root.findChild(QObject, "eaglePanel")
    history = session.eagle_batch.history
    events = []
    session.eagle_runtime.progress.connect(lambda key, stage: events.append((key, stage)))
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        assert bridge.executeLatest() and wait(lambda: bridge.visibleCount == 3)
        click(root, item(root, "collectQueryEagle"))
        click(root, item(root, "chooseEagleBatchTarget"))
        assert wait(lambda: panel.property("opened"))
        press(root, panel, "refreshEagleButton")
        assert wait(lambda: session.eagle.ready)
        press(root, panel, "eagleFolder_folder:folder-A")
        press(root, panel, "closeEaglePanelButton")
        click(root, item(root, "confirmEagleBatch"))
        assert wait(blocked.is_set, 6500), (history.errorText, session.eagle_batch.progress, history.items)
        first_task = history.detail["key"]
        click(root, item(root, "eagleTaskAction_pause"))
        release.set()
        assert wait(lambda: "已暂停" in history.detail.get("progress", ""))
        assert len(env.remote.writes) == len(env.media.requests) == 1
        assert [stage for _, stage in events] == ["checking_file", "import_post"]
        assert len({key for key, _ in events}) == 1
    finally:
        release.set()
        close_m2_qml_test_engine(engine)

    env.remote.search_hook = None
    engine, bridge = env.open_engine()
    session, root = bridge.parent(), engine.rootObjects()[0]
    dialog = root.findChild(QObject, "eagleBatchDialog")
    history = session.eagle_batch.history
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        assert not session.eagle_runtime.thread_started and bridge.visibleCount == 0
        click(root, item(root, "openEagleTaskHistory"))
        assert wait(lambda: dialog.property("opened"))
        assert wait(lambda: len(history.tasks) == 1), history.errorText
        click(root, item(root, "eagleTask_" + first_task))
        assert history.detail["key"] == first_task and "已暂停" in history.detail["progress"]
        assert "Selected" in history.detail["target"] and "item-1" in history.items[0]["text"]
        assert not session.eagle_runtime.thread_started and len(env.media.requests) == len(env.remote.writes) == 1
        resume_calls = []
        original_resume = history.service.resume
        def resume(key, revision):
            resume_calls.append((key, revision))
            return original_resume(key, revision)
        monkeypatch.setattr(history.service, "resume", resume)
        def click_task_action(command):
            button = item(root, "eagleTaskAction_" + command)
            before = button.mapToScene(QPointF())
            frame = QSignalSpy(root.frameSwapped)
            root.update()
            assert frame.wait(2000)
            def receives_pointer():
                center = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
                QTest.mouseMove(root, center.toPoint())
                return button.isVisible() and button.isEnabled() and button.property("hovered")
            assert wait(receives_pointer), (command, before, button.mapToScene(QPointF()))
            click(root, button)

        click_task_action("resume")
        assert len(resume_calls) == 1
        assert wait(lambda: "采集结束" in history.detail.get("progress",""), 6500), (
            history.errorText, history.detail, history.items)
        assert "已处理 3 件" in history.detail["progress"] and "成功 1 件" in history.detail["progress"]
        assert len(env.media.requests) == 2 and len(env.remote.writes) == 1
        ids = []
        session.eagle_runtime.changed.connect(lambda: ids.append(session.eagle_runtime.active_request.post_import.post.id)
                                             if session.eagle_runtime.active_request else None)
        click_task_action("retry_failed")
        assert wait(lambda: bool(ids) and "采集结束" in history.detail.get("progress",""))
        assert set(ids) == {102}
        assert "失败" in history.items[1]["text"] and "此作品缺少原文件地址" in history.items[1]["text"], history.items
        assert history.service.current_record.items[1].error_code == "eagle_missing_original"
        click_task_action("delete")
        assert wait(lambda: root.findChild(QObject, "deleteEagleTaskDialog").property("opened"))
        click(root, item(root, "confirmDeleteEagleTask"))
        assert wait(lambda: not history.tasks and not history.detail["key"])
        assert len(env.remote.writes) == 1 and len(env.media.requests) == 2 and len(env.query.requests) == 1
        repo = EagleImportRepository(env.runtime.database)
        assert repo.find_by_post("library-A",103).item_id == repo.find_by_post("library-A",101).item_id == "item-1"
    finally:
        close_m2_qml_test_engine(engine)
