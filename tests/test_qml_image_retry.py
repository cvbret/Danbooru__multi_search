import base64
from dataclasses import replace
from time import monotonic

import pytest
from PySide6.QtTest import QTest
from danbooru_multi_search.ui import image_retry

from tests.m2_qml_harness import close_m2_qml_test_engine, create_m2_qml_test_engine
from tests.test_eagle_client import ServerResponse, eagle_server
from tests.test_favorite_controller import APPLICATION, IMAGE, post
from tests.test_qml_favorites import click, find, item, wait
from tests.test_image_cache import image_server
from tests.test_qml_pool_reader import start_reader


def address(server):
    return server.base_url.split("/api/")[0] + "/picture.png?version=2"


def unavailable(wait_for=None):
    headers = {"Retry-After": str(wait_for)} if wait_for is not None else {}
    return ServerResponse(b"unavailable", status=503, headers=headers)


def image():
    return ServerResponse(base64.b64decode(IMAGE.split(",")[1]), headers={"Content-Type": "image/png"})


def test_thumbnail_transient_wait_keeps_url_and_recovers_after_default_delay(eagle_server):
    server = eagle_server(unavailable(), image())
    engine, bridge = create_m2_qml_test_engine(APPLICATION, danbooru_base_url="https://example.invalid")
    root = engine.rootObjects()[0]
    try:
        bridge.postsModel.set_posts((post(url=address(server)),))
        assert wait(lambda: "等待第 1/3" in item(root, "thumbnailRetryStatus_1").property("text"))
        started = monotonic()
        assert wait(lambda: len(server.requests) == 2, 3500)
        assert monotonic() - started >= 1.7
        card = item(root, "postCard_1")
        assert wait(lambda: not card.property("thumbnailLoading") and not card.property("thumbnailFailed")
                    and item(root, "thumbnail_1").property("implicitWidth") == 1)
        assert [request.path for request in server.requests] == ["/picture.png?version=2"] * 2
    finally:
        close_m2_qml_test_engine(engine)


def test_two_visible_cards_share_one_retry_get_even_with_no_store(image_server):
    server = image_server(status=503, cache_control="no-store", body=image().body)
    engine, bridge = create_m2_qml_test_engine(APPLICATION, danbooru_base_url="https://example.invalid")
    root = engine.rootObjects()[0]
    try:
        bridge.postsModel.set_posts((post(1, url=server.url), post(2, url=server.url)))
        assert wait(lambda: all("等待第 1/3" in item(root, f"thumbnailRetryStatus_{i}").property("text")
                                for i in (1, 2)))
        initial = len(server.paths)
        server._server.status = 200
        assert wait(lambda: all((photo := find(root, f"thumbnail_{i}")) and photo.property("implicitWidth") == 1
                                for i in (1, 2)), 3500)
        assert len(server.paths) == initial + 1
    finally:
        close_m2_qml_test_engine(engine)


@pytest.mark.parametrize("action", ["replace", "hide", "clear", "shutdown"])
def test_leaving_thumbnail_wait_does_not_start_another_get(eagle_server, action):
    server = eagle_server(unavailable(1), image())
    engine, bridge = create_m2_qml_test_engine(APPLICATION, danbooru_base_url="https://example.invalid")
    root = engine.rootObjects()[0]
    try:
        bridge.postsModel.set_posts((post(url=address(server)),))
        assert wait(lambda: "等待第" in item(root, "thumbnailRetryStatus_1").property("text"))
        policy = engine.rootContext().contextProperty("imageCacheController")
        if action == "replace":
            bridge.postsModel.set_posts((post(2),))
        elif action == "hide":
            click(root, item(root, "favoritesNavigationButton"))
        elif action == "clear":
            policy.clearCache()
        else:
            policy.shutdown()
        QTest.qWait(1150)
        assert len(server.requests) == 1
    finally:
        close_m2_qml_test_engine(engine)


@pytest.mark.parametrize(("retry_after", "expected"), [(0, [0, 0, 0]), (None, [2, 4, 8])])
def test_detail_exhausts_three_transient_retries_then_falls_back(eagle_server, monkeypatch, retry_after, expected):
    delays = []
    calculate = image_retry.bounded_retry_delay

    def short_wait(*args, **kwargs):
        delays.append(calculate(*args, **kwargs))
        return 0.02

    monkeypatch.setattr(image_retry, "bounded_retry_delay", short_wait)
    server = eagle_server(*(unavailable(retry_after) for _ in range(5)))
    engine, bridge = create_m2_qml_test_engine(APPLICATION, danbooru_base_url="https://example.invalid")
    session = bridge.parent()
    try:
        bridge.postsModel.set_posts((replace(post(), large_file_url=address(server), file_url=None),))
        assert session.detail_navigation.openBrowsePost(0, 0.0, 0, 800., 600., 1280., 800.)
        assert wait(lambda: session.detail_controller.mediaState == "success")
        assert session.detail_controller.actualQualityText == "预览图"
        assert len(server.requests) == 4
        assert delays == expected
    finally:
        close_m2_qml_test_engine(engine)


def test_continuous_reader_recovers_page_without_changing_position(eagle_server):
    server = eagle_server(unavailable(1), image())
    engine, root, _, session, _ = start_reader(variants={1: {"large_file_url": address(server)}}, identifiers=(1, 2))
    try:
        assert wait(lambda: "等待第" in item(root, "readerPageNotice_1").property("text"))
        assert wait(lambda: session.pool_reader._media[1].mediaState == "success", 3000)
        assert session.pool_reader.currentPage == 1 and len(server.requests) == 2
    finally:
        close_m2_qml_test_engine(engine)


@pytest.mark.parametrize("recovers", [True, False])
def test_reader_animations_share_wait_and_reject_http_error_bodies(image_server, monkeypatch, recovers):
    gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
    server = image_server(status=503, body=gif, content_type="image/gif", cache_control="no-store")
    changes = {"large_file_url": server.url, "file_url": None, "file_ext": "gif", "image_width": 800, "image_height": 100}
    rounds = []

    def short_wait(_retry_after, *, retry_number, **_):
        rounds.append(retry_number)
        return 0.15

    monkeypatch.setattr(image_retry, "bounded_retry_delay", short_wait)
    engine, root, _, session, _ = start_reader(variants={1: changes, 2: changes}, identifiers=(1, 2))
    try:
        assert wait(lambda: all("等待第" in item(root, f"readerPageNotice_{i}").property("text") for i in (1, 2)))
        assert all(session.pool_reader._media[i].mediaState != "success" for i in (1, 2))
        if recovers:
            server._server.status = 200
        assert wait(lambda: all(session.pool_reader._media[i].mediaState == "success" for i in (1, 2)), 3500), (
            rounds, server.paths, [(media.mediaUrl, media.mediaState, media.mediaMessage)
                                  for media in session.pool_reader._media.values()],
        )
        expected_rounds = [1] if recovers else [1, 2, 3]
        assert rounds == expected_rounds
        assert len(server.paths) == 2 * (1 + len(expected_rounds))
        for media in session.pool_reader._media.values():
            assert (media.mediaUrl == server.url) == recovers
    finally:
        close_m2_qml_test_engine(engine)
