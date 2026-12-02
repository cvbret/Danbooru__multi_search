from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import (
    Property,
    Q_ARG,
    QCoreApplication,
    QEvent,
    QMetaObject,
    QObject,
    QPointF,
    QTimeZone,
    QUrl,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import QGuiApplication, QInputMethodEvent
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from danbooru_multi_search.app.settings import SettingsController
from danbooru_multi_search.core.settings import (
    AppSettings,
)
from danbooru_multi_search.storage.settings import SettingsStore
from danbooru_multi_search.danbooru import (
    DanbooruDetailController,
    DanbooruM2QueryController,
    DanbooruPost,
    QueryExecutionAccepted,
    QueryExecutionBound,
    QueryExecutionCounts,
    QueryExecutionErrorCode,
    QueryExecutionFailure,
    QueryExecutionSnapshot,
    QueryExecutionState,
    QueryBranchPosition,
    TagIndexSnapshot,
    TagSuggestion,
    TagTranslationStore,
)
from danbooru_multi_search.ui.autocomplete import DanbooruTagSuggestionController
from danbooru_multi_search.tasks import (
    BoundedTaskQueue,
    QtScheduler,
    SystemClock,
    TaskQueueConfig,
)
from danbooru_multi_search.storage import HistoryRepository
from danbooru_multi_search.storage.favorites import FavoriteRepository
from danbooru_multi_search.storage.artist_combinations import ArtistCombinationRepository
from danbooru_multi_search.ui.artist_combinations import ArtistCombinationController
from danbooru_multi_search.storage.saved_queries import SavedQueryRepository
from danbooru_multi_search.ui.saved_queries import SavedQueryController
from danbooru_multi_search.storage.query_checkpoints import QueryCheckpointRepository
from danbooru_multi_search.app.query_checkpoints import QueryCheckpointService
from danbooru_multi_search.app.cache_cleanup import CacheCleanupService
from danbooru_multi_search.app.cache_protection import CacheProtectionService
from danbooru_multi_search.ui.query_checkpoints import QueryCheckpointController
from danbooru_multi_search.storage.cache_protection import CacheProtectionRepository
from danbooru_multi_search.ui.cache_protection import CacheProtectionController
from danbooru_multi_search.ui.cache_cleanup import CacheCleanupController
from danbooru_multi_search.ui.favorites import FavoriteController
from danbooru_multi_search.ui.favorite_collection import FavoriteCollectionController
from danbooru_multi_search.ui.favorite_transfer import FavoriteTransferController
from danbooru_multi_search.storage.downloads import DownloadRepository
from danbooru_multi_search.app.favorites import FavoriteWriteService
from danbooru_multi_search.app.write_access import SharedWriteAccess
from danbooru_multi_search.app.download_manager import PersistentDownloadManager
from danbooru_multi_search.app.download_submission import DownloadSubmissionService
from danbooru_multi_search.ui.downloads import DownloadUiController
from danbooru_multi_search.ui.gallery_selection import GallerySelectionController
from danbooru_multi_search.ui.detail_favorites import DetailFavoritesController
from danbooru_multi_search.storage.database import Database
from danbooru_multi_search.ui.detail_navigation import DetailNavigationController
from danbooru_multi_search.danbooru.pools import PoolRequestService
from danbooru_multi_search.danbooru.pool_pages import PoolPageRequestService
from danbooru_multi_search.ui.pools import PoolBrowserController
from danbooru_multi_search.ui.pool_navigation import PoolNavigationController
from danbooru_multi_search.ui.pool_reader import PoolReaderController
from danbooru_multi_search.storage.pool_progress import PoolProgressRepository
from danbooru_multi_search.ui.pool_progress import PoolProgressController
from danbooru_multi_search.storage.pool_downloads import PoolDownloadRepository
from danbooru_multi_search.app.pool_downloads import PoolDownloadManager
from danbooru_multi_search.ui.pool_downloads import PoolDownloadController
from danbooru_multi_search.ui.eagle import EagleController
from danbooru_multi_search.ui.tag_picker import TagPickerController
from danbooru_multi_search.app.tag_suggestions import TagSuggestionService
from danbooru_multi_search.app.eagle_runtime import EagleRuntime
from danbooru_multi_search.ui.launcher import create_eagle_backend_factory, create_eagle_import_controllers
from danbooru_multi_search.integrations.eagle import EagleWebApiBridge
from danbooru_multi_search.ui.appearance import AppearanceController
from danbooru_multi_search.ui.launcher import configure_controls_style
from danbooru_multi_search.ui.image_cache import (
    ImageCacheController,
    ImageNetworkAccessManagerFactory,
)
from danbooru_multi_search.ui.query_editor import QueryTreeEditor
from danbooru_multi_search.ui.query_state import M2QueryBridgeController
from danbooru_multi_search.ui.query_forms import (
    default_query_form_values,
)
from danbooru_multi_search.ui.session_state import BrowserSessionController
from danbooru_multi_search.ui.window_state import ScreenGeometry, WindowGeometry


APPLICATION = QGuiApplication.instance() or QGuiApplication([])
QML_DIRECTORY = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "danbooru_multi_search"
    / "ui"
    / "qml"
)


class _UiExecutor(QObject):
    manual_paging = True
    executionBound = Signal(object)
    firstPageAccepted = Signal(object)
    snapshotChanged = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.snapshot = QueryExecutionSnapshot(
            0,
            QueryExecutionState.IDLE,
            QueryExecutionCounts(),
            (),
            (),
        )
        self.current_execution_id: int | None = None
        self.start_calls: list[object] = []
        self.cancel_calls = 0
        self.retry_calls = 0
        self._active = False

    def start(self, plan, limits=None, *, binding_token=None) -> int:
        del limits
        self.current_execution_id = (self.current_execution_id or 0) + 1
        execution_id = self.current_execution_id
        self.start_calls.append(plan)
        self._active = True
        self.snapshot = QueryExecutionSnapshot(
            execution_id,
            QueryExecutionState.WAITING,
            QueryExecutionCounts(),
            (),
            (),
        )
        self.executionBound.emit(QueryExecutionBound(execution_id, binding_token))
        self.snapshotChanged.emit(self.snapshot)
        return execution_id

    def is_execution_active(self, execution_id: int) -> bool:
        return self._active and self.current_execution_id == execution_id

    def accept_first_page(self) -> None:
        assert self.current_execution_id is not None
        self.firstPageAccepted.emit(
            QueryExecutionAccepted(
                self.current_execution_id,
                QueryBranchPosition(0, 1),
                "qml-test-task",
            )
        )

    def cancel(self) -> bool:
        self.cancel_calls += 1
        if not self._active or self.current_execution_id is None:
            return False
        self._active = False
        self.snapshot = QueryExecutionSnapshot(
            self.current_execution_id,
            QueryExecutionState.PARTIAL_CANCELLED,
            self.snapshot.counts,
            self.snapshot.posts,
            self.snapshot.branch_progress,
        )
        self.snapshotChanged.emit(self.snapshot)
        return True

    def retry_failed_page(self) -> bool:
        if self.snapshot.failure is None or self.current_execution_id is None:
            return False
        self.retry_calls += 1
        self._active = True
        self.snapshot = QueryExecutionSnapshot(
            self.current_execution_id,
            QueryExecutionState.RUNNING,
            self.snapshot.counts,
            self.snapshot.posts,
            self.snapshot.branch_progress,
        )
        self.snapshotChanged.emit(self.snapshot)
        return True

    def fail_current_page(self) -> None:
        assert self.current_execution_id is not None
        self._active = False
        self.snapshot = QueryExecutionSnapshot(
            self.current_execution_id,
            QueryExecutionState.FAILED,
            self.snapshot.counts,
            self.snapshot.posts,
            self.snapshot.branch_progress,
            failure=QueryExecutionFailure(
                QueryBranchPosition(0, 1),
                "cat",
                QueryExecutionErrorCode.HTTP,
                500,
                "simulated failure",
            ),
        )
        self.snapshotChanged.emit(self.snapshot)

    def shutdown(self) -> None:
        self._active = False


def _wait_until(predicate, timeout_ms: int = 1_500) -> bool:
    elapsed = 0
    while elapsed < timeout_ms:
        APPLICATION.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
        elapsed += 10
    return predicate()


def _find(root: QObject, name: str) -> QObject:
    found = root.findChild(QObject, name)
    assert found is not None, name
    return found


def _find_visual_item(root, name: str):
    pending = [root.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == name:
            return item
        pending.extend(item.childItems())
    return None


def _click(root, item: QQuickItem) -> None:
    del root
    assert QMetaObject.invokeMethod(
        item,
        "clicked",
        Qt.ConnectionType.DirectConnection,
    )
    APPLICATION.processEvents()


def _post(post_id: int = 1) -> DanbooruPost:
    image = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
        "AAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    return DanbooruPost(
        id=post_id,
        preview_url=image,
        large_file_url=image,
        file_url=image,
        score=12,
        fav_count=3,
        rating="g",
        width=640,
        height=480,
        file_ext="png",
        created_at="2026-01-02T03:04:05.000000Z",
        general_tags=("blue_sky",),
        artist_tags=("sample_artist",),
    )


def _create_window(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    executor = _UiExecutor()
    index = TagIndexSnapshot.build(
        (
            TagSuggestion("cat", ("猫",), 100, 0),
            TagSuggestion("cat_ears", ("猫耳",), 90, 0),
            TagSuggestion("sample_artist", ("示例画师",), 20, 1),
            TagSuggestion("sample_painter", ("另一画师",), 10, 1),
        )
    )
    translations = TagTranslationStore(index)
    core = DanbooruM2QueryController(
        "https://example.invalid",
        executor=executor,
        tag_store=translations,
        clock=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    bridge = M2QueryBridgeController(
        core,
        query_editor=QueryTreeEditor("cat"),
        time_zone=QTimeZone.utc(),
    )
    database = Database(tmp_path / "qml.sqlite3")
    database.initialize()
    session = BrowserSessionController(
        HistoryRepository(database),
        (ScreenGeometry(WindowGeometry(0, 0, 1280, 820), primary=True),),
        m2_controller=core,
        query_bridge=bridge,
    )
    network_manager = QNetworkAccessManager()
    task_queue = BoundedTaskQueue(
        TaskQueueConfig(), clock=SystemClock(), scheduler=QtScheduler(network_manager),
    )
    tags = DanbooruTagSuggestionController(
        "https://example.invalid",
        task_queue=task_queue,
        network_manager=network_manager,
        translation_store=translations,
        connect_application_quit=False,
    )
    details = DanbooruDetailController(
        "https://example.invalid",
        translations,
        local_timezone=timezone.utc,
    )
    detail_navigation = DetailNavigationController(details, core.posts_model)
    favorite_repository = FavoriteRepository(database)
    write_access = SharedWriteAccess()
    favorite_writes = FavoriteWriteService(favorite_repository, write_access)
    favorites = FavoriteController(favorite_repository, favorite_writes)
    picker = TagPickerController(favorite_repository, favorites, core.posts_model, TagSuggestionService(
        "https://example.invalid", task_queue=task_queue, network_manager=network_manager,
        translation_store=translations, connect_application_quit=False,
    ))
    picker.bindQuery(bridge)
    selection = GallerySelectionController(core.posts_model, favorites)
    detail_favorites = DetailFavoritesController(details, favorites)
    collection = FavoriteCollectionController(favorite_repository, favorites, detail_navigation)
    pool_browser = PoolBrowserController(
        PoolRequestService("https://example.invalid", task_queue=task_queue,
                           network_manager=network_manager),
        PoolRequestService("https://example.invalid", task_queue=task_queue,
                           network_manager=network_manager),
        PoolPageRequestService("https://example.invalid", task_queue, network_manager),
        favorites,
    )
    pool_navigation = PoolNavigationController(pool_browser, detail_navigation)
    executor.executionBound.connect(lambda event: pool_navigation.invalidate())
    transfer = FavoriteTransferController(database.path, favorites, write_access)
    combinations = ArtistCombinationController(ArtistCombinationRepository(database), favorites, bridge,
        access=write_access, favorite_repository=favorite_repository)
    saved_queries = SavedQueryController(SavedQueryRepository(database), bridge, write_access)
    checkpoint_repository = QueryCheckpointRepository(database)
    checkpoint_service = QueryCheckpointService(checkpoint_repository, session._repository, core, write_access)
    checkpoints = QueryCheckpointController(checkpoint_repository, checkpoint_service, bridge, write_access)
    executor.before_attempt = checkpoint_service.persist_execution
    executor.before_abandon = checkpoint_service.persist_execution
    executor.before_publish = checkpoint_service.persist_execution
    settings_controller = SettingsController(
        SettingsStore(tmp_path / "settings.json"), AppSettings()
    )
    appearance = AppearanceController(settings_controller)
    download_repository = DownloadRepository(database)
    download_manager = PersistentDownloadManager(download_repository, task_queue, network_manager)
    download_submission = DownloadSubmissionService(settings_controller)
    download_ui = DownloadUiController(download_manager, download_repository, settings_controller,
        core.posts_model, selection, details, tmp_path / "downloads", submission=download_submission)
    pool_reader = PoolReaderController(
        PoolPageRequestService("https://example.invalid", task_queue, network_manager),
        favorites, download_ui, translations, "https://example.invalid",
    )
    pool_navigation.attach_reader(pool_reader)
    pool_progress = PoolProgressController(PoolProgressRepository(database), pool_reader, "https://example.invalid")
    pool_download_manager = PoolDownloadManager(PoolDownloadRepository(database),
        PoolPageRequestService("https://example.invalid", task_queue, network_manager),
        download_manager, "https://example.invalid")
    pool_downloads = PoolDownloadController(pool_download_manager, settings_controller, download_ui, pool_browser, pool_reader,
        submission=download_submission)
    eagle_bridge = EagleWebApiBridge()
    eagle_runtime = EagleRuntime(create_eagle_backend_factory(eagle_bridge, database.path), eagle_bridge.availability, task_queue)
    eagle = EagleController(eagle_runtime)
    eagle_import_job, eagle_import, eagle_batch = create_eagle_import_controllers(
        eagle, detail_navigation, bridge, selection, pool_browser, "https://example.invalid",
        network_manager, task_queue, tmp_path / "eagle-imports", database=database,
    )
    pool_reader.changed.connect(download_ui.refresh_snapshot_source)
    collection.poolRequested.connect(pool_navigation.openFavoritePool)
    images = ImageCacheController(tmp_path / "image-cache")
    protection_service = CacheProtectionService(CacheProtectionRepository(database), write_access)
    protection = CacheProtectionController(protection_service, favorites, images)
    cleanup_service = CacheCleanupService(session._repository, checkpoint_repository, checkpoint_service, write_access)
    cleanup = CacheCleanupController(cleanup_service, session, write_access, images)
    factory = ImageNetworkAccessManagerFactory(images)
    configure_controls_style()
    engine = QQmlApplicationEngine()
    qml_warnings = []
    engine.warnings.connect(qml_warnings.extend)
    engine.setNetworkAccessManagerFactory(factory)
    context = engine.rootContext()
    context.setContextProperty("searchController", bridge)
    context.setContextProperty("tagSuggestionController", tags)
    context.setContextProperty("detailController", details)
    context.setContextProperty("detailNavigation", detail_navigation)
    context.setContextProperty("appearanceController", appearance)
    context.setContextProperty("sessionController", session)
    context.setContextProperty("imageCacheController", images)
    context.setContextProperty("favoriteTransfer", transfer)
    context.setContextProperty("downloadUi", download_ui)
    context.setContextProperty("artistCombinations", combinations)
    context.setContextProperty("savedQueries", saved_queries)
    context.setContextProperty("queryCheckpoints", checkpoints)
    context.setContextProperty("cacheCleanup", cleanup)
    context.setContextProperty("favoriteCollection", collection)
    context.setContextProperty("favoriteController", favorites)
    context.setContextProperty("gallerySelection", selection)
    context.setContextProperty("tagPicker", picker)
    context.setContextProperty("detailFavorites", detail_favorites)
    context.setContextProperty("poolBrowser", pool_browser)
    context.setContextProperty("poolNavigation", pool_navigation)
    context.setContextProperty("poolReader", pool_reader)
    context.setContextProperty("poolDownloads", pool_downloads)
    context.setContextProperty("eagleController", eagle)
    context.setContextProperty("eagleImport", eagle_import)
    context.setContextProperty("eagleBatch", eagle_batch)
    engine.load(QUrl.fromLocalFile(str(QML_DIRECTORY / "M2Main.qml")))
    assert engine.rootObjects(), [error.toString() for error in qml_warnings]
    root = engine.rootObjects()[0]
    return {
        "engine": engine,
        "root": root,
        "executor": executor,
        "core": core,
        "bridge": bridge,
        "session": session,
        "tags": tags,
        "task_queue": task_queue,
        "network_manager": network_manager,
        "details": details,
        "detail_navigation": detail_navigation,
        "appearance": appearance,
        "images": images,
        "factory": factory,
        "favorites": favorites,
        "picker": picker,
        "collection": collection,
        "transfer": transfer,
        "download_ui": download_ui,
        "download_manager": download_manager,
        "combinations": combinations,
        "saved_queries": saved_queries,
        "checkpoints": checkpoints,
        "checkpoint_service": checkpoint_service,
        "cache_protection": protection,
        "cache_protection_service": protection_service,
        "cache_cleanup_service": cleanup_service,
        "cache_cleanup": cleanup,
        "selection": selection,
        "detail_favorites": detail_favorites,
        "pool_browser": pool_browser,
        "pool_navigation": pool_navigation,
        "pool_reader": pool_reader,
        "pool_progress": pool_progress,
        "pool_download_manager": pool_download_manager,
        "pool_downloads": pool_downloads,
        "eagle": eagle,
        "eagle_import": eagle_import,
        "eagle_batch": eagle_batch,
        "eagle_import_job": eagle_import_job,
        "eagle_runtime": eagle_runtime,
        "qml_warnings": qml_warnings,
    }


def _close_window(values) -> None:
    values["picker"].shutdown()
    values["eagle"].shutdown()
    values["eagle_import_job"].begin_shutdown()
    values["eagle_batch"].service.begin_shutdown()
    values["eagle_runtime"].begin_shutdown()
    values["pool_downloads"].shutdown()
    values["pool_download_manager"].begin_shutdown()
    values["pool_progress"].begin_shutdown()
    values["pool_reader"].shutdown()
    values["pool_navigation"].shutdown()
    values["pool_browser"].shutdown()
    values["cache_cleanup"].shutdown()
    values["checkpoints"].begin_shutdown()
    values["checkpoint_service"].begin_shutdown()
    values["download_ui"].shutdown()
    values["download_manager"].shutdown()
    values["transfer"].begin_shutdown()
    values["combinations"].shutdown()
    values["saved_queries"].shutdown()
    values["transfer"].shutdown()
    values["eagle_runtime"].shutdown()
    values["eagle_import_job"].finish_shutdown()
    values["eagle_batch"].service.finish_shutdown()
    values["pool_download_manager"].finish_shutdown()
    values["pool_progress"].finish_shutdown()
    values["collection"].shutdown()
    values["favorites"].shutdown()
    values["selection"].shutdown()
    values["detail_favorites"].shutdown()
    values["bridge"].beginClosing()
    values["core"].shutdown()
    values["checkpoint_service"].finish_shutdown()
    values["session"].begin_shutdown()
    values["detail_navigation"].shutdown()
    values["appearance"].shutdown()
    values["tags"].shutdown()
    values["task_queue"].shutdown()
    values["images"].shutdown()
    values["cache_protection_service"].shutdown()
    values["root"].close()
    values["engine"].deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    APPLICATION.processEvents()


def test_m2_root_loads_split_panels_and_has_no_pagination(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        access = values["favorites"]._writes.access
        assert all(
            values[name]._access is access
            for name in (
                "transfer", "combinations", "saved_queries", "checkpoints",
                "cache_protection_service", "cache_cleanup_service", "cache_cleanup",
            )
        )
        assert values["combinations"]._favorite_repository is values["favorites"]._repository
        for name in (
            "tagsInput",
            "ratingFilter",
            "pageSizeInput",
            "minimumScoreInput",
            "minimumFavCountInput",
            "publishedFromInput",
            "publishedUntilInput",
            "minimumAgeDaysInput",
            "maximumAgeDaysInput",
            "staticFileFilter",
            "gifFileFilter",
            "webmFileFilter",
            "mp4FileFilter",
            "minimumWidthInput",
            "minimumHeightInput",
            "minimumAspectRatioInput",
            "maximumAspectRatioInput",
            "landscapeFilter",
            "portraitFilter",
            "squareFilter",
            "blockedTagsInput",
            "sortFieldInput",
            "sortDirectionInput",
            "candidateLimitInput",
            "branchPageLimitInput",
            "activeTimeLimitInput",
            "tagPickerRows",
            "workSearchInput",
            "openTagLibraryButton",
            "tagGroupMode",
            "browseMaximum",
            "historyList",
            "queryStatusBar",
            "galleryGrid",
            "searchButton",
            "globalRankButton",
            "conditionalRankButton",
            "latestButton",
            "cancelButton",
            "refreshButton",
            "retryButton",
            "detailPage",
        ):
            _find(root, name)
        assert root.findChild(QObject, "previousPageButton") is None
        assert root.findChild(QObject, "nextPageButton") is None
        assert root.findChild(QObject, "queryTreeList") is None
        assert root.property("compactLayout") is False
        assert not [
            warning.toString()
            for warning in values["qml_warnings"]
            if "TypeError" in warning.toString()
            or "ReferenceError" in warning.toString()
            or "is not a type" in warning.toString()
        ]

        root.setWidth(800)
        APPLICATION.processEvents()
        assert root.property("compactLayout") is True
        assert _find(root, "openQueryDrawerButton").property("visible") is True
    finally:
        _close_window(values)


@pytest.mark.parametrize(
    ("window_width", "expected_compact"),
    ((983, False), (651, True)),
)
def test_status_count_cards_use_two_rows_when_content_is_narrow(
    tmp_path,
    window_width,
    expected_compact,
):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        root.setWidth(window_width)
        assert _wait_until(
            lambda: root.width() == window_width
            and root.property("compactLayout") is expected_compact
        )

        status_bar = _find(root, "queryStatusBar")
        assert status_bar.property("visible") is False
        assert values["bridge"].executeStandard()
        APPLICATION.processEvents()
        assert status_bar.property("visible") is True
        _find(root, "queryStatusDetails").setProperty("checked", True)
        card_names = (
            "remoteRowsCountCard",
            "uniqueCandidatesCountCard",
            "localMatchesCountCard",
            "visibleCountCard",
        )
        cards = tuple(_find_visual_item(root, name) for name in card_names)
        assert all(card is not None for card in cards)
        assert _wait_until(
            lambda: all(card.width() > 0 and card.height() > 0 for card in cards)
        )

        positions = tuple(
            card.mapToItem(status_bar, QPointF(0, 0)) for card in cards
        )
        tolerance = 1.5
        assert abs(positions[0].y() - positions[1].y()) <= tolerance
        assert abs(positions[2].y() - positions[3].y()) <= tolerance
        assert positions[2].y() > positions[0].y()
        assert abs(positions[0].x() - positions[2].x()) <= tolerance
        assert abs(positions[1].x() - positions[3].x()) <= tolerance
        assert positions[1].x() > positions[0].x()
        assert all(
            position.x() >= -tolerance
            and position.x() + card.width() <= status_bar.width() + tolerance
            for card, position in zip(cards, positions, strict=True)
        )
        assert abs(cards[0].width() - cards[1].width()) <= tolerance
        assert abs(cards[2].width() - cards[3].width()) <= tolerance

        visible_card = cards[3]
        visible_position = visible_card.mapToItem(
            root.contentItem(), QPointF(0, 0)
        )
        assert visible_position.x() >= -tolerance
        assert (
            visible_position.x() + visible_card.width()
            <= root.width() + tolerance
        )
    finally:
        _close_window(values)


@pytest.mark.parametrize(
    ("button_name", "expected_mode", "expected_expression", "expected_order"),
    (
        ("searchButton", "standard", "cat", None),
        ("globalRankButton", "rank", None, "rank"),
        ("conditionalRankButton", "rank", "cat", "rank"),
        ("latestButton", "latest", None, None),
    ),
)
def test_each_query_button_starts_exactly_one_execution(
    tmp_path,
    button_name,
    expected_mode,
    expected_expression,
    expected_order,
):
    values = _create_window(tmp_path)
    try:
        button = _find(values["root"], button_name)
        assert button.property("enabled") is True
        _click(values["root"], button)
        assert len(values["executor"].start_calls) == 1
        plan = values["executor"].start_calls[0]
        actual_order = plan.remote_order.value if plan.remote_order is not None else None
        assert actual_order == expected_order
        assert values["core"].definition.mode.value == expected_mode
        assert values["core"].definition.normalized_expression == expected_expression
    finally:
        _close_window(values)


def test_ime_return_does_not_execute_and_completion_selection_only_edits(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        _find(root, "advancedConditionsToggle").setProperty("checked", True)
        tags_input = _find(root, "tagsInput")
        tags_input.setProperty("text", "ca OR dog")
        tags_input.setProperty("cursorPosition", 2)
        tags_input.forceActiveFocus()
        root.requestActivate()
        assert _wait_until(
            lambda: _find(root, "suggestionPopup").property("opened")
        )

        QTest.keyClick(root, Qt.Key.Key_Return)
        APPLICATION.processEvents()
        assert values["executor"].start_calls == []
        assert tags_input.property("text") == "cat OR dog"
        assert tags_input.property("cursorPosition") == 3

        tags_input.setProperty("text", "ca")
        tags_input.setProperty("cursorPosition", 2)
        assert _wait_until(
            lambda: _find(root, "suggestionPopup").property("opened")
        )
        QTest.keyClick(root, Qt.Key.Key_Escape)
        assert _wait_until(
            lambda: not _find(root, "suggestionPopup").property("opened")
        )
        assert values["executor"].start_calls == []

        tags_input.setProperty("text", "cat")
        tags_input.setProperty("cursorPosition", 3)

        composing = QInputMethodEvent("猫", [])
        QCoreApplication.sendEvent(tags_input, composing)
        QTest.keyClick(root, Qt.Key.Key_Return)
        assert values["executor"].start_calls == []
        QCoreApplication.sendEvent(tags_input, QInputMethodEvent())

        QTest.keyClick(root, Qt.Key.Key_Return)
        assert len(values["executor"].start_calls) == 1
    finally:
        _close_window(values)


def test_escape_cancels_pending_completion_before_closing_compact_panel(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        root.setWidth(800)
        APPLICATION.processEvents()
        drawer = _find(root, "queryDrawer")
        assert QMetaObject.invokeMethod(
            drawer,
            "open",
            Qt.ConnectionType.DirectConnection,
        )
        assert _wait_until(lambda: drawer.property("opened"))
        _find(root, "advancedConditionsToggle").setProperty("checked", True)
        tags_input = _find(root, "tagsInput")
        tags_input.setProperty("text", "unlisted_tag")
        tags_input.setProperty("cursorPosition", len("unlisted_tag"))
        tags_input.forceActiveFocus()
        root.requestActivate()
        assert _wait_until(lambda: values["tags"].debouncePending)
        assert _find(root, "suggestionPopup").property("opened") is False

        QTest.keyClick(root, Qt.Key.Key_Escape)

        assert values["tags"].debouncePending is False
        assert drawer.property("opened") is True
        QTest.qWait(350)
        assert _find(root, "suggestionPopup").property("opened") is False
    finally:
        _close_window(values)


def test_widening_window_closes_compact_query_drawer(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        root.setWidth(800)
        APPLICATION.processEvents()
        drawer = _find(root, "queryDrawer")
        assert QMetaObject.invokeMethod(
            drawer,
            "open",
            Qt.ConnectionType.DirectConnection,
        )
        assert _wait_until(lambda: drawer.property("opened"))

        root.setWidth(1280)

        assert _wait_until(lambda: not drawer.property("opened"))
        assert root.property("compactLayout") is False
    finally:
        _close_window(values)


def test_clickable_tags_starred_list_groups_and_removal(tmp_path):
    from tests.test_qml_favorites import click, item

    values = _create_window(tmp_path)
    try:
        root, picker, bridge = values["root"], values["picker"], values["bridge"]
        bridge.applyAdvancedText("")
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        assert not _find(root, "tagsInput").isVisible()
        click(root, item(root, "openTagLibraryButton"))
        assert _wait_until(lambda: item(root, "tagLibrary").property("opened"))
        first = picker.rows[0]["key"]
        click(root, item(root, "starTag_" + first))
        click(root, item(root, "tagSection_favorites"))
        assert [row["name"] for row in picker.rows] == [first]
        click(root, item(root, "chooseTag_" + first))
        assert bridge.canonicalExpression == first, (picker.expression, picker.selectedRows, values["qml_warnings"])
        click(root, item(root, "closeTagLibrary"))
        click(root, item(root, "selectedTag_" + first))
        assert not picker.selectedRows
        click(root, item(root, "openTagLibraryButton"))
        click(root, item(root, "tagSection_general"))
        group = _find(root, "tagGroupMode")
        results = [row["key"] for row in picker.rows[:4]]
        QTest.qWait(60)
        for index, name in zip((0, 1, 1, 2), results, strict=True):
            group.setProperty("currentIndex", index)
            choice = item(root, "chooseTag_" + name)
            click(root, choice)
            assert any(row["key"] == name for row in picker.selectedRows), (name, picker.expression)
        assert [row["group"] for row in picker.selectedRows] == ["all", "any", "any", "exclude"]
        assert all(operator in bridge.canonicalExpression for operator in ("AND", "OR", "NOT"))
        assert not values["executor"].start_calls
        click(root, item(root, "closeTagLibrary"))
        _click(root, _find(root, "searchButton"))
        assert len(values["executor"].start_calls) == 1
    finally:
        _close_window(values)


@pytest.mark.parametrize("width", [1280, 820])
def test_manual_and_loaded_drafts_replace_old_choices_and_protect_complex_text(tmp_path, width):
    from tests.test_m2_session_state import _definition
    from tests.test_qml_favorites import click, item

    values = _create_window(tmp_path)
    try:
        root, picker, bridge = values["root"], values["picker"], values["bridge"]
        root.setWidth(width)
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        if width == 820:
            click(root, item(root, "openQueryDrawerButton"))
            assert _wait_until(lambda: _find(root, "queryDrawer").property("opened"))
        toggle = _find(root, "advancedConditionsToggle")
        toggle.setProperty("checked", True)
        _find(root, "tagsInput").setProperty("text", "dog")
        assert [row["name"] for row in picker.selectedRows] == ["dog"]
        toggle.setProperty("checked", False)
        assert bridge.loadDraftDefinition(_definition("bird"))
        assert [row["name"] for row in picker.selectedRows] == ["bird"]
        assert bridge.applyAdvancedText("(cat AND dog) OR bird")
        text = bridge.advancedText
        assert text == bridge.canonicalExpression
        assert not picker.simpleEditable and not picker.selectedRows
        dialog = item(root, "tagLibrary")
        assert QMetaObject.invokeMethod(dialog, "open", Qt.ConnectionType.DirectConnection)
        assert _wait_until(lambda: dialog.property("opened"))
        assert not item(root, "chooseTag_" + picker.rows[0]["key"]).isEnabled()
        click(root, item(root, "closeTagLibrary"))
        toggle.setProperty("checked", True)
        assert _find(root, "tagsInput").property("text") == text
        toggle.setProperty("checked", False)
        assert bridge.advancedText == text
        reset = item(root, "resetComplexTagDraft")
        scroll = item(root, "queryEditorScroll").property("contentItem")
        center = reset.mapToItem(scroll, QPointF(0, reset.height() / 2))
        max_y = max(0, scroll.property("contentHeight") - scroll.height())
        desired_y = scroll.property("contentY") + center.y() - scroll.height() / 2
        scroll.setProperty("contentY", max(0, min(max_y, desired_y)))
        APPLICATION.processEvents()
        click(root, reset)
        assert picker.simpleEditable and not bridge.advancedText and not values["executor"].start_calls
    finally:
        _close_window(values)


def test_sort_direction_and_filter_text_survive_workspace_recreation(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        bridge = values["bridge"]
        tabs = _find(root, "workspaceTabs")
        tabs.setProperty("currentIndex", 1)
        APPLICATION.processEvents()
        sort_field = _find(root, "sortFieldInput")
        sort_field.setProperty("currentIndex", 1)
        assert QMetaObject.invokeMethod(
            sort_field,
            "activated",
            Qt.ConnectionType.DirectConnection,
            Q_ARG(int, 1),
        )
        assert bridge.draftFormValues["sortField"] == "score"
        assert bridge.draftFormValues["sortDirection"] == "descending"
        assert bridge.hasDraftError is False

        score_input = _find(root, "minimumScoreInput")
        score_input.setProperty("text", "17")
        assert QMetaObject.invokeMethod(
            score_input,
            "textEdited",
            Qt.ConnectionType.DirectConnection,
        )
        assert bridge.draftFormValues["minimumScore"] == "17"

        root.setWidth(800)
        APPLICATION.processEvents()
        replacement = _find(root, "minimumScoreInput")
        assert replacement is not score_input
        assert replacement.property("text") == "17"
        assert bridge.draftFormValues["minimumScore"] == "17"
    finally:
        _close_window(values)


@pytest.mark.parametrize(
    ("field_index", "field_value"),
    (
        (1, "score"),
        (2, "fav_count"),
        (3, "created_at"),
        (4, "post_id"),
    ),
)
def test_numeric_sort_fields_only_offer_ascending_and_descending(
    tmp_path,
    field_index,
    field_value,
):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        bridge = values["bridge"]
        _find(root, "workspaceTabs").setProperty("currentIndex", 1)
        sort_field = _find(root, "sortFieldInput")
        direction = _find(root, "sortDirectionInput")
        sort_field.setProperty("currentIndex", field_index)
        assert QMetaObject.invokeMethod(
            sort_field,
            "activated",
            Qt.ConnectionType.DirectConnection,
            Q_ARG(int, field_index),
        )

        assert bridge.draftFormValues["sortField"] == field_value
        assert bridge.draftFormValues["sortDirection"] == "descending"
        assert direction.property("count") == 2
        assert direction.property("currentValue") == "descending"
        assert bridge.hasDraftError is False

        direction.setProperty("currentIndex", 0)
        assert QMetaObject.invokeMethod(
            direction,
            "activated",
            Qt.ConnectionType.DirectConnection,
            Q_ARG(int, 0),
        )
        assert direction.property("currentValue") == "ascending"
        assert bridge.draftFormValues["sortDirection"] == "ascending"
        assert bridge.hasDraftError is False
    finally:
        _close_window(values)


def test_source_and_rank_sort_fields_only_offer_original_direction(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        bridge = values["bridge"]
        _find(root, "workspaceTabs").setProperty("currentIndex", 1)
        sort_field = _find(root, "sortFieldInput")
        direction = _find(root, "sortDirectionInput")

        assert sort_field.property("currentValue") == "source_order"
        assert direction.property("count") == 1
        assert direction.property("currentValue") == "original"
        assert direction.property("enabled") is False
        assert bridge.hasDraftError is False

        assert bridge.setDraftMode("rank", False) is True
        sort_field.setProperty("currentIndex", 5)
        assert QMetaObject.invokeMethod(
            sort_field,
            "activated",
            Qt.ConnectionType.DirectConnection,
            Q_ARG(int, 5),
        )
        assert bridge.draftFormValues["sortField"] == "rank"
        assert bridge.draftFormValues["sortDirection"] == "original"
        assert direction.property("count") == 1
        assert direction.property("currentValue") == "original"
        assert direction.property("enabled") is False
        assert bridge.hasDraftError is False
    finally:
        _close_window(values)


def test_cancel_button_uses_unified_session_entry_once(tmp_path):
    values = _create_window(tmp_path)
    try:
        _click(values["root"], _find(values["root"], "searchButton"))
        assert values["bridge"].canCancel is True
        assert values["executor"]._active is True
        assert values["executor"].cancel_calls == 0
        _click(values["root"], _find(values["root"], "cancelButton"))

        assert values["executor"].cancel_calls == 1
        assert len(values["executor"].start_calls) == 1
        assert values["executor"].snapshot.state == QueryExecutionState.PARTIAL_CANCELLED
    finally:
        _close_window(values)


def test_refresh_retry_view_and_history_buttons_each_call_once(tmp_path):
    refresh_values = _create_window(tmp_path / "refresh")
    try:
        root = refresh_values["root"]
        executor = refresh_values["executor"]
        _click(root, _find(root, "searchButton"))
        executor.accept_first_page()
        assert refresh_values["bridge"].canRefresh is True
        _click(root, _find(root, "refreshButton"))
        assert len(executor.start_calls) == 2
    finally:
        _close_window(refresh_values)

    retry_values = _create_window(tmp_path / "retry")
    try:
        root = retry_values["root"]
        executor = retry_values["executor"]
        _click(root, _find(root, "searchButton"))
        executor.accept_first_page()
        executor.fail_current_page()
        assert retry_values["bridge"].canRetry is True
        _click(root, _find(root, "retryButton"))
        assert executor.retry_calls == 1
    finally:
        _close_window(retry_values)

    view_values = _create_window(tmp_path / "view")
    try:
        root = view_values["root"]
        executor = view_values["executor"]
        bridge = view_values["bridge"]
        _click(root, _find(root, "searchButton"))
        executor.accept_first_page()
        form = dict(bridge.draftFormValues)
        form["minimumScore"] = "10"
        assert bridge.updateDraftForm(form) is True
        assert bridge.canApplyView is True
        _click(root, _find(root, "applyViewButton"))
        assert view_values["core"].view_generation == 1
        assert len(executor.start_calls) == 1
    finally:
        _close_window(view_values)

    history_values = _create_window(tmp_path / "history")
    try:
        root = history_values["root"]
        executor = history_values["executor"]
        session = history_values["session"]
        _click(root, _find(root, "searchButton"))
        executor.accept_first_page()
        assert session.historyModel.count == 1
        session.selectHistory(0)
        assert session.canRestoreSelected is True
        _click(root, _find(root, "restoreQueryButton"))
        assert len(executor.start_calls) == 2
    finally:
        _close_window(history_values)


class _StatusController(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.values = {
            "queryState": "idle",
            "oldGalleryVisible": False,
            "remoteRows": 0,
            "uniqueCandidates": 0,
            "localMatches": 0,
            "visibleCount": 0,
            "failureErrorText": "",
            "statusText": "尚未开始查询",
            "failureBranch": -1,
            "failurePage": 0,
            "failureHttpStatus": 0,
            "canCancel": False,
        }

    def update(self, **values) -> None:
        self.values.update(values)
        self.changed.emit()

    queryState = Property(str, lambda self: self.values["queryState"], notify=changed)
    oldGalleryVisible = Property(
        bool, lambda self: self.values["oldGalleryVisible"], notify=changed
    )
    remoteRows = Property(int, lambda self: self.values["remoteRows"], notify=changed)
    uniqueCandidates = Property(
        int, lambda self: self.values["uniqueCandidates"], notify=changed
    )
    localMatches = Property(
        int, lambda self: self.values["localMatches"], notify=changed
    )
    visibleCount = Property(
        int, lambda self: self.values["visibleCount"], notify=changed
    )
    failureErrorText = Property(
        str, lambda self: self.values["failureErrorText"], notify=changed
    )
    statusText = Property(str, lambda self: self.values["statusText"], notify=changed)
    failureBranch = Property(
        int, lambda self: self.values["failureBranch"], notify=changed
    )
    failurePage = Property(int, lambda self: self.values["failurePage"], notify=changed)
    failureHttpStatus = Property(
        int, lambda self: self.values["failureHttpStatus"], notify=changed
    )
    canCancel = Property(bool, lambda self: self.values["canCancel"], notify=changed)


class _StatusSession(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.cancel_calls = 0

    @Slot(result=bool)
    def cancelM2Query(self) -> bool:
        self.cancel_calls += 1
        return True


def test_status_bar_distinguishes_five_empty_result_states():
    engine = QQmlApplicationEngine()
    controller = _StatusController()
    session = _StatusSession()
    component = QQmlComponent(
        engine,
        QUrl.fromLocalFile(str(QML_DIRECTORY / "QueryStatusBar.qml")),
    )
    item = component.createWithInitialProperties(
        {"controller": controller, "sessionController": session}
    )
    assert item is not None, [error.toString() for error in component.errors()]
    cases = (
        ({}, "暂无作品"),
        ({"queryState": "complete"}, "没有找到作品"),
        (
            {"queryState": "complete", "remoteRows": 4},
            "没有找到作品",
        ),
        (
            {"queryState": "complete", "remoteRows": 4, "uniqueCandidates": 3},
            "没有作品符合当前标签条件",
        ),
        (
            {
                "queryState": "complete",
                "remoteRows": 4,
                "uniqueCandidates": 3,
                "localMatches": 2,
            },
            "没有作品符合当前筛选条件",
        ),
        (
            {"queryState": "failed", "oldGalleryVisible": True},
            "当前查询失败、取消或受限，画廊仍显示上一查询结果",
        ),
    )
    try:
        for values, expected in cases:
            controller.values.update(
                {
                    "queryState": "idle",
                    "oldGalleryVisible": False,
                    "remoteRows": 0,
                    "uniqueCandidates": 0,
                    "localMatches": 0,
                    "visibleCount": 0,
                }
            )
            controller.update(**values)
            APPLICATION.processEvents()
            assert item.property("emptyStateText") == expected
        controller.update(queryState="running", oldGalleryVisible=True)
        APPLICATION.processEvents()
        assert item.property("emptyStateText") == "正在加载作品…"
    finally:
        item.deleteLater()
        engine.deleteLater()
        APPLICATION.processEvents()


def test_detail_tag_menu_has_new_query_and_draft_only_actions(tmp_path):
    values = _create_window(tmp_path)
    try:
        core = values["core"]
        core.posts_model.set_posts((_post(),))
        root = values["root"]
        assert QMetaObject.invokeMethod(
            root,
            "openPostDetails",
            Qt.ConnectionType.DirectConnection,
            Q_ARG("QVariant", 0),
        )
        assert _wait_until(lambda: values["details"].isOpen)
        assert _wait_until(
            lambda: _find_visual_item(root, "detailTag_blue_sky") is not None
        )
        tag_button = _find_visual_item(root, "detailTag_blue_sky")
        _click(root, tag_button)
        assert _wait_until(
            lambda: _find_visual_item(
                root, "detailTagAddToQuery_blue_sky"
            ) is not None
        )
        add_action = _find_visual_item(root, "detailTagAddToQuery_blue_sky")
        assert add_action.property("visible") is True
        assert QMetaObject.invokeMethod(
            add_action,
            "triggered",
            Qt.ConnectionType.DirectConnection,
        )
        APPLICATION.processEvents()
        assert values["details"].isOpen is True
        assert values["executor"].start_calls == []
        assert "blue_sky" in values["bridge"].canonicalExpression

        _click(root, tag_button)
        assert _wait_until(
            lambda: _find_visual_item(
                root, "detailTagNewQuery_blue_sky"
            ) is not None
        )
        new_action = _find_visual_item(root, "detailTagNewQuery_blue_sky")
        assert QMetaObject.invokeMethod(
            new_action,
            "triggered",
            Qt.ConnectionType.DirectConnection,
        )
        APPLICATION.processEvents()
        assert values["details"].isOpen is False
        assert len(values["executor"].start_calls) == 1
    finally:
        _close_window(values)


def test_detail_drawer_closes_after_tag_starts_new_query(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        root.setWidth(820)
        root.setHeight(600)
        values["core"].posts_model.set_posts((_post(),))
        assert QMetaObject.invokeMethod(
            root, "openPostDetails", Qt.ConnectionType.DirectConnection,
            Q_ARG("QVariant", 0),
        )
        APPLICATION.processEvents()
        drawer = _find(root, "detailInformationDrawer")
        assert QMetaObject.invokeMethod(drawer, "open", Qt.ConnectionType.DirectConnection)
        assert _wait_until(lambda: drawer.property("opened"))
        assert values["details"].activateTag("blue_sky")
        assert _wait_until(lambda: not drawer.property("opened"))
        assert values["details"].isOpen is False
        assert len(values["executor"].start_calls) == 1
    finally:
        _close_window(values)


def test_hidden_detail_layout_keeps_active_history_gallery_position(tmp_path):
    values = _create_window(tmp_path)
    try:
        root = values["root"]
        bridge = values["bridge"]
        executor = values["executor"]
        session = values["session"]
        assert bridge.executeStandard()
        executor.accept_first_page()
        executor.snapshot = QueryExecutionSnapshot(
            executor.current_execution_id,
            QueryExecutionState.COMPLETE,
            QueryExecutionCounts(30, 30, 30),
            tuple(_post(index + 1) for index in range(30)),
            (),
        )
        executor.snapshotChanged.emit(executor.snapshot)
        assert _wait_until(lambda: session.activeHistoryId > 0)
        APPLICATION.processEvents()
        QTest.qWait(30)
        grid = _find(root, "galleryGrid")
        grid.setProperty("contentY", 340.0)
        APPLICATION.processEvents()
        assert QMetaObject.invokeMethod(root, "reportGalleryPosition", Qt.ConnectionType.DirectConnection)
        before = session._gallery_position
        assert before is not None and before.query_id == session.activeHistoryId
        assert before.scroll_position == 340.0
        assert QMetaObject.invokeMethod(
            root, "openPostDetails", Qt.ConnectionType.DirectConnection,
            Q_ARG("QVariant", 4),
        )
        APPLICATION.processEvents()
        assert session._gallery_position == before
        grid.setProperty("contentY", 900.0)
        assert QMetaObject.invokeMethod(root, "reportGalleryPosition", Qt.ConnectionType.DirectConnection)
        APPLICATION.processEvents()
        assert session._gallery_position == before
        session.save_final_state()
        saved = HistoryRepository(Database(tmp_path / "qml.sqlite3")).get_query(session.activeHistoryId)
        assert saved.scroll_position == before.scroll_position
        assert saved.anchor_post_id == before.anchor_post_id
        assert saved.anchor_index == before.anchor_index
    finally:
        _close_window(values)


def test_m2_qml_sources_remove_page_navigation_and_history_page_wording():
    main_source = (QML_DIRECTORY / "M2Main.qml").read_text(encoding="utf-8")
    history_source = (QML_DIRECTORY / "HistoryPanel.qml").read_text(encoding="utf-8")

    for forbidden in (
        "previousPageButton",
        "nextPageButton",
        "pageRequestCompleted",
        "updateGalleryPosition(",
        "searchController.search(",
        "searchController.busy",
    ):
        assert forbidden not in main_source
    assert "第 %1 页" not in main_source
    assert "第 %1 页" not in history_source
