"""Present stored collection tasks and bind each action to the selected version."""

from datetime import datetime
from uuid import uuid4

from PySide6.QtCore import QObject, Property, Signal, Slot

from danbooru_multi_search.app.eagle_tasks import EagleTaskService
from danbooru_multi_search.core.eagle_tasks import TaskItem, TaskRecord
from danbooru_multi_search.ui.eagle_import import _DUPLICATE_REASONS, _ERRORS
from danbooru_multi_search.ui.eagle_messages import ERROR_TEXT


PHASE_LABELS = {"preparing": "正在准备作品", "running": "正在采集", "pausing": "正在暂停", "paused": "已暂停",
                "awaiting_resume": "等待手动继续", "cancelling": "正在取消", "cancelled": "已取消", "completed": "采集结束"}
_STATE = {"waiting": "等待处理", "precheck_post": "正在核对作品与目标", "download": "正在下载文件",
          "checking_file": "正在检查文件", "import_post": "正在导入 Eagle", "imported": "已导入",
          "updated": "已更新", "skipped": "重复跳过", "failed": "失败", "uncertain": "结果待核实",
          "cancelled": "已取消", "not_started": "未开始"}
_QUALITY = {"original": "原图", "large": "较大图片", "preview": "预览图"}
_PAGE = 30


def _time(value: str | None) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S") if value else ""


def _title(record) -> str:
    return f"{_time(record.created_at)} · 计划 {record.planned} 件"


def _item_text(row: TaskItem) -> str:
    state = _STATE.get(row.state, row.state)
    if row.state == "failed":
        state = {"download": "下载失败", "import": "导入失败"}.get(row.failure_kind, state)
    parts = [f"#{row.post.id}", state]
    if row.result_reason in _DUPLICATE_REASONS:
        parts.append(_DUPLICATE_REASONS[row.result_reason])
    if row.actual_quality:
        parts.append(" ".join(filter(None, (_QUALITY.get(row.actual_quality), (row.actual_extension or "").upper()))))
    if row.item_id:
        parts.append(f"素材编号 {row.item_id}")
    description = [" · ".join(parts)]
    if row.error_code:
        description.append(_ERRORS.get(row.error_code) or ERROR_TEXT.get(row.error_code) or row.error_code)
    if row.detail:
        description.append(row.detail)
    if row.file_path and str(row.file_path) not in row.detail:
        description.append(str(row.file_path))
    return "\n".join(description)


class EagleTaskHistoryController(QObject):
    changed = Signal()

    def __init__(self, service: EagleTaskService, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self._open = self._loading = self._more = False
        self._limit = _PAGE
        self._key = ""
        self._record: TaskRecord | None = None
        self._list: list[dict] = []
        self._commands: frozenset[str] = frozenset()
        self._action = None
        service.changed.connect(self.refresh)

    @Property("QVariantList", notify=changed)
    def tasks(self):
        return self._list

    @Property(bool, notify=changed)
    def hasMore(self):
        return self._more

    @Property("QVariantList", notify=changed)
    def items(self):
        return [{"key": str(row.post.id), "text": _item_text(row)} for row in self._record.items] if self._record else []

    @Property(str, notify=changed)
    def errorText(self):
        return self.service.error

    @Property("QVariantMap", notify=changed)
    def detail(self):
        r = self._record
        if r is None:
            return {"key": "", "revision": 0, "commands": []}
        stats = self.service.statistics(r)
        options = r.options
        target = (options.library_name or options.library_id) + " / " + (options.folder_name or options.folder_id or "素材库根目录")
        description = [r.scope]
        if stats["current_post_id"]:
            description.append(f"当前作品 #{stats['current_post_id']}")
        if r.started_at:
            description.append("开始 " + _time(r.started_at))
        if r.ended_at:
            description.append("结束 " + _time(r.ended_at))
        progress = (f"{PHASE_LABELS.get(r.phase, r.phase)} · 计划 {r.planned} 件 · 候选 {stats['count']} 件 · 已处理 {stats['processed']} 件\n"
                    f"成功 {stats['success']} 件 · 跳过 {stats['skipped']} 件 · 失败或待核实 {stats['failed']} 件")
        return {"key": r.task_id, "revision": r.revision, "title": _title(r), "commands": sorted(self._commands),
                "target": target, "progress": progress, "description": " · ".join(filter(None, description)), "reason": r.reason}

    @Slot()
    def showList(self):
        self._open, self._key, self._action, self._limit = True, "", None, _PAGE
        self.refresh()

    @Slot(str)
    def openTask(self, key: str):
        if key:
            self._open, self._key, self._action = True, key, None
            self.refresh()

    @Slot()
    def dismiss(self):
        self._open, self._action = False, None

    @Slot()
    def loadMore(self):
        if self._open and not self._key and self._more:
            self._limit += _PAGE
            self.refresh()

    @Slot()
    def refresh(self):
        if not self._open or self._loading or self.service.closed:
            return
        self._loading = True
        try:
            if self._key:
                current = self.service.current_record
                self._record = (current if self.service.job.busy and current and current.task_id == self._key
                                else self.service.get(self._key))
                self._commands = self.service.available_commands(self._record)
                if self._record is None:
                    self._key = ""
            if not self._key:
                self._record = None
                summaries = []
                while len(summaries) < self._limit + 1:
                    size = min(_PAGE, self._limit + 1 - len(summaries))
                    page = self.service.records(limit=size, offset=len(summaries))
                    summaries.extend(page)
                    if len(page) < size:
                        break
                self._more = len(summaries) > self._limit
                self._list = [{"key": r.task_id, "title": _title(r),
                               "summary": f"{PHASE_LABELS.get(r.phase, r.phase)} · 已处理 {r.processed}/{r.count} 件 · {r.library_name} / {r.folder_name}"}
                              for r in summaries[:self._limit]]
        finally:
            self._loading = False
        self.changed.emit()

    @Slot(str, int, str, result=str)
    def captureAction(self, key, revision, command):
        record = self._record
        if not self._open or not record or (key, revision) != (record.task_id, record.revision) or command not in self._commands:
            return ""
        token = uuid4().hex
        self._action = (token, key, revision, command)
        return token

    @Slot(str, result=bool)
    def actionCurrent(self, token):
        action, record = self._action, self._record
        return bool(self._open and record and action and token == action[0]
                    and (record.task_id, record.revision) == action[1:3] and action[3] in self._commands)

    @Slot(str, result=bool)
    def executeAction(self, token):
        if not self.actionCurrent(token):
            self.refresh()
            return False
        _, key, revision, command = self._action
        self._action = None
        operations = {"pause": self.service.pause, "resume": self.service.resume, "cancel": self.service.cancel,
                      "retry_failed": self.service.retry_failed, "delete": self.service.delete}
        accepted = operations[command](key, revision)
        self.refresh()
        return accepted
