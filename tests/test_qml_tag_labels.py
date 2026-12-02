"""Use the desktop's actual tag directory, picker and favorites with controlled metadata."""

import json

from PySide6.QtCore import Qt
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtTest import QTest

from danbooru_multi_search.app.bootstrap import initialize_runtime
from danbooru_multi_search.core.favorites import FavoriteCandidate, FavoriteTagCategory
from danbooru_multi_search.danbooru.tag_index import TagIndexSnapshot
from danbooru_multi_search.danbooru.tag_types import TagSuggestion
from tests.m2_qml_harness import create_m2_qml_test_engine, close_m2_qml_test_engine
from tests.test_eagle_client import ServerResponse, eagle_server
from tests.test_favorite_controller import APPLICATION
from tests.test_qml_favorites import click, find, item, wait


def directory_window(tmp_path, make_server):
    records = [
        {"name": "cat", "category": 0, "post_count": 10, "wiki_page": {"other_names": ["ねこ"]}},
        {"name": "untranslated_fixture", "category": 0, "post_count": 2,
         "wiki_page": {"other_names": ["テスト", "原名", "test alias"]}},
    ]
    response = ServerResponse(json.dumps(records).encode(), headers={"Content-Type": "application/json"})
    server = make_server(response, response)
    network = QNetworkAccessManager()
    engine, bridge = create_m2_qml_test_engine(
        APPLICATION, runtime=initialize_runtime(tmp_path), danbooru_base_url=server.base_url.split("/api/")[0],
        network_manager=network, tag_directory_network=network,
    )
    return engine, bridge, server


def test_official_tag_labels_follow_selection_favorites_and_translation_changes(tmp_path, eagle_server):
    engine, bridge, server = directory_window(tmp_path, eagle_server)
    root = engine.rootObjects()[0]
    session = bridge.parent()
    picker = engine.rootContext().contextProperty("tagPicker")
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        session.translation_store.replace_snapshot(TagIndexSnapshot.build((TagSuggestion("cat", ("家猫",), 10, 0),)))
        assert not server.requests
        click(root, item(root, "openTagLibraryButton"))
        assert wait(lambda: any(row["key"] == "untranslated_fixture" for row in picker.rows))
        assert item(root, "chooseTag_cat").property("text") == "cat（家猫）"
        assert item(root, "tagAliases_cat").property("text") == "站点别名：ねこ（家猫）"
        unknown = next(row for row in picker.rows if row["key"] == "untranslated_fixture")
        assert unknown["displayText"] == "untranslated_fixture（暂无中文译名）" and not unknown["chinese"]
        assert unknown["otherNames"] == ["テスト", "原名", "test alias"]
        assert item(root, "tagAliases_untranslated_fixture").property("text") == (
            "站点别名：テスト（暂无中文译名）、原名、test alias（暂无中文译名）"
        )
        assert item(root, "chooseTag_untranslated_fixture").property("text") == unknown["displayText"]
        click(root, item(root, "chooseTag_cat"))
        assert bridge.advancedText == "cat"
        click(root, item(root, "starTag_cat"))
        click(root, item(root, "tagSection_favorites"))
        assert picker.category == "favorites" and item(root, "chooseTag_cat").property("text") == "cat（家猫）"
        identity = FavoriteCandidate.for_tag("cat", FavoriteTagCategory.GENERAL).identity
        saved = session.favorite_controller._repository.get_by_identity(identity)
        assert saved.identity.object_key == "cat"
        click(root, item(root, "closeTagLibrary"))
        assert "cat（家猫）" in item(root, "selectedTag_cat").property("text")
        click(root, item(root, "favoritesNavigationButton"))
        kind_filter = item(root, "favoriteKindFilter")
        assert kind_filter.property("currentValue") == "post"
        assert kind_filter.property("currentText") == "图片"
        assert session.favorite_collection.totalCount == 0
        assert kind_filter.setProperty("currentValue", "general")
        kind_filter.activated.emit(kind_filter.property("currentIndex"))
        key = f"favoriteObjectName_{saved.id}"
        assert wait(lambda: find(root, key) is not None)
        assert item(root, key).property("text") == "cat（家猫）"
        session.translation_store.replace_snapshot(TagIndexSnapshot.build((TagSuggestion("cat", ("猫咪",), 10, 0),)))
        assert wait(lambda: item(root, key).property("text") == "cat（猫咪）")
        assert server.requests and all(req.path.startswith("/tags.json?") for req in server.requests)
    finally:
        close_m2_qml_test_engine(engine)


def test_opening_age_sample_uses_tag_metadata_and_leaves_work_rating_unchanged(tmp_path, eagle_server):
    engine, bridge, server = directory_window(tmp_path, eagle_server)
    root = engine.rootObjects()[0]
    picker = engine.rootContext().contextProperty("tagPicker")
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        rating = bridge.draftFormValues["rating"]
        click(root, item(root, "openTagLibraryButton"))
        grid = item(root, "tagPickerRows")
        assert grid.width() >= 2 * grid.property("cellWidth") and grid.height() > 240
        for section in ("adult", "all_ages"):
            tab = item(root, "tagSection_" + section)
            click(root, tab)
            assert wait(lambda: picker.section == section)
            assert tab.property("checked") and grid.property("count") > 0
            assert item(root, "tagPickerSource").property("text").strip()
            assert bridge.draftFormValues["rating"] == rating
            assert not bridge.advancedText
        click(root, item(root, "tagSection_artist"))
        assert picker.section == "artist"
        assert all(req.path.startswith("/tags.json?") for req in server.requests)
    finally:
        close_m2_qml_test_engine(engine)
