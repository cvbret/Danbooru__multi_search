from inspect import signature
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEventLoop, QObject, QTimer, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply

from danbooru_multi_search.app.download_manager import PersistentDownloadManager
from danbooru_multi_search.danbooru.client import DEFAULT_TIMEOUT_MS, QtPostsRequestAttempt, build_posts_request
from danbooru_multi_search.danbooru.download import _QtDownloadAttempt, build_media_request
from danbooru_multi_search.danbooru.http_diagnostics import ReplyDiagnostics, read_reply_diagnostics
from danbooru_multi_search.danbooru.pools import _QtPoolRequestAttempt, build_pool_request
from danbooru_multi_search.danbooru.tags import QtTagsRequestAttempt, build_tags_request
from danbooru_multi_search.tasks import TaskAttemptResult, TaskKind, TaskQueueConfig, TaskState
from tests.test_danbooru_client import APPLICATION
from tests.test_task_queue import ControlledStarter, _queue


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_get_http_failures_opt_into_shared_retry_and_respect_first_backoff(status):
    diagnostics = ReplyDiagnostics(status, QNetworkReply.NetworkError.NoError, "server failure", None)
    queue, clock, scheduler = _queue(TaskQueueConfig(minimum_interval_seconds=0))
    starter, results = ControlledStarter(clock), []
    record = queue.submit(TaskKind.METADATA, starter, results.append)
    scheduler.run_ready()
    starter.attempts[0].completion(TaskAttemptResult.failure("server failure", http_status=status, retryable=diagnostics.retryable_get))
    assert record.state is TaskState.RETRY_WAIT and not results
    scheduler.advance(1.9)
    assert len(starter.attempts) == 1
    scheduler.advance(0.1)
    assert len(starter.attempts) == 2
    starter.attempts[1].completion(TaskAttemptResult.success("ok"))
    assert results[0].state is TaskState.SUCCEEDED


def test_default_get_backoff_is_2_4_8_and_three_retries_then_stops():
    queue, clock, scheduler = _queue(TaskQueueConfig(minimum_interval_seconds=0))
    starter, results = ControlledStarter(clock), []
    record = queue.submit(TaskKind.MEDIA, starter, results.append)
    scheduler.run_ready()
    for index, delay in enumerate((2, 4, 8)):
        starter.attempts[index].completion(TaskAttemptResult.failure("temporary", error_code="network", retryable=True))
        scheduler.advance(delay)
    assert [attempt.started_at for attempt in starter.attempts] == [0, 2, 6, 14]
    starter.attempts[-1].completion(TaskAttemptResult.failure("temporary", error_code="network", retryable=True))
    scheduler.advance(100)
    assert len(starter.attempts) == 4 and record.state is TaskState.FAILED
    assert results[0].retry_exhausted and results[0].attempts == 4


@pytest.mark.parametrize("error,retryable", [
    (QNetworkReply.NetworkError.RemoteHostClosedError, True),
    (QNetworkReply.NetworkError.HostNotFoundError, True),
    (QNetworkReply.NetworkError.TimeoutError, True),
    (QNetworkReply.NetworkError.TemporaryNetworkFailureError, True),
    (QNetworkReply.NetworkError.OperationCanceledError, False),
    (QNetworkReply.NetworkError.SslHandshakeFailedError, False),
    (QNetworkReply.NetworkError.AuthenticationRequiredError, False),
    (QNetworkReply.NetworkError.ProtocolFailure, False),
    (QNetworkReply.NetworkError.UnknownNetworkError, False),
])
def test_get_network_retry_uses_explicit_qt_error_whitelist(error, retryable):
    assert ReplyDiagnostics(None, error, "raw diagnostic", None).retryable_get is retryable
    assert not ReplyDiagnostics(403, error, "denied", None).retryable_get
    assert not ReplyDiagnostics(404, error, "missing", None).retryable_get


@pytest.mark.parametrize("error", [QNetworkReply.NetworkError.SslHandshakeFailedError,
                                  QNetworkReply.NetworkError.OperationCanceledError])
def test_tls_failure_and_cancellation_never_retry_even_with_an_http_status(error):
    assert not ReplyDiagnostics(503, error, "not recoverable", None).retryable_get


@pytest.mark.parametrize("result", [
    TaskAttemptResult.failure("invalid JSON", error_code="invalid_response", http_status=200),
    TaskAttemptResult.failure("disk full", error_code="file", http_status=503, retryable=False),
    TaskAttemptResult.failure("Eagle write uncertain", error_code="network", retryable=False),
])
def test_non_get_or_local_failures_never_enter_get_retry(result):
    queue, clock, scheduler = _queue(TaskQueueConfig(minimum_interval_seconds=0))
    starter, results = ControlledStarter(clock), []
    record = queue.submit(TaskKind.METADATA, starter, results.append)
    scheduler.run_ready()
    starter.attempts[0].completion(result)
    scheduler.advance(100)
    assert record.state is TaskState.FAILED and len(starter.attempts) == 1 and not results[0].retry_exhausted


def test_cancel_get_retry_wait_prevents_the_next_attempt_and_keeps_foreign_work():
    queue, clock, scheduler = _queue(TaskQueueConfig(minimum_interval_seconds=0))
    starter, foreign = ControlledStarter(clock), ControlledStarter(clock)
    results = []
    record = queue.submit(TaskKind.METADATA, starter, results.append)
    other = queue.submit(TaskKind.MEDIA, foreign, lambda _: None)
    scheduler.run_ready()
    starter.attempts[0].completion(TaskAttemptResult.failure("timeout", retryable=True))
    assert queue.cancel(record.identifier)
    scheduler.advance(100)
    assert len(starter.attempts) == 1 and other.state is TaskState.RUNNING
    assert results[0].state is TaskState.CANCELLED
    queue.shutdown()


class GetReply(QObject):
    finished = Signal()
    readyRead = Signal()
    metaDataChanged = Signal()

    def __init__(self, status=500, error=QNetworkReply.NetworkError.InternalServerError, payload=b"not JSON or media", retry_after=b"9"):
        super().__init__()
        self.payload, self.status, self.network_error, self.retry_after = payload, status, error, retry_after

    def attribute(self, _attribute):
        return self.status

    def error(self):
        return self.network_error

    def errorString(self):
        return "temporary server error"

    def rawHeader(self, name):
        return self.retry_after if name == "Retry-After" else b""

    def readAll(self):
        result, self.payload = self.payload, b""
        return result

    def read(self, count):
        result, self.payload = self.payload[:count], self.payload[count:]
        return result

    def isFinished(self):
        return False

    def setReadBufferSize(self, size):
        pass

    def abort(self):
        self.finished.emit()


@pytest.mark.parametrize("kind", ["posts", "tags", "pool", "media"])
def test_every_site_get_attempt_preserves_retry_after_and_marks_safe_retry(kind, tmp_path):
    reply, results = GetReply(), []
    manager = SimpleNamespace(get=lambda _request: reply)
    request = build_posts_request("https://example.invalid", "cat")
    if kind == "posts":
        attempt = QtPostsRequestAttempt(manager, request, results.append, APPLICATION)
    elif kind == "tags":
        attempt = QtTagsRequestAttempt(manager, request, results.append, APPLICATION)
    elif kind == "pool":
        attempt = _QtPoolRequestAttempt(manager, request, results.append, APPLICATION, maximum_bytes=1024,
                                        parser=lambda _: pytest.fail("HTTP failures cannot parse"))
    else:
        attempt = _QtDownloadAttempt(manager, request, tmp_path / "original.jpg", "https://example.invalid/a.jpg", 1024,
                                     results.append, APPLICATION)
    reply.finished.emit()
    assert len(results) == 1 and results[0].retryable is True
    assert results[0].http_status == 500 and results[0].retry_after == "9"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("cancel", [False, True])
def test_real_qt_transfer_timeout_is_retryable_but_explicit_abort_is_not(local_http_server, cancel):
    server = local_http_server(b"[]", delay=0.25)
    manager = QNetworkAccessManager(APPLICATION)
    request = build_posts_request(server.base_url, "cat", timeout_ms=1000 if cancel else 30)
    reply = manager.get(request)
    loop, timer = QEventLoop(), QTimer()
    timer.setSingleShot(True)
    reply.finished.connect(loop.quit)
    timer.timeout.connect(loop.quit)
    if cancel:
        QTimer.singleShot(20, reply, reply.abort)
    timer.start(2000)
    loop.exec()
    timer.stop()
    try:
        assert reply.isFinished()
        diagnostics = read_reply_diagnostics(reply)
        assert diagnostics.network_error == (QNetworkReply.NetworkError.OperationCanceledError if cancel else QNetworkReply.NetworkError.TimeoutError)
        assert diagnostics.retryable_get is not cancel
    finally:
        reply.abort()
        reply.deleteLater()
        manager.deleteLater()


def test_all_site_get_requests_share_30_second_no_data_timeout():
    assert DEFAULT_TIMEOUT_MS == 30_000
    requests = (build_posts_request("https://example.invalid", "cat"), build_tags_request("https://example.invalid", "cat"),
                build_pool_request("https://example.invalid", 1), build_media_request("https://example.invalid/a.jpg"))
    assert all(request.transferTimeout() == 30_000 for request in requests)
    assert signature(PersistentDownloadManager).parameters["timeout_ms"].default == 30_000


def test_query_get_retries_same_page_without_new_acceptance_or_duplicate_result():
    import json
    from danbooru_multi_search.danbooru.query_execution import DanbooruMultiBranchExecutor
    from danbooru_multi_search.ui.query_controller import DanbooruM2QueryController
    from danbooru_multi_search.ui.query_state import M2QueryBridgeController
    from tests.test_query_execution import _search_row

    queue, clock, scheduler = _queue(TaskQueueConfig(minimum_interval_seconds=0))
    replies = [GetReply(retry_after=b""),
               GetReply(None, QNetworkReply.NetworkError.RemoteHostClosedError, retry_after=b""),
               GetReply(200, QNetworkReply.NetworkError.NoError, json.dumps([_search_row(1)]).encode())]
    requests = []

    def get(request):
        requests.append(request)
        return replies[len(requests) - 1]

    executor = DanbooruMultiBranchExecutor("https://example.invalid", task_queue=queue,
                                         network_manager=SimpleNamespace(get=get), clock=clock, scheduler=scheduler)
    core = DanbooruM2QueryController("https://example.invalid", executor=executor)
    bridge, accepted = M2QueryBridgeController(core), []
    core.queryAccepted.connect(accepted.append)
    try:
        assert bridge.applyAdvancedText("cat") and bridge.executeStandard()
        scheduler.run_ready()
        replies[0].finished.emit()
        assert bridge.queryState == "retry_wait" and bridge.remoteRows == 0
        scheduler.advance(2)
        replies[1].finished.emit()
        scheduler.advance(4)
        replies[2].finished.emit()
        assert len(accepted) == 1 and bridge.visibleCount == bridge.remoteRows == 1
        assert bridge.queryState == "complete" and not bridge.errorText
        assert len(requests) == 3 and len({bytes(request.url().toEncoded()) for request in requests}) == 1
    finally:
        core.shutdown()
        bridge.detach()
        queue.shutdown()


def test_long_retry_after_uses_real_qt_timer_chunks_without_retrying_early_and_can_cancel():
    from danbooru_multi_search.tasks import BoundedTaskQueue
    from danbooru_multi_search.tasks.qt_scheduling import QtScheduler
    from tests.test_task_queue import ManualClock

    qt, clock = QtScheduler(APPLICATION), ManualClock()
    calls = []

    def schedule(delay, callback):
        call = qt.call_later(delay, callback)
        calls.append(call)
        assert call._timer.interval() <= 86_400_000
        return call

    def wake():
        call = calls[-1]
        call._timer.stop()
        call._run()

    queue = BoundedTaskQueue(TaskQueueConfig(minimum_interval_seconds=0), clock=clock,
                             scheduler=SimpleNamespace(call_later=schedule))
    starter, results = ControlledStarter(clock), []
    record = queue.submit(TaskKind.METADATA, starter, results.append)
    try:
        wake()
        starter.attempts[0].completion(TaskAttemptResult.failure("502", http_status=502, retry_after="2147484", retryable=True))
        wake()
        assert calls[-1]._timer.interval() == 86_400_000
        clock.advance(86_400)
        wake()
        assert len(starter.attempts) == 1
        clock.advance(2_147_483 - clock.value)
        wake()
        assert len(starter.attempts) == 1 and calls[-1]._timer.interval() == 1000
        clock.advance(1)
        wake()
        assert len(starter.attempts) == 2
        starter.attempts[1].completion(TaskAttemptResult.failure("502", http_status=502, retry_after="2147484", retryable=True))
        wake()
        pending = calls[-1]
        assert queue.cancel(record.identifier) and not pending.active
        assert results[0].state is TaskState.CANCELLED
    finally:
        queue.shutdown()
        qt.deleteLater()


def test_nonfinite_retry_after_uses_normal_backoff_instead_of_an_infinite_deadline():
    from danbooru_multi_search.tasks import bounded_retry_delay, parse_retry_after
    from tests.test_task_queue import ManualClock

    now = ManualClock().utcnow()
    header = "9" * 500
    assert parse_retry_after(header, now_utc=now) is None
    assert [bounded_retry_delay(header, retry_number=number, now_utc=now,
                                base_backoff_seconds=2, maximum_delay_seconds=30)
            for number in (1, 2, 3)] == [2, 4, 8]
