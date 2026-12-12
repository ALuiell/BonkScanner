"""Open the real development UI with a separate Christmas review profile.

Run from the application repository with its Python environment. --capture-dir
renders native Qt screenshots offscreen; otherwise a small separate tool window
can trigger the theme's scenes without waiting for reminder cooldowns.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-dir", type=Path)
    parser.add_argument("--profile", type=Path, default=ROOT / ".local/christmas-preview/profile")
    args = parser.parse_args()
    if args.capture_dir:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        if os.name == "nt":
            os.environ["QT_QPA_FONTDIR"] = str(Path(os.environ["WINDIR"]) / "Fonts")
    sys.path.insert(0, str(ROOT / "src"))

    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QTransform
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QPushButton, QWidget
    from infra import data_storage

    profile = args.profile.resolve()
    profile.mkdir(parents=True, exist_ok=True)
    data_storage._context = data_storage.StorageContext(
        mode="source", installation_dir=ROOT, data_dir=profile,
        recommended_dir=None, installation_key=None,
    )
    from app import config
    from app.config_repository import ConfigRepository

    config_file = profile / "config.json"
    if not config_file.exists():
        config_file.write_text(json.dumps({
            "DESKTOP_THEME_ID": "christmas",
            "AUTO_REROLL_SETUP_GUIDE_ACKNOWLEDGED": True,
            "RESET_TIMING_SETUP_PENDING": False,
        }), encoding="utf-8")
    context = data_storage.initialize_storage()
    if context.read_only:
        raise RuntimeError(context.read_only_reason)
    config.initialize_config(ConfigRepository(config_file))
    config.user_config["DESKTOP_THEME_ID"] = "christmas"
    config.user_config["AUTO_REROLL_SETUP_GUIDE_ACKNOWLEDGED"] = True
    config.user_config["AUTO_REROLL_SETUP_GUIDE_VERSION"] = config.AUTO_REROLL_SETUP_GUIDE_VERSION
    config.AUTO_REROLL_SETUP_GUIDE_ACKNOWLEDGED = True
    config.save_config(config.user_config)

    from gui_app import MegabonkApp
    from ui.themes.contracts import SupportContext
    from christmas_northern_lights import NorthernLights
    from ui.themes.providers.christmas_effects.aurora import DiffuseNorthernLights

    if args.capture_dir and os.name == "nt":
        from PySide6.QtGui import QFont, QFontDatabase

        MegabonkApp._ensure_qt_application()
        fonts = Path(os.environ["WINDIR"]) / "Fonts"
        for name in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf", "consolab.ttf"):
            QFontDatabase.addApplicationFont(str(fonts / name))
        QFont.insertSubstitution("Inter", "Segoe UI")
        QFont.insertSubstitution("JetBrains Mono", "Consolas")

    app = MegabonkApp(terminate_process=lambda _code: None)
    app.window.setAttribute(Qt.WA_ShowWithoutActivating)
    app.window.setWindowTitle("BonkScanner — Christmas UI review")
    app.window.resize(1320, 850)
    app.window.show()
    qt = app.qt_app
    QTest.qWait(180)
    if app._visual_theme != "christmas":
        raise RuntimeError("Christmas appearance failed to activate")
    if args.capture_dir and app.footer._reminder is not None:
        # Captures trigger scenes explicitly; keep the normal startup reminder
        # from arriving halfway through a different native screen's capture.
        app.footer._reminder.dismiss()

    presentation = None
    presentation_provider = None

    def show_support(thanks=False):
        nonlocal presentation, presentation_provider
        provider = app._appearance_runtime.active
        if provider.package.id != "christmas":
            return
        if provider is not presentation_provider:
            context = SupportContext(app.window, app.footer.frame,
                                     app.footer.open_support_popup,
                                     lambda: presentation.stop(), lambda: None)
            presentation = provider.create_support(context)
            presentation_provider = provider
        presentation.start(thank_you=thanks)

    trail_styles = {
        "Northern lights": DiffuseNorthernLights,
        "Spark trail": None,
        "Earlier aurora": NorthernLights,
    }

    def christmas_scene():
        scene = app._theme_decorations
        return scene if app._visual_theme == "christmas" else None

    def play_snow_gust(lettering=False):
        scene = christmas_scene()
        if scene is None:
            return
        cycle = scene.snow_cycle
        trail = DiffuseNorthernLights if lettering else trail_styles[trails.currentText()]
        scene.snow.aurora = trail(scene.snow, cycle.AURORA_FADE_SECONDS / cycle.GUST_SECONDS) if trail else None
        elapsed = scene.animation.time
        if lettering:
            elapsed -= 1.05 * cycle.GUST_SECONDS
        cycle.play_gust(elapsed, routes.currentIndex())
        scene.animation.changed.emit(scene.animation.time)

    def play_snowfall():
        scene = christmas_scene()
        if scene is not None:
            scene.snow_cycle.started_at = scene.animation.time
            scene.snow_cycle.first_route = routes.currentIndex()
            scene.animation.changed.emit(scene.animation.time)

    def play_decoration(name, action):
        scene = christmas_scene()
        if scene is not None:
            getattr(getattr(scene, name), action)()

    def play_skeleton():
        scene = christmas_scene()
        if scene is not None:
            app.tabview.setCurrentIndex(0)
            scene.skeleton.restart_lights()

    controls = QWidget(app.window, Qt.Tool)
    controls.setWindowTitle("Christmas preview scenes")
    controls.setAttribute(Qt.WA_ShowWithoutActivating)
    layout = QGridLayout(controls)
    actions = {}
    for index, (text, action) in enumerate((
        ("Snowfall & buildup", play_snowfall),
        ("Tree & garland", lambda: play_decoration("animation", "pulse")),
        ("Shake globe", lambda: play_decoration("globe", "shake")),
        ("Skeleton lights", play_skeleton),
        ("Santa flyby & wind", lambda: play_snow_gust()),
        ("Aurora & BONK", lambda: play_snow_gust(lettering=True)),
        ("Support request", lambda: show_support(False)),
        ("Thank-you", lambda: show_support(True)),
    )):
        button = QPushButton(text)
        button.clicked.connect(action)
        layout.addWidget(button, index // 4, index % 4)
        actions[text] = button
    flyby = actions["Santa flyby & wind"]
    routes = QComboBox()
    routes.addItems(app._theme_decorations.snow_cycle.ROUTES)
    routes.setAccessibleName("Santa's flight path")
    layout.addWidget(QLabel("Flight path"), 2, 0)
    layout.addWidget(routes, 2, 1)
    trails = QComboBox()
    trails.addItems(trail_styles)
    trails.setAccessibleName("Santa's trail")
    layout.addWidget(QLabel("Trail"), 2, 2)
    layout.addWidget(trails, 2, 3)
    throw = QPushButton("Throw snowball")
    throw.clicked.connect(lambda: play_decoration("snowball", "throw"))
    layout.addWidget(throw, 3, 0, 1, 4)

    try:
        if args.capture_dir:
            destination = args.capture_dir.resolve()
            destination.mkdir(parents=True, exist_ok=True)
            captures = []

            def capture(name, widget=None, magnification=1, crop_height=None):
                QTest.qWait(100)
                widget = widget or app.window
                pixmap = widget.grab()
                if crop_height is not None:
                    pixmap = pixmap.copy(0, 0, pixmap.width(), round(crop_height * pixmap.devicePixelRatio()))
                if magnification != 1:
                    pixmap = pixmap.scaled(pixmap.size() * magnification, Qt.KeepAspectRatio,
                                           Qt.SmoothTransformation)
                if not pixmap.save(str(destination / (name + ".png"))):
                    raise RuntimeError("Could not save native screenshot")
                captures.append(name)

            from ui.themes import apply_theme

            config.user_config["DESKTOP_THEME_ID"] = "halloween"
            if apply_theme(app) != "halloween":
                raise RuntimeError("Halloween appearance failed to activate")
            capture("halloween-header")
            halloween_height = app._theme_decorations.host.header.widget.height()
            toggle = app.toggle_btn
            halloween_toggle_height = toggle.height()
            config.user_config["DESKTOP_THEME_ID"] = "christmas"
            if apply_theme(app) != "christmas":
                raise RuntimeError("Christmas appearance failed to reactivate")
            QTest.qWait(100)
            scene = app._theme_decorations
            scene.animation.timer.stop()
            header = scene.host.header.widget
            if header.height() - halloween_height != 10:
                raise RuntimeError(
                    f"Christmas header is {header.height()}px, Halloween header is {halloween_height}px"
                )
            toggle_height = toggle.height()
            segment_height = max(toggle.segment(key).height() for key in ("start", "stop"))
            if not (toggle_height == halloween_toggle_height == toggle.sizeHint().height()
                    and toggle_height - segment_height <= 10):
                raise RuntimeError("Start/Stop frame does not hug its buttons")
            header_snow = scene.header_snow.geometry()
            if (not scene.header_snow.isVisible() or header_snow.width() != header.width()
                    or header_snow.bottom() != header.height() - 1):
                raise RuntimeError("Snowbanks do not follow the bottom of the header")
            header_controls = [button for button in header.findChildren(QPushButton)
                        if button.isVisible() and button is not scene.tree_button]
            divider_y = header.mapTo(app.window, QPoint(0, header.height() - 1)).y()
            garland = scene.garland.geometry()
            if garland.width() != header.width() or not garland.top() <= divider_y <= garland.bottom():
                raise RuntimeError("Garland does not follow the header divider")
            clearance = garland.top() - max(
                button.mapTo(app.window, QPoint(0, button.height())).y() for button in header_controls
            )
            tabs_top = app.tabview.mapTo(app.window, QPoint()).y()
            if clearance < 2 or garland.bottom() >= tabs_top:
                raise RuntimeError("Garland overlaps the header controls or main tabs")
            capture("desktop")
            capture("header-with-presents", header)
            initial_time = scene.animation.time
            cycle = scene.snow_cycle
            start_snow = scene.header_snow.grab().toImage()
            groups = scene.header_snow.gift_groups
            if (scene.header_snow.tree_center is None or len(groups) != 4
                    or max(len(parcels) for _center, parcels in groups) != 3):
                raise RuntimeError("The desktop header is missing a stand or gift group")
            if not scene.snow._sleigh_rect.isEmpty():
                raise RuntimeError("Santa is visible outside the gust")
            globe_x = app.logo_label.mapTo(app.window, app.logo_label.rect().center()).x()
            gust_hits_globe = scene.snow.wind_arrival(globe_x, 0) * cycle.GUST_SECONDS
            snow_frames = (
                ("snow-dusting", cycle.ACCUMULATION_SECONDS * .24),
                ("snow-growing", cycle.ACCUMULATION_SECONDS * .53),
                ("snow-deepening", cycle.ACCUMULATION_SECONDS * .78),
                ("snow-accumulated", cycle.ACCUMULATION_SECONDS),
                ("santa-enters", cycle.ACCUMULATION_SECONDS + cycle.GUST_SECONDS * .09),
                ("wind-shakes-globe", cycle.ACCUMULATION_SECONDS + gust_hits_globe + .13),
                ("snow-wind", cycle.ACCUMULATION_SECONDS + cycle.GUST_SECONDS * .62),
                ("santa-exits", cycle.ACCUMULATION_SECONDS + cycle.GUST_SECONDS * .94),
                ("snow-wake", cycle.ACCUMULATION_SECONDS + cycle.GUST_SECONDS + .12),
                ("snow-after-wind", cycle.PERIOD_SECONDS + .05),
            )
            for name, scene_time in snow_frames:
                scene.animation.time = scene_time
                scene.animation.changed.emit(scene_time)
                capture(name)
                if name == "snow-accumulated" and scene.header_snow.grab().toImage() == start_snow:
                    raise RuntimeError("The header snow did not accumulate")
                if name == "snow-wind" and not any(
                    point.y() > divider_y for point, _size, _opacity in scene.snow._wind_frame
                ):
                    raise RuntimeError("The wind did not carry snow below the header")
                if name == "snow-growing":
                    capture("tree-with-light-snow", scene.tree, magnification=3)
                if name == "wind-shakes-globe":
                    if scene.globe.tilt() <= 3:
                        raise RuntimeError("The wind did not rock the logo globe")
                    capture("globe-in-wind", scene.globe, magnification=3)
                if name == "snow-accumulated":
                    if scene.tree.snow_fraction != 1:
                        raise RuntimeError("Snow did not accumulate on the tree")
                    capture("tree-with-snow", scene.tree, magnification=3)
                if name == "snow-wind" and (scene.snow._sleigh_rect.isEmpty() or not scene.snow._star_frame):
                    raise RuntimeError("Santa or the star trail did not appear with the gust")
                if name == "snow-wake" and (not scene.snow._sleigh_rect.isEmpty()
                                            or not scene.snow._wind_frame
                                            or scene.tree.snow_fraction != 0):
                    raise RuntimeError("The sleigh or tree snow did not clear before the wake settled")
                if name == "snow-after-wind" and (
                    scene.snow._wind_frame or not scene.snow._sleigh_rect.isEmpty()
                    or scene.header_snow.grab().toImage() != start_snow
                ):
                    raise RuntimeError("The snow cycle did not return to its initial state")
            final_aurora = scene.snow.aurora
            scene.snow.aurora = None
            for name, route, progress in (("bonk-emission", 0, .48), ("bonk-wake", 0, 1.04),
                                          ("bonk-trail", 0, 1.90), ("bonk-left-trail", 1, 1.90),
                                          ("bonk-dispersing", 0, 3.05)):
                scene.animation.time = (
                    route * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS + progress * cycle.GUST_SECONDS
                )
                scene.animation.changed.emit(scene.animation.time)
                if not scene.snow._bonk_frame:
                    raise RuntimeError("BONK spark lettering did not appear")
                capture(name)
            for index, name in enumerate(("rising-arc", "left-climb", "low-sweep", "high-swoop")):
                first, _ = scene.snow._sleigh_pose(0, index)
                last, _ = scene.snow._sleigh_pose(1, index)
                if first.intersects(scene.snow.rect()) or last.intersects(scene.snow.rect()):
                    raise RuntimeError(f"Sleigh appears inside the frame on the {name} route")
                scene_time = index * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS + .85
                scene.animation.time = scene_time
                scene.animation.changed.emit(scene_time)
                if scene.snow._sleigh_rect.isEmpty():
                    raise RuntimeError(f"Missing sleigh on the {name} route")
                capture("santa-" + name)
                for stage, progress in (("entry", .10), ("crossing", .55), ("exit", .92), ("wake", 1.24)):
                    scene_time = (
                        index * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS + progress * cycle.GUST_SECONDS
                    )
                    scene.animation.time = scene_time
                    scene.animation.changed.emit(scene_time)
                    capture(f"sweep-{name}-{stage}", crop_height=scene.garland.geometry().bottom() + 75)
            for name, progress in (("high-swoop-entry", .17), ("high-swoop-rise", .76)):
                scene.animation.time = 3 * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS + progress * cycle.GUST_SECONDS
                scene.animation.changed.emit(scene.animation.time)
                capture(name)
            trail = NorthernLights(scene.snow, cycle.AURORA_FADE_SECONDS / cycle.GUST_SECONDS)
            scene.snow.aurora = trail
            for name, route, progress in (
                ("emitting", 0, .68), ("full-ribbon", 0, 1.04),
                ("gathering", 0, 1.48), ("bonk", 0, 1.98), ("fading", 0, 3.50),
                ("leftward", 3, .68), ("leftward-gathering", 3, 1.48), ("leftward-bonk", 3, 1.98),
            ):
                scene.animation.time = route * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS + progress * cycle.GUST_SECONDS
                scene.animation.changed.emit(scene.animation.time)
                if not trail.ribbons or scene.snow._bonk_frame:
                    raise RuntimeError(f"Northern lights did not replace the spark trail during {name}")
                if name == "full-ribbon" and scene.snow._bonk_bounds.width() < app.window.width() * .9:
                    raise RuntimeError("The ribbon did not span the flight path")
                if name.endswith(("gathering", "bonk")):
                    local = [point for points, _, gather in trail.ribbons if gather > 0 for point, _ in points]
                    tails = [point for points, _, gather in trail.ribbons if gather == 0 for point, _ in points]
                    slot = scene.snow.bonk_slots[0 if route == 0 else 1]
                    if not local or max(abs(point.x() - slot.x()) for point in local) > 56:
                        raise RuntimeError("Lettering picked up light outside the local ribbon")
                    if not tails or max(point.x() for point in tails) - min(point.x() for point in tails) < app.window.width() * .9:
                        raise RuntimeError("The remaining ribbon moved into the lettering")
                if name == "fading" and not 0 < trail.opacity < .6:
                    raise RuntimeError("The ribbon did not fade")
                capture("northern-lights-" + name, crop_height=divider_y + 62)
            scene._animate(cycle.ACCUMULATION_SECONDS + (trail.end + .01) * cycle.GUST_SECONDS)
            if trail.ribbons or not scene.snow._bonk_bounds.isEmpty():
                raise RuntimeError("Northern lights outlasted their fade")
            scene.snow.aurora = final_aurora
            controls.adjustSize()
            capture("preview-controls", controls)
            for index in range(routes.count()):
                routes.setCurrentIndex(index)
                began = 100 + index * 20
                scene.animation.time = began
                flyby.click()
                diffuse = scene.snow.aurora
                if index in scene.snow.angled_flights:
                    direction = scene.snow.flight_direction(index)
                    for progress in (0, .14, .34, .55, .88, 1):
                        rect, pitch = scene.snow._sleigh_pose(progress, index)
                        center = rect.center()
                        rotation = QTransform().translate(center.x(), center.y()).rotate(pitch)
                        rotated = rotation.translate(-center.x(), -center.y()).mapRect(rect)
                        if progress in (0, 1) and rotated.intersects(app.window.rect()):
                            raise RuntimeError("An angled flight must enter and exit offscreen")
                        if progress in (.14, .34, .55, .88):
                            scene.animation.time = began + progress * cycle.GUST_SECONDS
                            scene.animation.changed.emit(scene.animation.time)
                            for point_index in (0, len(diffuse.points) // 2, len(diffuse.points) - 1):
                                emitted = min(progress, .045 + point_index * .955 / 100)
                                segment, angle = scene.snow._sleigh_pose(emitted, index)
                                offset = -direction * segment.width() * .43
                                radians = math.radians(angle)
                                rear = segment.center() + QPointF(offset * math.cos(radians),
                                                                 offset * math.sin(radians))
                                if (rear - diffuse.points[point_index][0]).manhattanLength() > .1:
                                    raise RuntimeError("Northern lights detached from the sleigh's route")
                            capture(f"angled-{index}-{round(progress*100):02d}", crop_height=divider_y + 62)
                        if abs(pitch) > 25:
                            raise RuntimeError("The sleigh pitched too sharply")
                    for fraction in (.1, .35, .55, .75, .90):
                        x = fraction * app.window.width()
                        arrival = scene.snow.wind_arrival(x, index)
                        if not 0 <= arrival <= 1:
                            continue
                        rect, pitch = scene.snow._sleigh_pose(arrival, index)
                        rotation = QTransform().translate(rect.center().x(), rect.center().y()).rotate(pitch)
                        rear = rotation.translate(-rect.center().x(), -rect.center().y()).mapRect(rect)
                        if direction * ((rear.left() if direction > 0 else rear.right()) - x) <= 0:
                            raise RuntimeError("The wind overtook an angled flight")
                for stage, progress in (("flight", .72), ("settling", 1.67), ("bonk", 1.98), ("fade", 3.80)):
                    scene.animation.time = began + progress * cycle.GUST_SECONDS
                    scene.animation.changed.emit(scene.animation.time)
                    if scene.snow._bonk_frame:
                        raise RuntimeError("The spark trail was drawn over diffuse northern lights")
                    if stage == "flight" and (not diffuse.points or diffuse.word_opacity):
                        raise RuntimeError("The curtain should follow the sleigh before the lettering appears")
                    if stage == "bonk" and (diffuse.word_rect.isEmpty() or diffuse.word_opacity < .95):
                        raise RuntimeError("The settling aurora did not form the lettering")
                    if stage == "bonk":
                        glow = diffuse.word_rect.adjusted(0, 2, 0, -4)
                        if any(glow.intersects(gift) for gift in scene.snow.header_gifts):
                            raise RuntimeError("The lettering overlaps a header gift")
                        center = diffuse.word_rect.center()
                        point, _depth = min(diffuse.points, key=lambda item: abs(item[0].x() - center.x()))
                        if abs(point.x() - center.x()) > 23 or abs(point.y() - center.y()) > 28:
                            raise RuntimeError("The lettering appeared outside the residual curtain")
                    if stage == "fade" and (diffuse.points or not 0 < diffuse.word_opacity < .5):
                        raise RuntimeError("The diffuse lettering should outlast the curtain")
                    if index in (0, 3) or index in scene.snow.angled_flights:
                        capture(f"diffuse-{index}-{stage}", crop_height=divider_y + 62)
                scene._animate(began + (diffuse.end + .01) * cycle.GUST_SECONDS)
                if not scene.snow._bonk_bounds.isEmpty():
                    raise RuntimeError("The diffuse trail did not finish fading")
            trails.setCurrentText("Spark trail")
            routes.setCurrentIndex(0)
            scene.animation.time = 200
            flyby.click()
            scene._animate(200 + 1.9 * cycle.GUST_SECONDS)
            if scene.snow.aurora is not None or not scene.snow._bonk_frame:
                raise RuntimeError("The earlier spark trail could not be replayed")
            trails.setCurrentText("Earlier aurora")
            flyby.click()
            if not isinstance(scene.snow.aurora, NorthernLights):
                raise RuntimeError("The earlier aurora could not be replayed")
            scene.snow.aurora = final_aurora
            cycle.started_at, cycle.first_route = 0.0, 0
            scene.animation.time = initial_time
            scene.animation.changed.emit(initial_time)
            if not scene.templates.isVisible():
                raise RuntimeError("Template snow scene is missing from the wide layout")
            capture("templates-decoration", scene.templates)
            capture("skeleton-and-gift", scene.skeleton, magnification=2)
            capture("header-tree", scene.tree, magnification=3)
            tree_before = scene.tree.grab().toImage()
            scene.animation.time += 1.25
            scene.animation.changed.emit(scene.animation.time)
            capture("header-tree-twinkle", scene.tree, magnification=3)
            if scene.tree.grab().toImage() == tree_before:
                raise RuntimeError("Tree lights did not change while idle")
            app.left_tabview.setCurrentIndex(1)
            QTest.qWait(120)
            if not scene.templates.isHidden():
                raise RuntimeError("Template decoration leaked into Scores")
            app.left_tabview.setCurrentIndex(0)
            QTest.qWait(120)
            capture("header-premium", app.premium_access_badge, magnification=3)
            capture("header-globe-actual-size", scene.globe)
            capture("header-globe", scene.globe, magnification=3)
            scene.animation.time += 1
            scene.animation.changed.emit(scene.animation.time)
            capture("globe-idle-floating", scene.globe, magnification=3)
            scene.tree_button.click()
            scene.animation.timer.stop()
            scene.animation.time += .42
            scene.animation.changed.emit(scene.animation.time)
            capture("header-star-rays", scene.tree, magnification=3)
            scene.animation.time += .48
            scene.animation.changed.emit(scene.animation.time)
            capture("header-wave")
            for name, thanks in (("support-request", False), ("support-thanks", True)):
                show_support(thanks)
                scene.animation.time += 1.5
                scene.animation.changed.emit(scene.animation.time)
                capture(name)
                presentation.stop()
            scene.animation.timer.stop()
            scene.globe._gust_at = None
            scene.globe.shake()
            scene.animation.time += .055
            scene.animation.changed.emit(scene.animation.time)
            right_tilt = scene.globe.tilt()
            capture("globe-right")
            capture("globe-detail-right", scene.globe, magnification=4)
            scene.animation.time += .125
            scene.animation.changed.emit(scene.animation.time)
            left_tilt = scene.globe.tilt()
            if not (left_tilt < 0 < right_tilt):
                raise RuntimeError("Globe screenshots must show opposite tilts")
            capture("globe-left")
            capture("globe-detail-left", scene.globe, magnification=4)
            for label in ("Live", "Recordings", "Compare"):
                for index in range(app.tabview.count()):
                    if app.tabview.widget(index).property("translation_tab_id") == label:
                        app.tabview.setCurrentIndex(index)
                        page = app.tabview.widget(index)
                        deadline = time.monotonic() + 15
                        while hasattr(page, "is_built") and not page.is_built:
                            if page.is_failed or time.monotonic() >= deadline:
                                raise RuntimeError(f"{label} did not finish its staged build")
                            QTest.qWait(25)
                        capture(label.lower().replace(" ", "-"))
                        break
            app.tabview.setCurrentIndex(0)
            app._left_rail.collapse(restoring=True)
            capture("rail-collapsed")
            app._left_rail.expand()
            app.window.resize(760, 550)
            capture("compact")
            if not scene.templates.isHidden() or scene.header_snow.gift_groups:
                raise RuntimeError("Christmas decorations took up space in the compact layout")
            if toggle.height() != toggle_height:
                raise RuntimeError("Start/Stop changed height in the compact layout")
            compact_height = header.height()
            compact_logo_size = [app.logo_label.width(), app.logo_label.height()]
            config.user_config["DESKTOP_THEME_ID"] = "halloween"
            apply_theme(app)
            capture("compact-halloween")
            compact_halloween_height = app._theme_decorations.host.header.widget.height()
            if compact_height - compact_halloween_height != 10:
                raise RuntimeError(
                    f"Compact Christmas header is {compact_height}px, "
                    f"Halloween header is {compact_halloween_height}px"
                )
            config.user_config["DESKTOP_THEME_ID"] = "original"
            apply_theme(app)
            capture("compact-original")
            config.user_config["DESKTOP_THEME_ID"] = "christmas"
            apply_theme(app)
            scene = app._theme_decorations
            app.window.resize(1320, 850)
            app.open_settings_dialog()
            capture("settings", app._settings_dialog)
            app._settings_dialog.close()
            tour = next(button for button in header_controls if button.property("guideTopic") == "welcome")
            tour.click()
            guide = app.window._quick_guide
            capture("quick-guide", guide)
            guide.select("restart")
            capture("guide-map-templates", guide)
            guide.close()
            (destination / "native-preview.json").write_text(json.dumps({
                "theme": app._visual_theme, "base": "dev",
                "verification": "native Qt source UI with isolated profile",
                "captures": captures,
                "globe_tilt_degrees": [right_tilt, left_tilt],
                "logo_size": [app.logo_label.width(), app.logo_label.height()],
                "header_size": [scene.host.header.widget.width(), scene.host.header.widget.height()],
                "halloween_header_height_px": halloween_height,
                "start_stop_height_px": toggle_height,
                "start_stop_segment_height_px": segment_height,
                "halloween_start_stop_height_px": halloween_toggle_height,
                "header_snow_height_px": header_snow.height(),
                "snow_accumulation_seconds": cycle.ACCUMULATION_SECONDS,
                "snow_gust_seconds": cycle.GUST_SECONDS,
                "bonk_aurora_fade_seconds": cycle.AURORA_FADE_SECONDS,
                "snow_wake_seconds": cycle.WAKE_SECONDS,
                "santa_routes": cycle.ROUTES,
                "header_gift_groups": [len(parcels) for _center, parcels in groups],
                "header_snowflakes": len(scene.snow._header_flakes),
                "ambient_snowflakes": len(scene.snow.flakes),
                "header_button_clearance_px": clearance,
                "divider_y": divider_y,
                "garland_geometry": [garland.x(), garland.y(), garland.width(), garland.height()],
                "main_tabs_y": tabs_top,
                "compact_header_height_px": compact_height,
                "compact_logo_size": compact_logo_size,
                "compact_halloween_header_height_px": compact_halloween_height,
            }, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"theme": app._visual_theme, "captures": captures}))
            return 0

        controls.adjustSize()
        available = app.window.screen().availableGeometry()
        position = app.window.mapToGlobal(QPoint(12, app.window.height() - controls.height() - 55))
        controls.move(min(position.x(), available.right() - controls.width()),
                      min(position.y(), available.bottom() - controls.height()))
        controls.show()
        return app.mainloop()
    finally:
        app.on_closing()
        data_storage.release_storage_lock()
        qt.processEvents()


if __name__ == "__main__":
    raise SystemExit(main())
