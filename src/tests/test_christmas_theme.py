"""Christmas participates in the real appearance lifecycle and adaptive hosts."""
from unittest.mock import Mock

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QImage, QPainter, QTransform
from PySide6.QtWidgets import QApplication, QWidget

from ui.themes.contracts import SupportContext
from ui.themes.package import read_package
from ui.themes.registry import theme_catalog


@pytest.fixture
def appearance():
    from src.tests.test_theme_runtime import AppearanceRuntimeTests

    fixture = AppearanceRuntimeTests()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def test_christmas_package_is_public_and_selectable(appearance):
    entry = theme_catalog().get("christmas")
    assert entry is not None and entry.available(False)
    package = read_package("christmas")
    assert package.provider == "christmas"
    assert appearance.choose("christmas") == "christmas"
    assert appearance.owner._theme_decorations.globe.isVisible()


def test_christmas_switches_restore_logo_and_release_timers(appearance):
    from src.tests.test_theme_runtime import flush

    badge = appearance.owner.premium_access_badge
    original_icon_size = badge.iconSize()
    for _ in range(3):
        assert appearance.choose("christmas") == "christmas"
        scene = appearance.owner._theme_decorations
        clock = scene.animation
        assert appearance.owner.logo_label.pixmap().height() == 54
        assert badge.icon().cacheKey() == scene.premium_frost.cacheKey()
        assert badge.iconSize().height() == 16
        assert appearance.choose("halloween") == "halloween"
        assert scene.disposed and clock.disposed
        assert appearance.choose("original") == "original"
        flush(appearance.window)
        assert not shiboken6.isValid(scene)
        assert appearance.owner.logo_label.pixmap().cacheKey() == appearance.original_logo.cacheKey()
        assert badge.icon().cacheKey() == appearance.original_icon
        assert badge.iconSize() == original_icon_size


def test_layout_refresh_preserves_snow_and_card_stacking(appearance):
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    card = QWidget(appearance.window)
    card.show()
    card.raise_()
    scene._refresh()
    children = appearance.window.children()
    assert children.index(scene.snow) < children.index(scene.garland) < children.index(card)


def test_aurora_letter_spans_match_full_raster(appearance):
    appearance.choose("christmas")
    lights = appearance.owner._theme_decorations.snow.aurora
    for progress, reveal, direction in ((1.23, .1, 1), (1.78, .8, -1), (2.38, 1., 1)):
        cropped = lights._letter_image(progress, reveal, direction)
        spans = lights._letter_spans
        lights._letter_spans = [(y, 9, lights.LETTER_WIDTH - 9)
                                for y in range(6, lights.LETTER_HEIGHT - 6)]
        assert cropped == lights._letter_image(progress, reveal, direction)
        lights._letter_spans = spans


def test_christmas_garland_follows_divider_and_tree_starts_wave(appearance):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QHBoxLayout, QPushButton
    from src.tests.test_theme_runtime import flush

    header = appearance.window.findChild(QWidget, "headerBar")
    layout = QHBoxLayout(header)
    layout.setContentsMargins(4, 2, 4, 9)
    button = QPushButton("Start", header)
    layout.addWidget(button)
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.host.header.widget.setFixedHeight(125)
    flush(appearance.window)
    scene._refresh()
    garland = scene.garland.geometry()
    divider = header.mapTo(appearance.window, QPoint(0, header.height() - 1))
    assert garland.left() == divider.x()
    assert garland.width() == header.width()
    assert garland.top() <= divider.y() <= garland.bottom()
    assert garland.top() > button.mapTo(appearance.window, QPoint(0, button.height())).y()
    assert layout.contentsMargins().top() == 2
    assert header.contentsRect().contains(scene.tree_button.geometry())
    scene.tree_button.click()
    assert scene.animation.pulse_age == 0
    appearance.choose("original")
    assert layout.contentsMargins().top() == 2


def test_tree_outline_only_follows_tab_navigation(qtbot):
    from PySide6.QtWidgets import QPushButton, QVBoxLayout
    from ui.themes.providers.christmas_effects.scene import _TreeButton

    window = QWidget()
    qtbot.addWidget(window)
    layout = QVBoxLayout(window)
    before = QPushButton("Before", window)
    tree = _TreeButton(window)
    tree.setFixedSize(60, 60)
    after = QPushButton("After", window)
    for button in (before, tree, after):
        layout.addWidget(button)
    clicked = Mock()
    tree.clicked.connect(clicked)
    window.show()
    window.activateWindow()
    before.setFocus()
    qtbot.waitUntil(before.hasFocus)

    qtbot.mouseClick(tree, Qt.LeftButton)
    assert tree.hasFocus()
    mouse_image = tree.grab().toImage()

    before.setFocus()
    qtbot.keyClick(before, Qt.Key_Tab)
    assert tree.hasFocus()
    keyboard_image = tree.grab().toImage()
    assert keyboard_image != mouse_image
    qtbot.keyClick(tree, Qt.Key_Space)
    assert tree.grab().toImage() == keyboard_image

    qtbot.keyClick(tree, Qt.Key_Tab)
    assert after.hasFocus()
    qtbot.keyClick(after, Qt.Key_Tab, Qt.ShiftModifier)
    assert tree.hasFocus()
    assert tree.grab().toImage() == keyboard_image

    # A click must also remove an outline left by earlier keyboard navigation.
    qtbot.mouseClick(tree, Qt.LeftButton)
    assert tree.hasFocus()
    assert tree.grab().toImage() == mouse_image
    assert clicked.call_count == 3


def test_christmas_tree_halo_renders_above_its_button(appearance):
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.set_enabled(False)
    scene.tree_button.click()
    tree = scene.tree
    button_top = scene.tree_button.mapTo(appearance.window, QPoint())
    assert tree.geometry().bottom() == button_top.y() + scene.tree_button.height() - 1
    assert tree.x() == button_top.x() and tree.width() == scene.tree_button.width()

    halo = tree.grab().toImage()
    dpr = halo.devicePixelRatio()
    y = round((button_top.y() - tree.y() - 2) * dpr)
    assert halo.pixelColor(halo.width() // 2, y).alpha() > 0
    assert halo.pixelColor(halo.width() // 2, 0).alpha() == 0

    left, _right = scene.host.header.content_span()
    appearance.owner.rec_flag.move(left + 30, appearance.owner.rec_flag.y())
    scene._refresh()
    assert scene.tree_button.isHidden() and tree.isHidden()


def test_header_snow_accumulates_and_restarts_after_the_gust(appearance):
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.timer.stop()
    cycle = scene.snow_cycle
    count = len(scene.snow.flakes)

    assert cycle.sample(0) == (0, None, 0)
    assert cycle.sample(cycle.ACCUMULATION_SECONDS / 2) == (.5, None, 0)
    for route in range(len(cycle.ROUTES) + 1):
        start = route * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS + .01
        assert cycle.sample(start)[2] == route % len(cycle.ROUTES)
    cycle.play_gust(100)
    assert cycle.sample(100) == (1, 0, 0)
    scene.animation.time = 100 + cycle.GUST_SECONDS * .65
    scene.animation.changed.emit(scene.animation.time)
    depth, gust, route = cycle.sample(scene.animation.time)
    assert route == 0 and depth == 1 and .6 < gust < .7
    assert 0 < scene.tree.snow_fraction < 1
    assert len(scene.snow.flakes) == count
    assert len(scene.snow._header_frame) == 28
    arriving, _angle = scene.snow._sleigh_pose(.24)
    climbing, pitch = scene.snow._sleigh_pose(.83)
    assert arriving.center().x() < climbing.center().x()
    assert arriving.center().y() > climbing.center().y()
    assert -9 < pitch < 0
    assert not scene.snow._sleigh_rect.isEmpty()
    assert 15 < len(scene.snow._wind_frame) <= 66
    assert any(point.y() > scene.snow.header_bottom for point, _, _ in scene.snow._wind_frame)

    scene.animation.time = 100 + cycle.GUST_SECONDS + .15
    scene.animation.changed.emit(scene.animation.time)
    assert scene.header_snow._sweep is not None and scene.tree.snow_fraction == 0
    assert scene.snow._wind_frame and scene.snow._sleigh_rect.isEmpty()
    assert scene.snow._star_frame
    aurora = scene.snow.aurora
    assert aurora.points and not aurora.word_opacity
    assert not scene.snow._bonk_frame
    wind = scene.snow._gust_flakes(1.04, 0)
    assert max(point.y() for point, _, _ in wind) > scene.snow.header_bottom + 125

    scene.animation.time += cycle.WAKE_SECONDS
    scene.animation.changed.emit(scene.animation.time)
    assert scene.header_snow._sweep is None and scene.header_snow._accumulation < .01
    assert not scene.snow._wind_frame
    assert not scene.snow._star_frame
    assert 0 < aurora.word_opacity < 1
    scene._animate(100 + 2 * cycle.GUST_SECONDS)
    assert aurora.points and aurora.word_opacity == 1
    scene.animation.time += 4
    scene.animation.changed.emit(scene.animation.time)
    assert 0 < aurora.word_opacity < 1
    scene.animation.time += cycle.AURORA_FADE_SECONDS
    scene.animation.changed.emit(scene.animation.time)
    assert not aurora.word_opacity and not aurora.points

    for index in range(4):
        enter, _ = scene.snow._sleigh_pose(0, index)
        leave, _ = scene.snow._sleigh_pose(1, index)
        assert not enter.intersects(scene.snow.rect())
        assert not leave.intersects(scene.snow.rect())
        for step in range(21):
            _, pitch = scene.snow._sleigh_pose(step / 20, index)
            assert abs(pitch) <= 9

    middle = [scene.snow._sleigh_pose(.5, index)[0].center() for index in range(4)]
    assert len({(point.x(), point.y()) for point in middle}) == 4
    assert middle[2].y() - middle[1].y() >= 40
    high_left = scene.snow._sleigh_pose(.5, 1)[0].center().y()
    left_entry = scene.snow._sleigh_pose(.1, 1)[0].center().y()
    assert left_entry - high_left >= 15
    upper = scene.snow.bonk_slots[0].y()
    assert upper <= scene.snow.header_top + 12
    entry, entry_pitch = scene.snow._sleigh_pose(.17, cycle.HIGH_SWOOP)
    dip, _pitch = scene.snow._sleigh_pose(.5, cycle.HIGH_SWOOP)
    rise, rise_pitch = scene.snow._sleigh_pose(.83, cycle.HIGH_SWOOP)
    assert entry.center().x() > dip.center().x() > rise.center().x()
    assert dip.center().y() - max(entry.center().y(), rise.center().y()) > 15
    assert entry_pitch < 0 < rise_pitch


def test_christmas_rotates_all_six_aurora_routes_without_the_preview(appearance):
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.timer.stop()
    cycle = scene.snow_cycle
    snow = scene.snow
    aurora = snow.aurora
    assert len(cycle.ROUTES) == 6

    for route in range(len(cycle.ROUTES)):
        start = route * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS
        scene._animate(start + .50 * cycle.GUST_SECONDS)
        expected, _ = snow._sleigh_pose(.50, route)
        assert (snow._sleigh_rect.center() - expected.center()).manhattanLength() < .01
        assert aurora.points and not aurora.word_opacity
        assert aurora.angled == (route in snow.angled_flights)
        scene._animate(start + 1.98 * cycle.GUST_SECONDS)
        assert scene.snow.aurora is aurora
        assert snow._sleigh_rect.isEmpty()
        assert aurora.word_opacity == 1 and not aurora.word_rect.isEmpty()
        assert not snow._bonk_frame
        scene._animate(start + (aurora.end + .01) * cycle.GUST_SECONDS)
        assert not aurora.points and not aurora.word_opacity
    next_start = len(cycle.ROUTES) * cycle.PERIOD_SECONDS + cycle.ACCUMULATION_SECONDS
    assert cycle.sample(next_start)[2] == 0


def test_christmas_aurora_keeps_rounded_flight_trace_as_it_fades(appearance):
    appearance.choose("christmas")
    snow = appearance.owner._theme_decorations.snow
    aurora = snow.aurora
    for route in range(6):
        aurora.advance(.70, route)
        assert aurora.points[0][1] == aurora.points[-1][1] == 0
        aurora.advance(1.98, route)
        flight = aurora._flight_trace(route, snow.flight_direction(route))
        assert len(aurora.points) == len(flight)
        assert aurora.points[0][1] == aurora.points[-1][1] == 0
        assert max(abs(point.y() - y) for (point, _), (_, _, y) in zip(aurora.points, flight)) < 5
        opacity = aurora.curtain_opacity
        aurora.advance(2.35, route)
        assert 0 < aurora.curtain_opacity < opacity
        assert max(abs(point.y() - y) for (point, _), (_, _, y) in zip(aurora.points, flight)) < 5


def test_sleigh_gust_reaches_globe_from_each_direction(appearance):
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.timer.stop()
    cycle = scene.snow_cycle
    globe = scene.globe
    window = appearance.window
    center = scene.logo.mapTo(window, scene.logo.rect().center()).x()

    for route, (direction, *_height) in enumerate(scene.snow.FLIGHT_PATHS):
        globe._gust_at = None
        base = 100 + route * 10
        cycle.play_gust(base, route)
        arrival = scene.snow.wind_arrival(center, route)
        hit = base + arrival * cycle.GUST_SECONDS

        scene.animation.time = hit - .05
        scene.animation.changed.emit(scene.animation.time)
        assert globe._gust_at is None
        assert globe.tilt() == 0

        scene.animation.time = hit + .12
        scene.animation.changed.emit(scene.animation.time)
        assert abs(globe._gust_at - hit) < .001
        assert globe.tilt() * direction > 3
        wind_x, _, _ = globe.logo_motion()
        assert wind_x * direction > 0

        scene.animation.time = hit + 2.7
        scene.animation.changed.emit(scene.animation.time)
        assert globe.tilt() == 0


@pytest.mark.parametrize("width", [760, 1320])
def test_snow_clears_in_the_sleighs_wake(appearance, width, monkeypatch):
    appearance.window.resize(width, 620)
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.timer.stop()
    scene._refresh()
    snow = scene.snow
    header = scene.header_snow
    cycle = scene.snow_cycle
    header_x = header.mapTo(appearance.window, QPoint()).x()
    scene._animate(0)
    fresh = header.grab()

    for route, (direction, *_height) in enumerate(snow.FLIGHT_PATHS):
        base = 100 + route * 10
        cycle.play_gust(base, route)
        scene._animate(base)
        full = header.grab()
        for fraction in (.05, .25, .5, .75, .95):
            x = round(fraction * header.width())
            arrival = snow.wind_arrival(header_x + x, route)
            sleigh, pitch = snow._sleigh_pose(arrival, route)
            rotation = QTransform().translate(sleigh.center().x(), sleigh.center().y()).rotate(pitch)
            rotated = rotation.translate(-sleigh.center().x(), -sleigh.center().y()).mapRect(sleigh)
            rear = rotated.left() if direction > 0 else rotated.right()
            assert (rear - (header_x + x)) * direction > 0

            # QPixmap.copy takes physical pixels. The wind uses widget coordinates.
            dpr = full.devicePixelRatio()
            strip = QRect(round((x - 1) * dpr), 0, round(3 * dpr), full.height())
            peak = full.copy(strip).toImage()
            bare = fresh.copy(strip).toImage()
            assert peak != bare
            scene._animate(base + (arrival - .006) * cycle.GUST_SECONDS)
            assert header.grab().copy(strip).toImage() == peak
            scene._animate(base + (arrival + .09) * cycle.GUST_SECONDS)
            middle = header.grab().copy(strip).toImage()
            assert middle != peak and middle != bare
            scene._animate(base + (arrival + .19) * cycle.GUST_SECONDS)
            assert header.grab().copy(strip).toImage() == bare

            fraction = (header_x + x) / snow.width()
            origin = fraction if direction > 0 else 1 - fraction
            with monkeypatch.context() as patch:
                patch.setattr(snow, "_wind_flakes", [(origin, 12, .20, .2, 1)])
                assert not snow._gust_flakes(arrival - .001, route)
                assert not snow._gust_flakes(arrival + .01, route)
                [(point, _size, _opacity)] = snow._gust_flakes(arrival + .03, route)
                assert (point.x() - (header_x + x)) * direction > 0
                assert point.y() < snow.header_bottom - 12


def test_christmas_respects_narrow_and_full_logs(appearance):
    from src.tests.test_theme_runtime import flush

    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    editor = scene.host.log_view
    editor.resize(700, 350)
    editor.clear()
    flush(appearance.window)
    scene._refresh()
    assert not scene.skeleton.isHidden()
    editor.setPlainText("\n".join("Log line" for _ in range(70)))
    flush(appearance.window)
    scene._refresh()
    assert scene.skeleton.isHidden()
    assert scene.snowbank.isHidden()
    editor.clear()
    editor.resize(320, 350)
    flush(appearance.window)
    scene._refresh()
    assert scene.skeleton.isHidden()


def test_skeleton_garlands_alternate_bright_and_dim_bulbs(appearance):
    from src.tests.test_theme_runtime import flush

    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.timer.stop()
    scene._refresh()
    flush(appearance.window)
    skeleton = scene.skeleton
    assert skeleton.isVisible()

    frames = []
    for elapsed in (.336, .84, 1.344):
        scene.animation.time = elapsed
        frames.append(skeleton.grab().toImage())

    def visible_brightness(frame, lamp):
        x, y, _angle = lamp
        color = frame.pixelColor(round(x * frame.width() / 1340), round(y * frame.height() / 400))
        return color.lightness() * color.alphaF()

    upper, lower = (strand[0] for strand in skeleton.strands)
    assert visible_brightness(frames[0], upper[0]) > visible_brightness(frames[2], upper[0]) + 35
    assert visible_brightness(frames[1], upper[2]) > visible_brightness(frames[0], upper[2]) + 35
    assert visible_brightness(frames[0], lower[1]) > visible_brightness(frames[1], lower[1]) + 35
    assert visible_brightness(frames[1], lower[4]) > visible_brightness(frames[2], lower[4]) + 35

    # Include the centers of the two lamps hidden by the gift lid and body.
    def gift_face(frame):
        scale_x = frame.width() / 1340
        scale_y = frame.height() / 400
        return frame.copy(round(479 * scale_x), round(252 * scale_y),
                          round(130 * scale_x), round(86 * scale_y))

    assert all(gift_face(frame) == gift_face(frames[0]) for frame in frames[1:])


def test_christmas_support_keeps_skeleton_and_shared_pulse(appearance):
    appearance.choose("christmas")
    provider = appearance.owner._appearance_runtime.active
    scene = provider.decorations
    scene.host.log_view.resize(700, 350)
    scene._refresh()
    context = SupportContext(appearance.window, appearance.owner.footer.frame,
                             Mock(), Mock(), Mock())
    presentation = provider.create_support(context)
    presentation.start(thank_you=True)
    assert scene.animation.pulse_age == 0
    assert not scene.skeleton.isHidden()
    assert presentation.plaque.isVisible()
    assert presentation.plaque.action.isHidden()
    scene.animation.time += 1
    scene.animation.changed.emit(scene.animation.time)
    assert not scene.skeleton.isHidden()
    presentation.plaque.close_button.click()
    context.dismiss.assert_called_once()
    assert presentation.plaque.isHidden()


def test_christmas_support_reanchors_after_resize_with_the_clock_paused(appearance):
    from src.tests.test_theme_runtime import flush

    appearance.choose("christmas")
    provider = appearance.owner._appearance_runtime.active
    scene = provider.decorations
    scene.animation.timer.stop()
    context = SupportContext(appearance.window, appearance.owner.footer.frame,
                             Mock(), Mock(), Mock())
    presentation = provider.create_support(context)
    presentation.logs.hide()
    presentation.start(thank_you=True)
    scene.animation.set_enabled(False)
    position = presentation.plaque.pos()
    window = appearance.window
    window.resize(window.width() + 120, window.height() + 90)
    flush(window)
    assert presentation.plaque.pos() != position
    assert presentation.plaque.isVisible()


def test_christmas_support_replays_wave_caption_and_four_edge_exit(appearance):
    appearance.choose("christmas")
    provider = appearance.owner._appearance_runtime.active
    clock = provider.decorations.animation
    clock.set_enabled(False)
    context = SupportContext(appearance.window, appearance.owner.footer.frame,
                             Mock(), Mock(), Mock())
    presentation = provider.create_support(context)
    for thanks, finish in ((False, 5), (True, 5.5)):
        clock.time = 0
        presentation.start(thank_you=thanks)
        assert presentation.total_seconds == finish
        for timestamp in (1.43, 1.9, finish - 1, finish):
            clock.time = timestamp
            clock.changed.emit(timestamp)
            assert presentation.flying.isVisible() == (thanks and 1.59 <= timestamp < finish)
            assert presentation.crumble.isVisible() == (finish - 1.8 <= timestamp < finish)
        assert not presentation.running and presentation.plaque.isHidden()
    assert context.finished.call_count == 2


def test_ice_caption_breakup_starts_inside_the_iced_letters(appearance):
    from ui.themes.providers.christmas_effects.support_art import IceCaption, TAKEOFF

    caption = IceCaption(appearance.window)
    caption.setText("You’re a legend!")
    caption.place(20, 210, 300)
    caption.advance(TAKEOFF + .8, 5.5)
    image = caption._intact.toImage()
    dpr = image.devicePixelRatio()
    combined = QImage(image.size(), image.format())
    combined.setDevicePixelRatio(dpr)
    combined.fill(Qt.transparent)
    with QPainter(combined) as painter:
        for layer in caption._layers:
            painter.drawPixmap(0, 0, layer)
    assert combined == image
    assert len(caption._particles) > 100
    assert all(image.pixelColor(round(x * dpr), round(y * dpr)).alpha() > 145
               for x, y, *_ in caption._particles)
    original = caption._intact.cacheKey()
    caption.advance(caption.scatter_at(5.5) + .5, 5.5)
    assert caption._intact.cacheKey() == original


def test_christmas_support_prepares_breakup_and_reuses_snapshot(appearance):
    from ui.themes.providers.christmas_effects.support_art import CARD_EXIT
    from src.tests.test_theme_runtime import flush

    appearance.choose("christmas")
    provider = appearance.owner._appearance_runtime.active
    clock = provider.decorations.animation
    clock.set_enabled(False)
    context = SupportContext(appearance.window, appearance.owner.footer.frame,
                             Mock(), Mock(), Mock())
    presentation = provider.create_support(context)
    presentation.logs.hide()
    clock.time = 0.0  # All frame times below are relative to start().
    presentation.start(thank_you=True)
    exit_start = 5.5 - CARD_EXIT
    for elapsed in (exit_start - .2, exit_start - .08, exit_start + .15):
        clock.time = elapsed
        clock.changed.emit(clock.time)
        if elapsed < exit_start - .11:
            assert presentation.crumble.snapshot.isNull()
            assert presentation.crumble._thresholds
        elif elapsed < exit_start:
            assert not presentation.crumble.snapshot.isNull()
            assert presentation.plaque.isVisible()
            assert not presentation._plaque_opacity.isEnabled()
            snapshot = presentation.crumble.snapshot.cacheKey()
        else:
            assert presentation.crumble.snapshot.cacheKey() == snapshot
            assert presentation.plaque.isHidden()
            assert presentation.crumble.isVisible()
    # A naturally scheduled first exit frame can be less than 1/510 into
    # the dissolve and must still have a complete alpha translation table.
    clock.time = exit_start + .001
    presentation.crumble.advance(clock.time, .001 / CARD_EXIT)
    rendered = presentation.crumble.grab().toImage()
    center = rendered.rect().center()
    assert rendered.pixelColor(center).alpha() == 255
    window = appearance.window
    window.resize(window.width() + 58, window.height() + 30)
    flush(window)
    assert not presentation.crumble.snapshot.isNull()
    assert presentation.crumble.snapshot.cacheKey() != snapshot
    assert presentation.crumble.isVisible()
    presentation.stop()
    assert not presentation._motion_timer.isActive()


def test_christmas_tab_snowball_is_a_native_decoration(appearance, monkeypatch):
    from ui.themes.providers.christmas_effects import snowball as snowball_effect
    from src.tests.test_theme_runtime import flush

    delay = Mock(side_effect=[20, 40, 30])
    monkeypatch.setattr(snowball_effect, "uniform", delay)
    appearance.window.resize(1320, 850)
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    clock = scene.animation
    clock.set_enabled(False)
    snowball = scene.snowball
    assert snowball.isVisible()
    assert snowball.x() > snowball.bar.geometry().right()
    initial_due = snowball.due
    assert 0 < initial_due - clock.time <= 20
    monkeypatch.setattr(scene.snow_cycle, "aurora", lambda _time: (None, 0))
    snowball.advance(initial_due - .01)
    assert snowball.started is None
    snowball.advance(initial_due)
    assert snowball.started == initial_due
    assert snowball.due == pytest.approx(initial_due + 40)
    clock.time = initial_due + 2
    snowball.throw()
    assert snowball.due == pytest.approx(clock.time + 30)
    assert [args for args, _kwargs in delay.call_args_list] == [(20, 40)] * 3
    clock.time += .55
    clock.changed.emit(clock.time)
    assert snowball.frame > 1
    snowball.tabs.setFixedWidth(150)
    flush(appearance.window)
    assert snowball.isHidden()
    appearance.choose("original")
    flush(appearance.window)
    assert not shiboken6.isValid(snowball)


def test_snow_globe_shakes_and_clock_sleeps_when_hidden(appearance):
    appearance.choose("christmas")
    scene = appearance.owner._theme_decorations
    scene.animation.time = 0
    assert scene.globe.tilt() == 0
    idle_motion = scene.globe.logo_motion()
    scene.animation.time = 1
    assert scene.globe.tilt() == 0
    assert scene.globe.logo_motion() != idle_motion

    # Compare the same clock time with and without a shake impulse.
    scene.animation.time = 1.055
    idle_motion = scene.globe.logo_motion()
    scene.animation.time = 1
    QApplication.sendEvent(scene.logo, QEvent(QEvent.Enter))
    assert scene.globe._shaken_at == 1
    assert scene.globe.tilt() == 0
    scene.animation.time = 1.055
    assert scene.globe.tilt() > 6
    assert scene.globe.logo_motion()[2] < idle_motion[2] - 4
    scene.animation.time = 1.18
    assert scene.globe.tilt() < -3
    scene.animation.time = 4
    assert scene.globe.tilt() == 0
    scene.animation.pulse()
    assert scene.animation.pulse_age == 0
    appearance.window.hide()
    QApplication.processEvents()
    assert not scene.animation.timer.isActive()
    assert scene.logo.cursor().shape() == Qt.PointingHandCursor


def test_ignored_close_does_not_disable_the_shared_clock(appearance):
    from ui.themes.providers.christmas_effects.scene import WinterClock

    class KeepOpen(QWidget):
        def closeEvent(self, event):  # noqa: N802
            event.ignore()

    window = KeepOpen()
    clock = WinterClock(window, 33)
    try:
        window.show()
        clock.set_enabled(True)
        assert clock.timer.isActive()
        window.close()
        QApplication.processEvents()
        assert window.isVisible()
        assert clock.enabled and clock.timer.isActive()
    finally:
        clock.dispose()
        window.hide()
        window.deleteLater()
