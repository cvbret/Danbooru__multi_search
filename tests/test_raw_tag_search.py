import json
from urllib.parse import parse_qs, urlsplit

import pytest

from danbooru_multi_search.core.favorites import FavoriteCandidate, FavoriteTagCategory
from danbooru_multi_search.danbooru.autocomplete import replace_query_tag_fragment
from danbooru_multi_search.danbooru.query_language import format_tag_name, parse_query_expression
from danbooru_multi_search.danbooru.query_execution import DanbooruMultiBranchExecutor
from danbooru_multi_search.storage.checkpoint_serialization import decode_checkpoint, encode_checkpoint
from danbooru_multi_search.storage.database import Database
from danbooru_multi_search.storage.favorites import FavoriteRepository
from danbooru_multi_search.storage.history import HistoryRepository
from danbooru_multi_search.tasks import BoundedTaskQueue, TaskQueueConfig
from danbooru_multi_search.ui.query_controller import DanbooruM2QueryController
from danbooru_multi_search.ui.query_state import M2QueryBridgeController
from tests.test_query_execution import FakeReply, ManualClock, ManualScheduler, _search_row
from tests.test_tag_picker import browser


@pytest.fixture
def raw_browser(browser):
    picker = browser[0]
    replies = []

    class Manager:
        def __init__(self):
            self.requests = []

        def get(self, request):
            self.requests.append(request)
            return replies[len(self.requests) - 1]

    clock, manager = ManualClock(), Manager()
    scheduler = ManualScheduler(clock)
    queue = BoundedTaskQueue(TaskQueueConfig(minimum_interval_seconds=0, max_retries=0), clock=clock, scheduler=scheduler)
    executor = DanbooruMultiBranchExecutor("https://example.invalid", task_queue=queue, network_manager=manager,
                                         clock=clock, scheduler=scheduler)
    core = DanbooruM2QueryController("https://example.invalid", executor=executor)
    bridge = M2QueryBridgeController(core)
    picker.bindQuery(bridge)
    try:
        yield picker, bridge, core, manager, replies, scheduler
    finally:
        core.shutdown()
        bridge.detach()
        queue.shutdown()


def _reply(rows):
    return FakeReply(json.dumps(rows, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize("word", ["蓝眼睛", "カントク", "not_in_any_dictionary_2028", ":)", "(╯°□°）╯", ":D", "C++", "A&B", 'a"b', "Straße"])
def test_raw_word_reaches_posts_request_and_normal_result_filter_without_translation(raw_browser, word):
    picker, bridge, core, manager, replies, scheduler = raw_browser
    row = _search_row(1)
    row["tag_string_general"] = word.lower()
    replies.append(_reply([row]))
    assert picker.searchRawQuery(word)
    scheduler.run_ready()
    encoded = bytes(manager.requests[0].url().toEncoded()).decode("ascii")
    sent = parse_qs(urlsplit(encoded).query)
    assert sent["tags"] == [word.lower()] and sent["limit"] == ["50"]
    assert picker.rawQueryText == word and not picker.rawQueryNotice
    replies[0].finished.emit()
    assert bridge.queryState == "complete" and bridge.visibleCount == 1 and not bridge.errorText
    assert core.posts_model.posts[0].general_tags == (word.lower(),)
    checkpoint = decode_checkpoint(encode_checkpoint(core.capture_checkpoint()))
    assert checkpoint == core.capture_checkpoint()


@pytest.mark.parametrize("word", ["蓝眼睛", ":)", "(╯°□°）╯"])
def test_literal_word_round_trips_history_favorite_and_editor_completion(tmp_path, raw_browser, word):
    picker, bridge, core, _manager, replies, scheduler = raw_browser
    replies.append(_reply([]))
    assert picker.searchRawQuery(word)
    scheduler.run_ready()
    replies[0].finished.emit()
    database = Database(tmp_path / "raw-words.sqlite3")
    database.initialize()
    history = HistoryRepository(database)
    record = history.record_accepted_definition(definition=core.definition, display_text=word, page=1, count_tag_usage=True)
    assert history.get_query(record.id).definition == core.definition
    repository = FavoriteRepository(database)
    saved = repository.add_favorite(FavoriteCandidate.for_tag(word, FavoriteTagCategory.GENERAL))
    assert repository.get_favorite(saved.id).identity.object_key == word.lower()
    replacement = replace_query_tag_fragment("sk", 2, word)
    assert parse_query_expression(replacement.text).root.name == word.lower()
    assert bridge.loadDraftDefinition(history.get_query(record.id).definition)
    assert bridge.canonicalExpression == format_tag_name(word)


def test_spaces_are_separate_terms_and_raw_replacement_keeps_explicit_groups(raw_browser):
    picker, bridge, core, manager, replies, scheduler = raw_browser
    replies.extend((_reply([]), _reply([])))
    assert bridge.applyAdvancedText("sky AND (hatsune_miku OR touhou) AND NOT flower")
    assert picker.searchRawQuery("blue eyes")
    assert "blue AND eyes" in core.definition.normalized_expression
    assert "blue_eyes" not in core.definition.normalized_expression
    assert {row["name"] for row in picker.selectedRows} == {"sky", "hatsune_miku", "touhou", "flower"}
    assert picker.searchRawQuery("new-raw-word")
    assert "blue" not in core.definition.normalized_expression and "new-raw-word" in core.definition.normalized_expression
    picker.setRawQueryText("")
    assert bridge.canonicalExpression == "sky AND (hatsune_miku OR touhou) AND NOT flower"


def test_empty_and_control_input_cannot_become_an_unfiltered_request(raw_browser):
    picker, bridge, core, manager, replies, scheduler = raw_browser
    for text in ("", " \t", "cat\x00", "cat\u200b", "-cat", "order:score"):
        assert not picker.searchRawQuery(text)
        assert picker.rawQueryNotice
    scheduler.run_ready()
    assert not manager.requests and core.operation_id is None


def test_unsubmitted_raw_word_survives_library_changes_and_is_combined_on_submit(raw_browser):
    picker, bridge, core, _manager, replies, scheduler = raw_browser
    picker.setRawQueryText("未收录原词")
    assert picker.toggleTag("sky", "all") and picker.rawQueryText == "未收录原词"
    assert picker.toggleTag("flower", "exclude") and picker.rawQueryText == "未收录原词"
    assert picker.removeTag("sky") and picker.rawQueryText == "未收录原词"
    replies.append(_reply([]))
    assert picker.searchRawQuery(picker.rawQueryText)
    assert core.definition.normalized_expression == "NOT flower AND 未收录原词"
    picker.setRawQueryText("")
    assert picker.rawQueryText == "" and not bridge.canExecuteStandard
    assert not picker.searchRawQuery("")


def test_external_history_clears_raw_draft_and_complex_conditions_are_protected(raw_browser):
    from tests.test_m2_session_state import _definition

    picker, bridge, core, manager, _replies, scheduler = raw_browser
    picker.setRawQueryText("未提交原词")
    definition = _definition("sky")
    assert bridge.loadDraftDefinition(definition)
    assert picker.rawQueryText == "" and bridge.loaded_history_definition is definition
    assert bridge.applyAdvancedText("sky OR (flower AND touhou)")
    expression = bridge.canonicalExpression
    assert not picker.searchRawQuery("任意原词")
    assert bridge.canonicalExpression == expression and picker.rawQueryNotice
    assert core.operation_id is None and not manager.requests


def test_raw_word_failure_retry_refresh_and_next_50_keep_same_literal_and_rating(raw_browser):
    picker, bridge, core, manager, replies, scheduler = raw_browser
    form = bridge.draftFormValues
    form["rating"] = "general"
    assert bridge.updateDraftForm(form)
    rows = [_search_row(i + 1) for i in range(50)]
    for row in rows:
        row["tag_string_general"] = ":)"
    replies.extend((_reply({}), _reply(rows), _reply([]), _reply([])))
    assert picker.searchRawQuery(":)")
    scheduler.run_ready()
    replies[0].finished.emit()
    assert bridge.canRetry and bridge.retryFailedPage()
    scheduler.run_ready()
    replies[1].finished.emit()
    assert bridge.visibleCount == 50 and bridge.canLoadMore
    assert bridge.loadMore()
    scheduler.run_ready()
    replies[2].finished.emit()
    assert bridge.refresh()
    scheduler.run_ready()
    assert [parse_qs(urlsplit(bytes(request.url().toEncoded()).decode()).query)["page"] for request in manager.requests] == [["1"], ["1"], ["2"], ["1"]]
    assert all(parse_qs(urlsplit(bytes(request.url().toEncoded()).decode()).query)["tags"] == [":) rating:g"] for request in manager.requests)
