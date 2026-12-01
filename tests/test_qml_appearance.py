from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, QUrl, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtQml import QQmlComponent, QQmlExpression

from danbooru_multi_search.app.bootstrap import initialize_runtime
from danbooru_multi_search.core.settings import AppSettings, SettingsError
from danbooru_multi_search.storage.settings import SettingsStore
from danbooru_multi_search.danbooru.models import DanbooruPost
from danbooru_multi_search.ui.launcher import create_qml_engine
from danbooru_multi_search.ui.window_state import ScreenGeometry, WindowGeometry


APPLICATION = QGuiApplication.instance() or QGuiApplication([])


class NoNetworkManager:
    def get(self, _request):
        raise AssertionError("Appearance must not request remote metadata")


def _wait_until(predicate):
    for _ in range(100):
        APPLICATION.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    return predicate()


def _window(tmp_path, *, wide=False):
    runtime = initialize_runtime(tmp_path)
    engine, bridge = create_qml_engine(
        APPLICATION,
        danbooru_base_url="https://example.invalid",
        network_manager=NoNetworkManager(),
        runtime=runtime,
        screen_geometries=(
            (ScreenGeometry(WindowGeometry(0, 0, 1280, 820), primary=True),)
            if wide else None
        ),
    )
    root = engine.rootObjects()[0]
    session = engine.rootContext().contextProperty("sessionController").parent()
    return engine, root, session, bridge, runtime


def _close(engine, root, session):
    session.shutdown()
    root.close()
    engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    APPLICATION.processEvents()


def test_theme_switches_real_qml_and_appearance_controls_fit_minimum_window(tmp_path):
    engine, root, session, bridge, runtime = _window(tmp_path)
    try:
        appearance = session.appearance_controller
        original_revision = bridge.postsModel.revision
        assert appearance.setTheme("dark")
        APPLICATION.processEvents()
        assert root.property("color") == QColor("#121419")
        assert appearance.setTheme("light")
        APPLICATION.processEvents()
        assert root.property("color") == QColor("#eef1f6")
        assert bridge.postsModel.revision == original_revision
        root.setProperty("width", 820)
        root.setProperty("height", 600)
        APPLICATION.processEvents()
        button = root.findChild(QObject, "appearanceButton")
        assert button is not None and button.property("visible")
        assert QMetaObject.invokeMethod(button, "clicked", Qt.ConnectionType.DirectConnection)
        panel = root.findChild(QObject, "appearancePanel")
        assert _wait_until(lambda: panel.property("opened"))
        assert panel.property("width") <= root.property("width") - 32
        assert panel.property("height") <= root.property("height") - 32
        assert root.findChild(QObject, "chooseBackgroundButton") is not None
        assert root.findChild(QObject, "backgroundBrightnessSlider") is not None
        assert QQuickStyle.name() == "Basic"
        choose = root.findChild(QObject, "chooseBackgroundButton")
        choice = root.findChild(QObject, "themeChoice")
        assert choose.property("height") >= 36
        assert choice.property("height") >= 36
        assert choose.property("font").pixelSize() == 14
        assert appearance.setTheme("dark")
        APPLICATION.processEvents()
        assert choose.property("background").property("color").lightnessF() < 0.5
        assert choice.property("background").property("color").lightnessF() < 0.5
        choose.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        APPLICATION.processEvents()
        assert choose.property("visualFocus") is True
        outline = QQmlExpression(engine.rootContext(), choose.property("background"), "border.width")
        assert outline.evaluate()[0] == 2
        assert bridge.applyAdvancedText("cat")
        APPLICATION.processEvents()
        search = root.findChild(QObject, "searchButton")
        theme = root.property("theme")
        assert search.property("contentItem").property("color") == theme.property("accentForeground")
        large = root.findChild(QObject, "detailLargeButton")
        assert large.property("checked") is True
        assert large.property("background").property("color") == theme.property("selected")
        assert appearance.setTheme("light")
        APPLICATION.processEvents()
        assert choose.property("background").property("color").lightnessF() > 0.5
        assert SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings()).theme == "light"
    finally:
        _close(engine, root, session)


def test_button_transparency_slider_mouse_keyboard_persistence_and_failure(tmp_path, monkeypatch):
    engine, root, session, _bridge, runtime = _window(tmp_path)
    try:
        root.setWidth(820)
        root.setHeight(600)
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        panel = root.findChild(QObject, "appearancePanel")
        assert QMetaObject.invokeMethod(panel, "open", Qt.ConnectionType.DirectConnection)
        assert _wait_until(lambda: panel.property("opened"))
        slider = root.findChild(QObject, "buttonBackgroundTransparencySlider")
        point = slider.mapToScene(QPointF(slider.width() * 0.65, slider.height() / 2))
        position = QPoint(round(point.x()), round(point.y()))
        assert 0 <= position.x() < root.width() and 0 <= position.y() < root.height()
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, pos=position)
        appearance = session.appearance_controller
        assert _wait_until(lambda: appearance.buttonBackgroundTransparency > 0.5)
        mouse_value = appearance.buttonBackgroundTransparency
        slider.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(root, Qt.Key.Key_Right)
        assert _wait_until(lambda: appearance.buttonBackgroundTransparency > mouse_value)
        confirmed = appearance.buttonBackgroundTransparency
        saved = SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings())
        assert saved.button_background_transparency == confirmed

        def fail_save(_settings):
            raise SettingsError("simulated disk failure")

        monkeypatch.setattr(session.settings_controller._store, "save", fail_save)
        QTest.keyClick(root, Qt.Key.Key_Right)
        assert _wait_until(lambda: "simulated disk failure" in appearance.statusText)
        assert slider.property("value") == confirmed
        assert appearance.buttonBackgroundTransparency == confirmed
        assert root.findChild(QObject, "appearanceStatus").property("text") == appearance.statusText
        assert SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings()) == saved
    finally:
        _close(engine, root, session)


def test_button_transparency_drag_previews_without_saving_until_release(tmp_path, monkeypatch):
    engine, root, session, _bridge, runtime = _window(tmp_path)
    try:
        root.setWidth(820)
        root.setHeight(600)
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        panel = root.findChild(QObject, "appearancePanel")
        assert QMetaObject.invokeMethod(panel, "open", Qt.ConnectionType.DirectConnection)
        assert _wait_until(lambda: panel.property("opened"))
        slider = root.findChild(QObject, "buttonBackgroundTransparencySlider")
        background = root.findChild(QObject, "chooseBackgroundButton").property("background")
        appearance = session.appearance_controller
        baseline_alpha = background.property("color").alphaF()
        calls, fail = [], False
        original_save = session.settings_controller._store.save

        def save(settings):
            calls.append(settings)
            if fail:
                raise SettingsError("drag save failure")
            original_save(settings)

        monkeypatch.setattr(session.settings_controller._store, "save", save)

        def drag(fractions, confirmed):
            handle = slider.property("handle")
            start = handle.mapToScene(QPointF(handle.width() / 2, handle.height() / 2)).toPoint()
            point = start
            QTest.mousePress(root, Qt.MouseButton.LeftButton, pos=start)
            try:
                for fraction in fractions:
                    point = slider.mapToScene(QPointF(slider.width() * fraction, slider.height() / 2)).toPoint()
                    QTest.mouseMove(root, point, delay=25)
                    APPLICATION.processEvents()
                    assert slider.property("pressed")
                    preview = appearance.displayButtonBackgroundTransparency
                    assert abs(preview - slider.property("value")) < 0.001
                    assert preview != confirmed and appearance.buttonBackgroundTransparency == confirmed
                    assert not calls
                    assert abs(background.property("color").alphaF() - baseline_alpha * (1 - preview)) < 0.003
            finally:
                QTest.mouseRelease(root, Qt.MouseButton.LeftButton, pos=point)

        drag((0.3, 0.6, 0.8), 0)
        confirmed = appearance.buttonBackgroundTransparency
        assert confirmed > 0.7 and len(calls) == 1
        assert appearance.displayButtonBackgroundTransparency == confirmed
        saved = SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings())
        assert saved.button_background_transparency == confirmed
        calls.clear()
        fail = True
        drag((0.5, 0.2), confirmed)
        assert len(calls) == 1 and "drag save failure" in appearance.statusText
        assert appearance.displayButtonBackgroundTransparency == appearance.buttonBackgroundTransparency == confirmed
        assert _wait_until(lambda: slider.property("value") == confirmed)
        assert SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings()) == saved
    finally:
        _close(engine, root, session)


def test_action_button_transparency_changes_only_fill_and_keeps_foreground_states(tmp_path):
    engine, root, session, _bridge, _runtime = _window(tmp_path)
    try:
        button = root.findChild(QObject, "chooseBackgroundButton")
        appearance = session.appearance_controller
        background = button.property("background")
        content = button.property("contentItem")
        theme = root.property("theme")
        assert background.property("color") == theme.property("surface")
        for mode in ("light", "dark"):
            assert appearance.setTheme(mode)
            for transparency in (0.5, 1.0):
                assert appearance.setButtonBackgroundTransparency(transparency)
                APPLICATION.processEvents()
                assert abs(background.property("color").alphaF() - theme.property("surface").alphaF() * (1 - transparency)) < 0.001
                assert button.property("opacity") == content.property("opacity") == 1
                assert content.property("color").alphaF() == 1
                button.setProperty("primary", True)
                APPLICATION.processEvents()
                if transparency == 1:
                    assert content.property("color") == theme.property("text")
                button.setProperty("primary", False)
                button.setProperty("checkable", True)
                button.setProperty("checked", True)
                APPLICATION.processEvents()
                border = QQmlExpression(engine.rootContext(), background, "border.color").evaluate()[0]
                assert border == theme.property("accent") and border.alphaF() == 1
                button.setProperty("checked", False)
                button.setProperty("down", True)
                APPLICATION.processEvents()
                assert QQmlExpression(engine.rootContext(), background, "border.width").evaluate()[0] == 2
                button.setProperty("down", False)
            button.setProperty("enabled", False)
            APPLICATION.processEvents()
            assert content.property("color") == theme.property("subtleText")
            button.setProperty("enabled", True)
        assert appearance.setButtonBackgroundTransparency(0)
        button.setProperty("primary", True)
        APPLICATION.processEvents()
        assert content.property("color") == theme.property("accentForeground")
        assert background.property("color") == theme.property("accent")
    finally:
        _close(engine, root, session)


def test_basic_button_fills_update_existing_and_new_controls_without_fading_indicators(tmp_path):
    engine, root, session, _bridge, _runtime = _window(tmp_path, wide=True)
    samples = (
        ("Plain", 'text: "Plain"'), ("Tool", 'text: "Tool"'),
        ("Tab", 'text: "Tab"; checked: true'), ("RowButton", 'text: "Row"'),
        ("MenuEntry", 'text: "Menu"; checkable: true; checked: true'),
        ("Check", 'text: "Check"; checked: true'),
        ("Choice", 'model: ["first", "second"]; editable: true'),
        ("Step", 'from: 0; to: 10; value: 5'),
    )
    source = "import QtQuick\nimport QtQuick.Controls\nItem { width: 280; height: 400; z: 1000; " + "".join(
        f'AppControls.{kind} {{ objectName: "sample{kind}"; width: 260; height: 40; y: {row * 48}; {options} }}'
        for row, (kind, options) in enumerate(samples)
    ) + "}"
    component = QQmlComponent(engine)
    qml_path = Path(__file__).resolve().parents[1] / "src/danbooru_multi_search/ui/qml/samples.qml"
    component.setData(source.encode(), QUrl.fromLocalFile(str(qml_path)))
    assert component.status() == QQmlComponent.Status.Ready, [error.toString() for error in component.errors()]

    def create_samples():
        sample = component.create(engine.rootContext())
        assert sample is not None
        sample.setParent(root)
        sample.setParentItem(root.contentItem())
        sample.setX(400)
        sample.setY(40)
        return sample, {kind: sample.findChild(QObject, "sample" + kind) for kind, _ in samples}

    def fills(controls):
        items = []
        for kind, control in controls.items():
            items.append(control.property("indicator") if kind == "Check" else control.property("background"))
        step = controls["Step"]
        items.extend(QQmlExpression(engine.rootContext(), step, f"{direction}.indicator").evaluate()[0]
                     for direction in ("up", "down"))
        assert all(item is not None for item in items)
        return items

    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        _sample, controls = create_samples()
        for kind, control in controls.items():
            if kind not in {"Choice", "Step"}:
                control.setProperty("down", True)
        background_items = fills(controls)
        input_background = root.findChild(QObject, "workSearchInput").property("background")
        popup_background = root.findChild(QObject, "appearancePanel").property("background")
        appearance = session.appearance_controller
        for mode in ("light", "dark"):
            assert appearance.setTheme(mode)
            assert appearance.setButtonBackgroundTransparency(0)
            APPLICATION.processEvents()
            baseline = [item.property("color").alphaF() * item.property("opacity") for item in background_items]
            choice_input = controls["Choice"].property("contentItem").property("background")
            surfaces = (input_background, popup_background, choice_input)
            surface_alphas = [item.property("color").alphaF() for item in surfaces]
            for transparency in (0.5, 1.0):
                assert appearance.setButtonBackgroundTransparency(transparency)
                APPLICATION.processEvents()
                for item, alpha in zip(background_items, baseline, strict=True):
                    assert abs(item.property("color").alphaF() * item.property("opacity") - alpha * (1 - transparency)) < 0.003, (
                        item.parentItem().objectName(), transparency, item.property("color"), alpha)
                for item, alpha in zip(surfaces, surface_alphas, strict=True):
                    assert abs(item.property("color").alphaF() - alpha * (1 - transparency)) < 0.003
                for control in controls.values():
                    content = control.property("contentItem")
                    assert control.property("opacity") == content.property("opacity") == 1
                    assert content.property("color").alphaF() > 0
            check, choice, step = controls["Check"], controls["Choice"], controls["Step"]
            marks = [child for child in check.property("indicator").childItems() if child.isVisible()]
            assert marks and all(mark.property("color").alphaF() == 1 for mark in marks)
            arrow = choice.property("indicator")
            assert arrow.isVisible() and arrow.property("opacity") == arrow.property("color").alphaF() == 1
            for direction in ("up", "down"):
                indicator = QQmlExpression(engine.rootContext(), step, direction + ".indicator").evaluate()[0]
                assert indicator.childItems() and all(mark.property("color").alphaF() == 1 for mark in indicator.childItems())
            plain = controls["Plain"]
            plain.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            APPLICATION.processEvents()
            assert plain.property("visualFocus")
            assert QQmlExpression(engine.rootContext(), plain.property("background"), "border.width").evaluate()[0] == 2
            assert QQmlExpression(engine.rootContext(), plain.property("background"), "border.color").evaluate()[0].alphaF() == 1
        _late, later = create_samples()
        assert all(item.property("color").alphaF() == 0 for item in fills(later))
        controls["Check"].setProperty("down", False)
        controls["Check"].setProperty("checked", False)
        check = controls["Check"]
        point = check.mapToScene(QPointF(15, check.height() / 2)).toPoint()
        _late.setVisible(False)
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, pos=point)
        assert check.property("checked") is True
        choice = controls["Choice"]
        arrow = choice.property("indicator")
        point = arrow.mapToScene(QPointF(arrow.width() / 2, arrow.height() / 2)).toPoint()
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, pos=point)
        def popup_value(expression):
            return QQmlExpression(engine.rootContext(), choice, expression).evaluate()[0]

        assert _wait_until(lambda: popup_value("popup.opened"))
        assert popup_value("popup.opacity") == 1 and popup_value("popup.background.color.a") == 0
        QTest.keyClick(root, Qt.Key.Key_Down)
        QTest.keyClick(root, Qt.Key.Key_Return)
        assert _wait_until(lambda: choice.property("currentIndex") == 1 and not popup_value("popup.visible"))
        step = controls["Step"]
        up = QQmlExpression(engine.rootContext(), step, "up.indicator").evaluate()[0]
        point = up.mapToScene(QPointF(up.width() / 2, up.height() / 2)).toPoint()
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, pos=point)
        assert step.property("value") == 6
    finally:
        _close(engine, root, session)


def test_actual_tabs_tag_library_and_post_controls_follow_button_transparency(tmp_path):
    from tests.test_favorite_controller import post
    from tests.test_qml_favorites import click, item, wait

    engine, root, session, bridge, _runtime = _window(tmp_path, wide=True)
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        bridge.postsModel.set_posts((post(1),))
        assert wait(lambda: item(root, "postSelect_1").isVisible())
        check = item(root, "postSelect_1")
        tabs = item(root, "workspaceTabs")
        tab = QQmlExpression(engine.rootContext(), tabs, "itemAt(0)").evaluate()[0]
        card_button = item(root, "postFavorite_1")
        click(root, item(root, "openTagLibraryButton"))
        library = item(root, "tagLibrary")
        assert wait(lambda: library.property("opened"))
        picker = session.tag_picker
        name = picker.rows[0]["name"]
        entry = item(root, "chooseTag_" + name)
        row_fill = entry.parentItem().parentItem()
        star = item(root, "starTag_" + name)
        star.setProperty("down", True)
        backgrounds = (tabs.property("background"), tab.property("background"),
                       row_fill, star.property("background"), check.property("indicator"),
                       card_button.property("background"))
        baseline = [background.property("color").alphaF() * background.property("opacity") for background in backgrounds]
        panel_color = library.property("background").property("color")
        for transparency in (0.5, 1.0):
            assert session.appearance_controller.setButtonBackgroundTransparency(transparency)
            APPLICATION.processEvents()
            for background, alpha in zip(backgrounds, baseline, strict=True):
                assert abs(background.property("color").alphaF() * background.property("opacity") - alpha * (1 - transparency)) < 0.003
            assert abs(library.property("background").property("color").alphaF() - panel_color.alphaF() * (1 - transparency)) < 0.003
            assert star.property("contentItem").property("opacity") == card_button.property("contentItem").property("opacity") == 1
        star.setProperty("down", False)
        click(root, star)
        assert wait(lambda: any(row["name"] == name and row["favorite"] for row in picker.rows))
        click(root, item(root, "closeTagLibrary"))
        assert wait(lambda: not library.property("opened"))
        click(root, item(root, "postSelect_1"))
        assert session.gallery_selection.selectedCount == 1
        second_tab = QQmlExpression(engine.rootContext(), tabs, "itemAt(1)").evaluate()[0]
        click(root, second_tab)
        assert tabs.property("currentIndex") == 1 and second_tab.property("checked")
    finally:
        _close(engine, root, session)


def test_transparent_panels_reveal_wallpaper_pixels_and_keep_foreground_image(tmp_path):
    from tests.test_favorite_controller import post
    from tests.test_qml_favorites import click, item, wait

    wallpaper_color, picture_color = QColor("#3487a1"), QColor("#d13b8e")
    paths = []
    for name, color in (("wallpaper", wallpaper_color), ("post", picture_color)):
        path = tmp_path / (name + ".png")
        image = QImage(64, 64, QImage.Format.Format_RGB32)
        image.fill(color)
        assert image.save(str(path))
        paths.append(path)
    engine, root, session, bridge, runtime = _window(tmp_path, wide=True)
    try:
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        appearance = session.appearance_controller
        assert appearance.selectBackground(QUrl.fromLocalFile(str(paths[0])))
        assert appearance.setBackgroundAdjustments(0, 0, 1)
        assert wait(lambda: item(root, "applicationBackground").property("imageReady"))
        bridge.postsModel.set_posts((post(1, url=QUrl.fromLocalFile(str(paths[1])).toString()),))
        assert wait(lambda: item(root, "thumbnail_1").property("implicitWidth") > 0)
        thumbnail = item(root, "thumbnail_1")
        card = item(root, "postCard_1")
        sidebar = item(root, "workspaceTabs").parentItem().parentItem()
        gallery = item(root, "galleryGrid").parentItem()
        panel = item(root, "appearancePanel")

        def pixels(areas):
            APPLICATION.processEvents()
            QTest.qWait(25)
            rendered = root.grabWindow()
            assert not rendered.isNull(), "software-rendered window must provide actual pixels"
            ratio = rendered.width() / root.width()
            return [rendered.pixelColor(round(point.x() * ratio), round(point.y() * ratio))
                    for area, local in areas for point in (area.mapToScene(local),)]

        def distance(first, second):
            return max(abs(a - b) for a, b in zip(first.getRgb()[:3], second.getRgb()[:3], strict=True))

        blank_areas = [(area, QPointF(5, area.height() / 2)) for area in (sidebar, gallery, card)]
        image_area = (thumbnail, QPointF(thumbnail.width() / 2, thumbnail.height() / 2))
        original_image = None
        for mode in ("light", "dark", "light"):
            assert appearance.setTheme(mode)
            assert appearance.setButtonBackgroundTransparency(0)
            opaque = pixels(blank_areas)
            assert all(distance(color, wallpaper_color) > 20 for color in opaque)
            for transparency in (0.5, 1.0):
                appearance.previewButtonBackgroundTransparency(transparency)
                actual = pixels(blank_areas + [image_area])
                for color, old in zip(actual[:-1], opaque, strict=True):
                    assert distance(color, wallpaper_color) < distance(old, wallpaper_color)
                    if transparency == 1:
                        assert distance(color, wallpaper_color) <= 2
                assert distance(actual[-1], picture_color) <= 2
                original_image = actual[-1] if original_image is None else original_image
                assert actual[-1] == original_image and thumbnail.property("opacity") == 1
            assert appearance.setButtonBackgroundTransparency(0)
            click(root, item(root, "appearanceButton"))
            assert wait(lambda: panel.property("opened"))
            popup_area = [(panel.property("background"), QPointF(8, panel.property("height") / 2))]
            opaque_popup = pixels(popup_area)[0]
            assert distance(opaque_popup, wallpaper_color) > 20
            for transparency in (0.5, 1.0):
                appearance.previewButtonBackgroundTransparency(transparency)
                color = pixels(popup_area)[0]
                assert distance(color, wallpaper_color) < distance(opaque_popup, wallpaper_color)
                if transparency == 1:
                    assert distance(color, wallpaper_color) <= 2
            assert panel.property("opacity") == 1
            assert item(root, "chooseBackgroundButton").property("contentItem").property("color").alphaF() == 1
            assert appearance.setButtonBackgroundTransparency(1)
            QTest.keyClick(root, Qt.Key.Key_Escape)
            assert wait(lambda: not panel.property("opened"))
        saved = SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings())
        assert saved.button_background_transparency == 1 and saved.background_mask == 0
    finally:
        _close(engine, root, session)


def test_local_background_loads_adjusts_and_bad_image_keeps_path_with_default(tmp_path):
    image_path = (tmp_path / "背景 100%.png").resolve()
    image = QImage(32, 24, QImage.Format.Format_ARGB32)
    image.fill(QColor("#6699cc"))
    assert image.save(str(image_path))
    engine, root, session, _bridge, runtime = _window(tmp_path)
    try:
        appearance = session.appearance_controller
        background = root.findChild(QObject, "applicationBackground")
        assert appearance.selectBackground(QUrl.fromLocalFile(str(image_path)))
        assert _wait_until(lambda: background.property("imageReady"))
        assert appearance.statusText == ""
        assert appearance.setBackgroundAdjustments(0.4, 0.6, 1.5)
        APPLICATION.processEvents()
        effect = root.findChild(QObject, "backgroundEffect")
        assert effect.property("blur") == 0.6
        assert effect.property("brightness") == 0.5
        good_generation = appearance.backgroundGeneration
        good_url = appearance.backgroundUrl
        broken_path = (tmp_path / "损坏背景.png").resolve()
        broken_path.write_bytes(b"not an image")
        assert appearance.selectBackground(QUrl.fromLocalFile(str(broken_path)))
        assert _wait_until(lambda: "默认背景" in appearance.statusText)
        assert background.property("imageReady") is False
        appearance.reportBackgroundResult(good_generation, good_url, True)
        assert "默认背景" in appearance.statusText
        assert Path(appearance.backgroundPath) == broken_path
        saved = SettingsStore(runtime.paths.settings_file).load_or_default(AppSettings())
        assert Path(saved.background_image_path) == broken_path
        assert saved.background_brightness == 1.5
    finally:
        _close(engine, root, session)


def test_appearance_qml_resources_and_effect_module_are_in_bundle_contract():
    from scripts.verify_build import EXPECTED_QML_MEMBERS
    from scripts.windows_packaging import (
        ALLOWED_QML_RECURSIVE_MODULE_DIRECTORIES,
        QML_FILES,
    )

    project = Path(__file__).resolve().parents[1]
    source = (project / "packaging/windows/DanbooruMultiSearch.spec").read_text(encoding="utf-8")
    for name in (
        "ActionButton.qml", "AppControls.qml", "AppTheme.qml", "AppearancePanel.qml", "ApplicationBackground.qml",
        "PostCard.qml", "GalleryGrid.qml",
        "FavoritesPage.qml", "FavoriteObjectCard.qml", "FavoriteConfirmDialog.qml",
        "FavoriteTransferDialog.qml",
        "ArtistCombinationPanel.qml",
        "SavedQueryPanel.qml",
        "CacheCleanupDialog.qml",
        "DownloadsPage.qml", "DownloadRequestDialog.qml",
    ):
        assert name in QML_FILES
        assert f"danbooru_multi_search/ui/qml/{name}" in EXPECTED_QML_MEMBERS
        assert f'qml_root / "{name}"' in source
        assert (project / "src/danbooru_multi_search/ui/qml" / name).is_file()
    assert "qtquick/effects" in ALLOWED_QML_RECURSIVE_MODULE_DIRECTORIES
    assert '"pyside6/qml/qtquick/effects"' in source


def test_shared_gallery_keeps_model_and_position_after_detail_and_theme_change(tmp_path):
    engine, root, session, bridge, _runtime = _window(tmp_path)
    try:
        model = bridge.postsModel
        model.set_posts(tuple(
            DanbooruPost(
                id=index + 1, preview_url=None, large_file_url=None, file_url=None,
                score=0, fav_count=0, rating="g", width=100, height=100,
                file_ext="jpg",
            )
            for index in range(30)
        ))
        grid = root.findChild(QObject, "galleryGrid")
        assert _wait_until(lambda: grid.property("count") == 30)
        grid.setProperty("contentY", 340.0)
        APPLICATION.processEvents()
        revision = model.revision
        assert QMetaObject.invokeMethod(
            root, "openPostDetails", Qt.ConnectionType.DirectConnection,
            Q_ARG("QVariant", 4),
        )
        snapshot = session.detail_navigation.gallery_snapshot
        assert snapshot is not None
        assert session.appearance_controller.setTheme("light")
        assert QMetaObject.invokeMethod(
            root, "returnToGallery", Qt.ConnectionType.DirectConnection
        )
        assert _wait_until(lambda: not session.detail_controller.isOpen)
        APPLICATION.processEvents()
        assert model.revision == revision
        assert model.count == 30
        assert grid.property("currentIndex") == snapshot.index
        assert abs(grid.property("contentY") - snapshot.content_y) < 1e-6
    finally:
        _close(engine, root, session)


def test_query_input_precedes_actions_and_advanced_controls_start_collapsed(tmp_path):
    engine, root, session, bridge, _runtime = _window(tmp_path, wide=True)
    try:
        root.setWidth(1280)
        root.setHeight(820)
        APPLICATION.processEvents()
        query_input = root.findChild(QObject, "workSearchInput")
        search = root.findChild(QObject, "searchButton")
        toggle = root.findChild(QObject, "advancedConditionsToggle")
        status = root.findChild(QObject, "queryStatusBar")
        assert query_input.isVisible() and root.findChild(QObject, "openTagLibraryButton").isVisible()
        assert not root.findChild(QObject, "tagLibrary").property("opened")
        assert search.property("highlighted") is True
        assert toggle.property("checked") is False
        assert status.property("visible") is False
        error = root.findChild(QObject, "queryExpressionError")
        assert error.property("visible") is False
        assert error.property("text") == ""
        assert search.property("enabled") is False
        assert search.property("background").property("color") != root.property("theme").property("accent")
        header = root.findChild(QObject, "browseHeader")
        tools = root.findChild(QObject, "browseTools")
        assert abs(tools.property("x") + tools.property("width") - header.property("width")) < 1.5
        assert root.findChild(QObject, "queryTreeList") is None
        assert not root.findChild(QObject, "tagsInput").isVisible()
        toggle.setProperty("checked", True)
        APPLICATION.processEvents()
        assert root.findChild(QObject, "tagsInput").isVisible()
        assert bridge.applyAdvancedText("cat AND") is False
        APPLICATION.processEvents()
        assert error.property("visible") is True
        assert "范围 [" not in error.property("text")
    finally:
        _close(engine, root, session)


def test_narrow_detail_uses_full_width_and_has_accessible_information_drawer(tmp_path):
    engine, root, session, bridge, _runtime = _window(tmp_path)
    try:
        root.setWidth(820)
        root.setHeight(600)
        bridge.postsModel.set_posts((DanbooruPost(
            id=1, preview_url=None, large_file_url=None, file_url=None,
            score=0, fav_count=0, rating="g", width=100, height=100,
            file_ext="jpg",
        ),))
        assert QMetaObject.invokeMethod(
            root, "openPostDetails", Qt.ConnectionType.DirectConnection,
            Q_ARG("QVariant", 0),
        )
        APPLICATION.processEvents()
        information_button = root.findChild(QObject, "detailInformationButton")
        assert information_button.property("visible") is True
        page = root.findChild(QObject, "detailPage")
        assert page.property("width") >= 760
        assert QMetaObject.invokeMethod(
            information_button, "clicked", Qt.ConnectionType.DirectConnection
        )
        drawer = root.findChild(QObject, "detailInformationDrawer")
        assert _wait_until(lambda: drawer.property("opened"))
        panel = root.findChild(QObject, "detailInformationPanel")
        assert panel.property("width") <= 400
        assert QMetaObject.invokeMethod(drawer, "close", Qt.ConnectionType.DirectConnection)
    finally:
        _close(engine, root, session)


def test_detail_settings_opens_settings_with_csv_import(tmp_path):
    engine, root, session, bridge, _runtime = _window(tmp_path, wide=True)
    try:
        bridge.postsModel.set_posts((DanbooruPost(
            id=1, preview_url=None, large_file_url=None, file_url=None,
            score=0, fav_count=0, rating="g", width=100, height=100, file_ext="jpg",
        ),))
        root.requestActivate()
        assert QTest.qWaitForWindowExposed(root)
        assert QMetaObject.invokeMethod(
            root, "openPostDetails", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", 0),
        )
        settings = root.findChild(QObject, "detailSettingsButton")
        assert _wait_until(lambda: settings.isVisible())
        center = settings.mapToScene(QPointF(settings.width() / 2, settings.height() / 2))
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, pos=center.toPoint())
        panel = root.findChild(QObject, "appearancePanel")
        assert _wait_until(lambda: panel.property("opened"))
        assert root.findChild(QObject, "importTagsButton").isVisible()
        assert not root.findChild(QObject, "tagCsvDialog").property("visible")
    finally:
        _close(engine, root, session)
