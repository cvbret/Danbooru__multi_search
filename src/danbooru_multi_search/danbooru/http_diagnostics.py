"""Read-only HTTP reply facts shared by JSON and streaming media requests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from danbooru_multi_search.tasks.retry import RETRYABLE_HTTP_STATUSES


_TRANSIENT_ERRORS = frozenset({
    QNetworkReply.NetworkError.ConnectionRefusedError,
    QNetworkReply.NetworkError.RemoteHostClosedError,
    QNetworkReply.NetworkError.HostNotFoundError,
    QNetworkReply.NetworkError.TimeoutError,
    QNetworkReply.NetworkError.TemporaryNetworkFailureError,
    QNetworkReply.NetworkError.NetworkSessionFailedError,
    QNetworkReply.NetworkError.ProxyConnectionClosedError,
    QNetworkReply.NetworkError.ProxyTimeoutError,
})


@dataclass(frozen=True, slots=True)
class ReplyDiagnostics:
    http_status: int | None
    network_error: QNetworkReply.NetworkError
    network_error_text: str
    retry_after: str | None

    @property
    def retryable_get(self) -> bool:
        """Whether this failure permits a safe GET replay, never a write replay.

        Cancellation, TLS/authentication, protocol and unspecified errors remain
        final. Explicit abort is distinct from Qt's transfer TimeoutError.
        """
        if self.network_error in {
            QNetworkReply.NetworkError.OperationCanceledError,
            QNetworkReply.NetworkError.SslHandshakeFailedError,
            QNetworkReply.NetworkError.AuthenticationRequiredError,
            QNetworkReply.NetworkError.ProxyAuthenticationRequiredError,
        }:
            return False
        if self.failure_kind == "http":
            return self.http_status in RETRYABLE_HTTP_STATUSES
        return self.network_error in _TRANSIENT_ERRORS

    @property
    def failure_kind(self) -> Literal["http", "timeout", "network"] | None:
        """Preserve HTTP failure precedence over Qt timeout/network errors."""
        if self.http_status is not None and not 200 <= self.http_status < 300:
            return "http"
        if self.network_error == QNetworkReply.NetworkError.TimeoutError:
            return "timeout"
        if self.network_error != QNetworkReply.NetworkError.NoError:
            return "network"
        return None


def read_reply_diagnostics(reply: QNetworkReply) -> ReplyDiagnostics:
    """Read only metadata, leaving response bodies and reply ownership untouched."""
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    http_status = int(status) if status is not None else None
    network_error = reply.error()
    network_error_text = reply.errorString()
    retry_after = (
        bytes(reply.rawHeader("Retry-After"))
        .decode("ascii", errors="replace").strip() or None
    )
    return ReplyDiagnostics(http_status, network_error, network_error_text, retry_after)
