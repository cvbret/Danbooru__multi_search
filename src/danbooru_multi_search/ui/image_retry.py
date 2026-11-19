"""Share a delayed retry among the visible Qt Quick consumers of one image."""

from dataclasses import dataclass
from datetime import datetime, timezone
from math import ceil, isfinite
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal

from danbooru_multi_search.tasks.retry import bounded_retry_delay


@dataclass
class _ImageWait:
    key: bytes
    ticket: int
    timer: QTimer
    consumers: int = 0
    round: int = 0
    deadline: float = 0
    source: str = ""


class ImageRetrySchedule(QObject):
    due = Signal(int, int, str)
    stopped = Signal(int)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._next = 0
        self._session = uuid4().hex
        self._by_key: dict[bytes, _ImageWait] = {}
        self._by_ticket: dict[int, _ImageWait] = {}

    def wait(self, key: bytes, retry_after: str | None, ticket: int, round_seen: int) -> dict:
        group = self._by_key.get(key)
        if group is None:
            self._next += 1
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            group = _ImageWait(key, self._next, timer)
            self._by_key[key] = self._by_ticket[group.ticket] = group
            timer.timeout.connect(lambda: self._wake(group.ticket))
        if ticket != group.ticket:
            group.consumers += 1
            round_seen = 0
        if not group.timer.isActive() and round_seen == group.round:
            if group.round >= 3:
                return {}
            group.round += 1
            delay = bounded_retry_delay(retry_after, retry_number=group.round, now_utc=datetime.now(timezone.utc),
                                        base_backoff_seconds=2, maximum_delay_seconds=8)
            group.deadline = monotonic() + delay
            group.source = ""
            self._arm(group)
        remaining = max(0, group.deadline - monotonic())
        delay_text = f"（约 {ceil(remaining)} 秒后）" if remaining and isfinite(remaining) else ""
        return {"ticket": group.ticket, "round": group.round, "source": group.source,
                "message": f"等待第 {group.round}/3 次图片重试{delay_text}"}

    def _arm(self, group: _ImageWait) -> None:
        # A server's Retry-After may exceed QTimer's signed millisecond range.
        seconds = min(86400, max(0, group.deadline - monotonic()))
        group.timer.start(ceil(seconds * 1000))

    def _wake(self, ticket: int) -> None:
        group = self._by_ticket.get(ticket)
        if group is None:
            return
        if group.deadline > monotonic():
            self._arm(group)
            return
        # The fragment coalesces identical Qt Quick pixmap loads for this round.
        # HTTP and the disk-cache key continue to use the original URL.
        source = QUrl.fromEncoded(group.key)
        source.setFragment(f"dms-image-retry-{self._session}-{ticket}-{group.round}")
        group.source = source.toString()
        self.due.emit(ticket, group.round, group.source)

    def release(self, ticket: int) -> None:
        group = self._by_ticket.get(ticket)
        if group is not None:
            group.consumers -= 1
            if group.consumers == 0:
                self._drop(group)

    def _drop(self, group: _ImageWait) -> None:
        self._by_key.pop(group.key, None)
        self._by_ticket.pop(group.ticket, None)
        group.timer.stop()
        group.timer.deleteLater()

    def cancel(self, key: bytes) -> None:
        group = self._by_key.get(key)
        if group is not None:
            self._drop(group)
            self.stopped.emit(group.ticket)

    def clear(self) -> None:
        for key in tuple(self._by_key):
            self.cancel(key)
