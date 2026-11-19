from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QGuiApplication, QInputMethodEvent
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtTest import QTest

from tests.m2_qml_harness import create_m2_qml_test_engine, close_m2_qml_test_engine
from tests.test_eagle_client import ServerResponse, eagle_server
from tests.test_favorite_controller import APPLICATION
from tests.test_qml_favorites import click, item, wait
from tests.test_qml_browse_paging import _page


def commit_text(field, text):
    event = QInputMethodEvent()
    event.setCommitString(text)
    QGuiApplication.sendEvent(field, event)
    APPLICATION.processEvents()


@pytest.mark.parametrize(("width", "word", "press_button"), [
    (820, "长发", False),
    (1280, "long_ha", True),
])
def test_enter_or_button_searches_original_word_with_suggestions_visible(eagle_server, width, word, press_button):
    server = eagle_server(ServerResponse(b"[]", headers={"Content-Type": "application/json"}))
    network = QNetworkAccessManager()
    engine, bridge = create_m2_qml_test_engine(
        APPLICATION, danbooru_base_url=server.base_url.split("/api/")[0],
        network_manager=network, tag_directory_network=network,
    )
    root = engine.rootObjects()[0]
    try:
        root.setWidth(width)
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        field = item(root, "workSearchInput")
        assert field.isVisible() and not item(root, "tagLibrary").property("opened")
        click(root, field)
        commit_text(field, "long_ha")
        assert wait(lambda: item(root, "similarTagList").isVisible())
        QGuiApplication.sendEvent(field, QInputMethodEvent("lan", []))
        assert field.property("inputMethodComposing")
        QTest.keyClick(root, Qt.Key.Key_Return)
        assert not server.requests
        QGuiApplication.sendEvent(field, QInputMethodEvent("", []))
        QTest.keyClick(root, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        commit_text(field, word)
        assert field.property("text") == word and not field.property("inputMethodComposing")
        similar = item(root, "similarTagList")
        assert wait(lambda: similar.isVisible() and similar.property("count") > 0)
        assert not server.requests
        if press_button:
            QTest.keyClick(root, Qt.Key.Key_Down)
            click(root, item(root, "searchButton"))
        else:
            QTest.keyClick(root, Qt.Key.Key_Return)
        assert wait(lambda: bridge.queryState == "complete"), item(root, "workSearchFeedback").property("text")
        assert len(server.requests) == 1
        request = urlsplit(server.requests[0].path)
        assert request.path == "/posts.json" and parse_qs(request.query)["limit"] == ["50"]
        assert parse_qs(request.query)["tags"] == [word]
        assert field.property("text") == word
        assert not item(root, "tagLibrary").property("opened")
    finally:
        close_m2_qml_test_engine(engine)


def test_library_favorites_and_browsing_keep_unsubmitted_work_search_unchanged(eagle_server):
    server = eagle_server(ServerResponse(b"denied", status=403))
    network = QNetworkAccessManager()
    engine, bridge = create_m2_qml_test_engine(
        APPLICATION, danbooru_base_url=server.base_url.split("/api/")[0],
        network_manager=network, tag_directory_network=network,
    )
    root = engine.rootObjects()[0]
    picker = engine.rootContext().contextProperty("tagPicker")
    try:
        root.setWidth(820)
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        field = item(root, "workSearchInput")
        click(root, field)
        commit_text(field, "长头发")
        click(root, item(root, "openTagLibraryButton"))
        assert wait(lambda: item(root, "tagLibrary").property("opened"))
        grid = item(root, "tagPickerRows")
        assert grid.width() >= 2 * grid.property("cellWidth") and grid.height() > 225
        assert wait(lambda: picker.canRetryLookup and grid.property("count") > 0)
        for section in ("copyright", "character", "artist", "all_ages", "adult"):
            click(root, item(root, "tagSection_" + section))
            assert picker.section == section and grid.property("count") > 0
        count = grid.property("count")
        click(root, item(root, "moreLibraryTags"))
        assert grid.property("count") > count
        selected = picker.rows[0]["key"]
        click(root, item(root, "starTag_" + selected))
        click(root, item(root, "tagSection_favorites"))
        assert any(row["key"] == selected for row in picker.rows)
        click(root, item(root, "closeTagLibrary"))
        assert wait(lambda: not item(root, "tagLibrary").property("opened"))
        assert field.property("text") == "长头发"
        assert not picker.selectedRows and not bridge.advancedText
        assert all(urlsplit(request.path).path == "/tags.json" for request in server.requests)
        assert bridge.queryState == "idle"
    finally:
        close_m2_qml_test_engine(engine)


@pytest.mark.parametrize("by_keyboard", [False, True])
def test_explicit_similar_tag_searches_canonical_name_once(eagle_server, by_keyboard):
    server = eagle_server(_page(0, 0))
    network = QNetworkAccessManager()
    engine, bridge = create_m2_qml_test_engine(
        APPLICATION, danbooru_base_url=server.base_url.split("/api/")[0],
        network_manager=network, tag_directory_network=network,
    )
    root = engine.rootObjects()[0]
    picker = engine.rootContext().contextProperty("tagPicker")
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        field = item(root, "workSearchInput")
        click(root, field)
        commit_text(field, "长发")
        assert wait(lambda: bool(picker.suggestionRows))
        first = picker.suggestionRows[0]
        assert first["name"] != "长发"
        if by_keyboard:
            QTest.keyClick(root, Qt.Key.Key_Down)
            QTest.keyClick(root, Qt.Key.Key_Return)
        else:
            choice = item(root, "similarTag_" + first["name"])
            assert wait(lambda: (
                choice.isVisible() and choice.width() > 0 and item(root, "similarTagList").height() >= choice.height()
                and choice.mapToScene(QPointF(0, 0)).y() >= field.mapToScene(QPointF(0, field.height())).y()
            ))
            click(root, choice)
        assert wait(lambda: bridge.queryState == "complete")
        assert len(server.requests) == 1
        assert parse_qs(urlsplit(server.requests[0].path).query)["tags"] == [first["name"]]
        assert field.property("text") == first["name"]
        assert not item(root, "similarTagList").isVisible()
    finally:
        close_m2_qml_test_engine(engine)


def test_gallery_pages_original_query_and_unknown_word_still_reaches_site(eagle_server):
    server = eagle_server(_page(0, 50), _page(50, 1), _page(0, 0))
    network = QNetworkAccessManager()
    engine, bridge = create_m2_qml_test_engine(
        APPLICATION, danbooru_base_url=server.base_url.split("/api/")[0],
        network_manager=network, tag_directory_network=network,
    )
    root = engine.rootObjects()[0]
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        field = item(root, "workSearchInput")
        click(root, field)
        commit_text(field, "cat")
        QTest.keyClick(root, Qt.Key.Key_Return)
        assert wait(lambda: bridge.visibleCount == 50 and bridge.canLoadMore)
        click(root, item(root, "loadMoreWorksButton"))
        assert wait(lambda: bridge.visibleCount == 51)
        pages = [parse_qs(urlsplit(req.path).query) for req in server.requests]
        assert [page["page"] for page in pages] == [["1"], ["2"]]
        assert all(page["limit"] == ["50"] and page["tags"] == ["cat"] for page in pages)

        click(root, field)
        QTest.keyClick(root, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        commit_text(field, "溟霂霁")
        QTest.keyClick(root, Qt.Key.Key_Return)
        assert wait(lambda: len(server.requests) == 3 and bridge.queryState == "complete")
        assert field.property("text") == "溟霂霁"
        assert parse_qs(urlsplit(server.requests[-1].path).query)["tags"] == ["溟霂霁"]
    finally:
        close_m2_qml_test_engine(engine)
