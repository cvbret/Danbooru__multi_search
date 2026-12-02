"""Nonblocking process ownership for one running Eagle collection task."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QLockFile


class TaskProcessLocks:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._lock: QLockFile | None = None
        self.task_id = self.owner = ""

    @property
    def held(self) -> bool:
        return self._lock is not None

    def _open(self, task_id: str) -> QLockFile | None:
        if len(task_id) != 32 or any(char not in "0123456789abcdef" for char in task_id):
            raise ValueError("采集任务编号无效。")
        self.directory.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.directory / (task_id + ".lock")))
        # A slow worker must never lose ownership merely because time passed.
        lock.setStaleLockTime(0)
        return lock if lock.tryLock(0) else None

    @contextmanager
    def exclusive(self, task_id: str) -> Iterator[bool]:
        lock = self._open(task_id)
        try:
            yield lock is not None
        finally:
            if lock is not None:
                lock.unlock()

    def available(self, task_id: str) -> bool:
        if self.held and self.task_id == task_id:
            return True
        with self.exclusive(task_id) as acquired:
            return acquired

    def claim(self, task_id: str, owner: str) -> bool:
        if self.held and self.task_id == task_id:
            self.owner = owner
            return True
        lock = self._open(task_id)
        if lock is None:
            return False
        self.release(self.owner)
        self._lock, self.task_id, self.owner = lock, task_id, owner
        return True

    def release(self, owner: str) -> None:
        if self._lock is not None and self.owner == owner:
            lock, self._lock = self._lock, None
            self.task_id = self.owner = ""
            lock.unlock()
