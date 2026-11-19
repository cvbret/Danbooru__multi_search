import json
import sqlite3
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import pytest

from danbooru_multi_search.app.tag_suggestions import TagSuggestionService
from danbooru_multi_search.core.favorites import FavoriteCandidate, FavoriteTagCategory
from danbooru_multi_search.danbooru.query_language import parse_query_expression
from danbooru_multi_search.danbooru.tag_index import TagIndexSnapshot
from danbooru_multi_search.danbooru.tag_types import TagSuggestion
from danbooru_multi_search.tasks import TaskQueueConfig
from danbooru_multi_search.ui.gallery import DanbooruPostListModel
from danbooru_multi_search.ui.query_state import M2QueryBridgeController
from danbooru_multi_search.ui.tag_picker import TagPickerController
from tests.test_favorite_controller import build, post
from tests.test_query_controller import _harness
from tests.test_tag_autocomplete import FakeNetworkManager, FakeReply, _wait_until


@pytest.fixture
def browser(tmp_path, monkeypatch, request):
    catalog_path = tmp_path / "official.sqlite3"
    monkeypatch.setattr("danbooru_multi_search.danbooru.official_catalog.CATALOG_PATH", catalog_path)
    option = getattr(request, "param", 0)
    if option == "large-catalog":
        with closing(sqlite3.connect(catalog_path)) as db, db:
            db.executescript("""
                CREATE TABLE tags(name TEXT PRIMARY KEY, category INT, post_count INT);
                CREATE INDEX tag_rank ON tags(category,post_count DESC,name);
                CREATE TABLE rating_tags(scope TEXT,name TEXT,PRIMARY KEY(scope,name));
            """)
            records = [(f"library_{i:03d}", 1, 1000-i) for i in range(620)]
            records.extend([("hatsune_miku", 4, 2500), ("touhou", 3, 3500), ("sky", 0, 4000)])
            db.executemany("INSERT INTO tags VALUES (?,?,?)", records)
            db.executemany("INSERT INTO rating_tags VALUES (?,?)",
                           [("adult", name) for name, _, _ in records] + [("general", "sky")])
    snapshot = tuple(TagSuggestion(name, category=code) for name, code in (
        ("sky", 0), ("flower", 0), ("hatsune_miku", 4), ("touhou", 3),
    )) + (TagSuggestion("kantoku", category=1, other_names=("kantoku_5th", "カントク", "5年目の放課後")),)
    if isinstance(option, int):
        snapshot += tuple(TagSuggestion(f"cached_{i}", category=0) for i in range(option))
    monkeypatch.setattr("danbooru_multi_search.ui.tag_picker.load_official_tags", lambda: snapshot)
    repository, favorites = build(tmp_path)
    network = FakeNetworkManager([])
    service = TagSuggestionService(
        "https://example.invalid", network_manager=network,
        queue_config=TaskQueueConfig(minimum_interval_seconds=0), connect_application_quit=False,
    )
    gallery = DanbooruPostListModel()
    picker = TagPickerController(repository, favorites, gallery, service)
    try:
        yield picker, service, gallery, favorites, repository, network
    finally:
        picker.shutdown()
        favorites.shutdown()


def test_snapshot_browses_four_categories_and_combines_checked_tags_before_network_use(browser):
    picker, service, _, _, _, network = browser
    assert not picker.selectedRows and not picker.expression
    for category, tag in (("general", "sky"), ("artist", "kantoku"), ("character", "hatsune_miku"), ("copyright", "touhou")):
        picker.setCategory(category)
        assert tag in [row["name"] for row in picker.rows]
        assert all(row["category"] == category for row in picker.rows)
        group = "all" if category == "general" else "exclude" if category == "artist" else "any"
        assert picker.toggleTag(tag, group)
    assert picker.expression == "sky AND (hatsune_miku OR touhou) AND NOT kantoku"
    assert parse_query_expression(picker.expression).normalized_text == picker.expression
    assert picker.toggleTag("kantoku", "all")
    assert picker.expression == "sky AND kantoku AND (hatsune_miku OR touhou)"
    assert picker.removeTag("touhou")
    assert picker.clearSelection() and not picker.expression
    assert picker.toggleTag("touhou", "exclude") and picker.noticeText
    assert not service.debounce_pending and not network.requests


def test_inline_suggestions_follow_latest_input_without_selecting_or_sending_requests(browser):
    picker, _, _, _, _, network = browser
    picker.setSection("artist")
    picker.setSuggestionText("flo")
    picker.setSuggestionText(" sky ")
    assert not picker.suggestionRows and picker.suggestionText == " sky "
    assert _wait_until(lambda: bool(picker.suggestionRows))
    assert [(r["name"], r["category"]) for r in picker.suggestionRows] == [("sky", "general")]
    assert picker.suggestionRows[0]["displayText"] == "sky（天空）"
    assert not picker.expression and not picker.selectedRows and not network.requests
    picker.setSuggestionText("カン")
    assert _wait_until(lambda: any(r["name"] == "kantoku" for r in picker.suggestionRows))
    picker.setSuggestionText("完全没有的名字")
    assert not picker.suggestionRows
    picker.stopSuggestions()
    assert not picker.suggestionText and not picker.suggestionRows and picker.section == "artist"


def test_local_tags_need_official_confirmation_but_saved_tags_remain_available(browser):
    picker, service, gallery, favorites, _, network = browser
    gallery.set_posts((post(),))
    assert favorites.set_tag("saved_fixture", FavoriteTagCategory.ARTIST, True, guard=lambda: True)
    picker.setCategory("artist")
    records = (TagSuggestion("kantoku", ("本地译名",), category=1),) + tuple(
        TagSuggestion(f"csv_{i:03d}", ("个人用语",), category=1) for i in range(30)
    )
    service.translation_store.replace_snapshot(TagIndexSnapshot.build(records))
    assert [r["name"] for r in picker.rows] == ["kantoku"]
    assert "本地译名" in picker.rows[0]["chinese"]
    rejected = FakeReply(b"[]")
    network.replies.append(rejected)
    picker.setSearchText("csv_")
    assert not picker.rows
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    rejected.finish()
    assert not picker.rows and not picker.hasMore and not picker.toggleTag("csv_000", "all")
    picker.setCategory("favorites")
    picker.setSearchText("")
    assert [r["name"] for r in picker.rows] == ["saved_fixture"]


def test_live_artist_preserves_snapshot_signature_and_wiki_alias(browser):
    picker, _, _, _, _, network = browser
    live = FakeReply(json.dumps([{
        "name": "kantoku", "category": 1, "post_count": 50,
        "artist": {"other_names": []}, "wiki_page": {"other_names": ["wiki alias", "カントク"]},
    }]).encode())
    network.replies.append(live)
    picker.setCategory("artist")
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    live.finish()
    row = picker.rows[0]
    assert row["source"] == "site" and row["postCount"] == 50
    assert row["otherNames"] == ["カントク", "5年目の放課後", "wiki alias", "kantoku_5th"]


def test_picker_and_existing_collection_use_same_persisted_stars(browser):
    picker, _, _, favorites, repository, _ = browser
    assert picker.setFavorite("sky", True)
    identity = FavoriteCandidate.for_tag("sky", FavoriteTagCategory.GENERAL).identity
    assert repository.get_by_identity(identity).tag_category is FavoriteTagCategory.GENERAL
    assert favorites.state(identity)["saved"]
    picker.setCategory("favorites")
    assert [(row["name"], row["favorite"]) for row in picker.rows] == [("sky", True)]
    assert favorites.set_tag("a_new_artist", FavoriteTagCategory.ARTIST, True, guard=lambda: True)
    assert picker.rows[0]["name"] == "a_new_artist" and picker.rows[0]["category"] == "artist"
    assert picker.toggleTag("a_new_artist", "any")
    assert picker.setFavorite("a_new_artist", False)
    assert picker.selectedRows[0]["favorite"] is False
    assert [row["name"] for row in picker.rows] == ["sky"]


def test_english_lookup_for_unlisted_artist_uses_category_and_cancels_stale_replies(browser):
    picker, service, _, _, _, manager = browser
    stale = FakeReply(b'[{"name":"stale_artist","category":1}]', finish_on_abort=False)
    reply = FakeReply(b'[{"name":"fresh_artist","category":1,"post_count":6}]')
    manager.replies.extend([stale, reply])
    picker.setCategory("artist")
    picker.setSearchText("sta")
    picker.resumeLookup()
    assert _wait_until(lambda: len(manager.requests) == 1)
    picker.setSearchText("fresh")
    assert stale.abort_count == 1
    stale.finish()
    assert _wait_until(lambda: len(manager.requests) == 2)
    parts = urlsplit(manager.requests[-1].url().toString())
    query = parse_qs(parts.query)
    assert parts.path == "/tags.json"
    assert query["search[name_matches]"] == ["fresh*"] and query["search[category]"] == ["1"]
    reply.finish()
    assert _wait_until(lambda: [row["name"] for row in picker.rows] == ["fresh_artist"])
    assert picker.toggleTag("fresh_artist", "all") and picker.expression == "fresh_artist"
    picker.setSearchText("later")
    picker.stopLookup()
    assert not service.debounce_pending
    picker.resumeLookup()
    assert service.debounce_pending


def test_opened_directory_reads_real_pages_in_order_and_deduplicates_changed_rank(browser):
    picker, _, _, _, _, network = browser
    page = [{"name": f"official_{n}", "category": 0, "post_count": 1000-n} for n in range(24)]
    first = FakeReply(json.dumps(page).encode())
    second = FakeReply(json.dumps([page[-1], {"name": "new_tag", "category": 0, "post_count": 4}]).encode())
    network.replies.extend([first, second])
    assert picker.rows[0]["source"] == "snapshot" and not network.requests
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    params = parse_qs(urlsplit(network.requests[0].url().toString()).query)
    assert params["search[order]"] == ["count"] and params["search[category]"] == ["0"]
    assert "search[name_matches]" not in params and "rating" not in str(params)
    assert params["only"] == ["name,category,post_count,wiki_page[other_names],artist[other_names]"]
    first.finish()
    assert picker.hasMore and [r["name"] for r in picker.rows] == [row["name"] for row in page]
    picker.showMore()
    assert _wait_until(lambda: len(network.requests) == 2)
    assert parse_qs(urlsplit(network.requests[1].url().toString()).query)["page"] == ["2"]
    second.finish()
    assert not picker.hasMore and len(picker.rows) == 25
    assert picker.rows[-1]["postCount"] == 4 and all(r["source"] == "site" for r in picker.rows)
    picker.stopLookup()
    picker.resumeLookup()
    assert not picker.lookupBusy


def test_foreign_name_search_keeps_official_aliases_separate_and_verifies_translation_hits(browser, monkeypatch):
    picker, service, _, _, _, network = browser
    monkeypatch.setattr(service.translation_store, "search_translations", lambda *a, **kw: (
        TagSuggestion("author_from_dictionary"), TagSuggestion("unconfirmed_spelling"),
    ))
    monkeypatch.setattr(service.translation_store, "chinese_names", lambda name: ("测试译名",) if name == "author_from_dictionary" else ())
    alias = FakeReply(json.dumps([{"name": "official_artist", "category": 1, "post_count": 75,
                                   "artist": {"other_names": ["测试译名"]},
                                   "wiki_page": {"other_names": ["テスト"]}}]).encode())
    verified = FakeReply(b'[{"name":"author_from_dictionary","category":1,"post_count":15}]')
    network.replies.extend([alias, verified])
    picker.setCategory("artist")
    picker.setSearchText("测试译名")
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    assert "search[artist][other_names_include_any]" in parse_qs(urlsplit(network.requests[0].url().toString()).query)
    alias.finish()
    assert _wait_until(lambda: len(network.requests) == 2)
    params = parse_qs(urlsplit(network.requests[1].url().toString()).query)
    assert params["search[name_normalize]"] == ["测试译名,author_from_dictionary,unconfirmed_spelling"]
    verified.finish()
    rows = {row["name"]: row for row in picker.rows}
    assert set(rows) == {"official_artist", "author_from_dictionary"}
    assert rows["official_artist"]["otherNames"] == ["测试译名", "テスト"]
    assert rows["official_artist"]["chinese"] == "" and rows["author_from_dictionary"]["chinese"] == "测试译名"


def test_artist_signature_dairi_survives_empty_dictionary_confirmation(browser, monkeypatch):
    picker, service, _, _, _, network = browser
    monkeypatch.setattr(service.translation_store, "search_translations", lambda *args, **kwargs: ())
    japanese = FakeReply(json.dumps([{
        "name": "dairi", "category": 1, "artist": {"other_names": ["はるか", "ダイリ", "dairi155"]},
    }]).encode())
    empty = FakeReply(b"[]")
    network.replies.extend([japanese, empty])
    picker.setCategory("artist")
    picker.setSearchText("ダイリ")
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    args = parse_qs(urlsplit(network.requests[0].url().toString()).query)
    assert args["search[artist][other_names_include_any]"] == ["ダイリ"]
    japanese.finish()
    assert _wait_until(lambda: len(network.requests) == 2)
    empty.finish()
    assert [row["name"] for row in picker.rows] == ["dairi"]
    assert picker.toggleTag("dairi", "all") and picker.expression == "dairi"


def test_network_failure_keeps_snapshot_and_retry_resumes_same_first_page(browser, monkeypatch):
    picker, _, _, _, _, network = browser
    monkeypatch.setattr("danbooru_multi_search.ui.tag_picker.official_tag_names_for_rating", lambda scope: frozenset({"flower"}))
    failed = FakeReply(b'{}', status=403)
    retried = FakeReply(b'[{"name":"official_result","category":0,"post_count":15}]')
    network.replies.extend([failed, retried])
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    failed.finish()
    assert _wait_until(lambda: picker.canRetryLookup)
    assert picker.rows[0]["source"] == "snapshot"
    picker.retryLookup()
    assert _wait_until(lambda: len(network.requests) == 2)
    assert network.requests[0].url() == network.requests[1].url()
    retried.finish()
    assert picker.rows[0]["source"] == "site" and not picker.canRetryLookup
    picker.setScope("adult")
    assert [row["name"] for row in picker.rows] == ["flower"] and not picker.lookupBusy


@pytest.mark.parametrize("browser", ["large-catalog"], indirect=True)
def test_library_browses_beyond_467_and_keeps_local_pages_after_site_response(browser):
    picker, _, _, _, _, network = browser
    picker.setSection("artist")
    assert len(picker.rows) == 24 and picker.rows[0]["name"] == "library_000"
    remote = FakeReply(b'[{"name":"fresh_artist","category":1,"post_count":1}]')
    network.replies.append(remote)
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    remote.finish()
    for _ in range(20):
        picker.showMore()
    assert len(picker.rows) == 504 and picker.rows[0]["name"] == "fresh_artist"
    assert len(network.requests) == 1 and picker.rows[-1]["name"] == "library_502"
    picker.stopLookup()
    picker.setSearchText("library_619")
    assert [row["name"] for row in picker.rows] == ["library_619"]
    assert picker.rows[0]["source"] == "snapshot" and picker.toggleTag("library_619", "all")
    picker.setSection("character")
    picker.setSearchText("初音未")
    assert [row["name"] for row in picker.rows] == ["hatsune_miku"]


@pytest.mark.parametrize("browser", ["large-catalog"], indirect=True)
def test_age_directory_uses_offline_evidence_and_expands_only_requested_metadata_page(browser):
    picker, _, _, _, _, network = browser
    picker.setSection("adult")
    picker.resumeLookup()
    assert picker.section == "adult" and picker.canExtendRating and not network.requests
    assert {row["category"] for row in picker.rows} == {"artist", "character", "copyright", "general"}
    for _ in range(3):
        picker.showMore()
    assert len(picker.rows) == 96 and not network.requests
    posts = [{"id": 500 - i, "rating": "e", "tag_string_general": "live_observation"} for i in range(24)]
    posts[-1].update(rating="g", tag_string_general="wrong_scope")
    first = FakeReply(json.dumps(posts).encode())
    second = FakeReply(b'[{"id":443,"rating":"e","tag_string_artist":"new_author"}]')
    network.replies.extend([first, second])
    picker.extendRating()
    assert _wait_until(lambda: len(network.requests) == 1)
    url = urlsplit(network.requests[0].url().toString())
    args = parse_qs(url.query)
    assert url.path == "/posts.json" and args["tags"] == ["rating:e"]
    assert set(args["only"][0].split(",")) == {
        "id", "rating", "tag_string_general", "tag_string_artist", "tag_string_copyright", "tag_string_character",
    }
    first.finish()
    assert picker.rows[0]["name"] == "live_observation" and picker.canExtendRating
    assert not any(row["name"] == "wrong_scope" for row in picker.rows)
    picker.extendRating()
    assert _wait_until(lambda: len(network.requests) == 2)
    assert parse_qs(urlsplit(network.requests[1].url().toString()).query)["page"] == ["b477"]
    second.finish()
    assert not picker.canExtendRating and picker.rows[0]["name"] == "new_author"
    picker.setSection("all_ages")
    assert [row["name"] for row in picker.rows] == ["sky"]
    picker.setSection("adult")
    assert picker.rows[0]["name"] == "new_author" and len(network.requests) == 2


@pytest.mark.parametrize("browser", [51], indirect=True, ids=["53-cached-tags"])
def test_snapshot_can_page_during_failure_without_retry_and_live_paging_recovers(browser):
    picker, _, _, _, _, network = browser
    failed = FakeReply(b"{}", status=403)
    page = [{"name": f"live_{i}", "category": 0} for i in range(24)]
    first = FakeReply(json.dumps(page).encode())
    second = FakeReply(b'[{"name":"last","category":0}]')
    network.replies.extend([failed, first, second])
    picker.resumeLookup()
    assert _wait_until(lambda: len(network.requests) == 1)
    assert picker.lookupBusy and picker.hasMore and len(picker.rows) == 24
    picker.showMore()
    assert len(picker.rows) == 48 and len(network.requests) == 1
    failed.finish()
    assert _wait_until(lambda: picker.canRetryLookup)
    assert picker.hasMore
    picker.showMore()
    assert len(picker.rows) == 53 and not picker.hasMore and picker.canRetryLookup
    picker.showMore()
    assert len(network.requests) == 1
    picker.retryLookup()
    assert _wait_until(lambda: len(network.requests) == 2)
    assert not picker.hasMore and network.requests[0].url() == network.requests[1].url()
    first.finish()
    assert len(picker.rows) == 24 and picker.hasMore and not picker.canRetryLookup
    picker.showMore()
    assert _wait_until(lambda: len(network.requests) == 3)
    assert parse_qs(urlsplit(network.requests[-1].url().toString()).query)["page"] == ["2"]
    second.finish()
    assert len(picker.rows) == 25 and not picker.hasMore


def test_picker_follows_existing_draft_history_and_preserves_handwritten_expressions(browser):
    picker = browser[0]
    harness = _harness()
    bridge = M2QueryBridgeController(harness.controller)
    try:
        assert bridge.applyAdvancedText("sky AND (flower OR cat) AND NOT rain")
        history = bridge.draft_definition
        picker.bindQuery(bridge)
        assert [(r["name"], r["group"]) for r in picker.selectedRows] == [
            ("sky", "all"), ("flower", "any"), ("cat", "any"), ("rain", "exclude"),
        ]
        edits = []
        bridge.draftEdited.connect(lambda: edits.append(True))
        assert picker.removeTag("sky") and bridge.advancedText == "(flower OR cat) AND NOT rain"
        assert len(edits) == 1
        assert bridge.loadDraftDefinition(history)
        assert picker.expression == bridge.advancedText and picker.selectedRows[0]["name"] == "sky"
        assert bridge.loaded_history_definition == history
        assert bridge.applyAdvancedText("(sky AND dog) OR flower")
        handwritten = bridge.advancedText
        assert not picker.simpleEditable and not picker.selectedRows
        assert not picker.toggleTag("sky", "all") and not picker.clearSelection()
        assert bridge.advancedText == handwritten
        assert not bridge.applyAdvancedText("sky AND (")
        assert not picker.simpleEditable and not picker.removeTag("sky") and bridge.advancedText == "sky AND ("
        assert picker.resetToPicker() and picker.simpleEditable
        assert bridge.visualEditingEnabled and bridge.advancedText == bridge.canonicalExpression == ""
        assert not bridge.discardInvalidText()
        assert picker.toggleTag("sky", "exclude") and picker.simpleEditable
        assert picker.expression == bridge.advancedText == "NOT sky"
        assert picker.toggleTag("flower", "all") and bridge.advancedText == "flower AND NOT sky"
        assert bridge.visualEditingEnabled
        assert picker.clearSelection() and bridge.advancedText == bridge.canonicalExpression == ""
    finally:
        bridge.beginClosing()
        bridge.detach()
        harness.controller.shutdown()
        harness.queue.shutdown()


@pytest.mark.parametrize("mode", ["latest", "rank"])
def test_loading_tagless_history_clears_old_text_and_checked_tags(browser, mode):
    from danbooru_multi_search.danbooru.query_definition import QueryMode
    from tests.test_m2_session_state import _definition

    picker = browser[0]
    harness = _harness()
    bridge = M2QueryBridgeController(harness.controller)
    try:
        picker.bindQuery(bridge)
        assert bridge.applyAdvancedText("sky")
        assert [row["name"] for row in picker.selectedRows] == ["sky"]
        definition = _definition(None, mode=QueryMode(mode))
        assert bridge.loadDraftDefinition(definition)
        assert bridge.loaded_history_definition == definition
        assert bridge.advancedText == bridge.canonicalExpression == ""
        assert not picker.selectedRows and not picker.expression
        assert not harness.factory.attempts
    finally:
        bridge.beginClosing()
        bridge.detach()
        harness.controller.shutdown()
        harness.queue.shutdown()
