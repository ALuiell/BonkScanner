"""Angled sleigh routes for the Christmas theme."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QRectF

SNOW_CLEAR_PROGRESS = .18


@dataclass(frozen=True)
class AngledFlight:
    direction: int
    points: tuple[tuple[float, float], ...]
    wake_start: float

    def _segment(self, progress):
        phase = max(0.0, min(1.0, progress))
        if phase < .5:
            return self.points[:4], phase * 2
        return self.points[3:], phase * 2 - 1

    def _center(self, snow, progress):
        points, t = self._segment(progress)
        u = 1 - t
        weights = (u ** 3, 3 * u * u * t, 3 * u * t * t, t ** 3)
        x = snow.width() * sum(point[0] * weight for point, weight in zip(points, weights))
        y = snow.header_top + sum(point[1] * weight for point, weight in zip(points, weights))
        return x, y

    def pose(self, snow, progress):
        points, t = self._segment(progress)
        u = 1 - t
        weights = (u * u, 2 * u * t, t * t)
        dx = snow.width() * sum((b[0] - a[0]) * w for a, b, w in zip(points, points[1:], weights))
        dy = sum((b[1] - a[1]) * w for a, b, w in zip(points, points[1:], weights))
        angle = 25 * math.tanh(math.degrees(math.atan2(dy, abs(dx))) / 25) * self.direction
        width, _distance = snow._flight_dimensions()
        height = width * 48 / 108
        x, y = self._center(snow, progress)
        return QRectF(x - width / 2, y - height / 2, width, height), angle

    def _rear_x(self, snow, progress):
        # The extra clearance covers the rear corner when the sleigh pitches.
        width, distance = snow._flight_dimensions()
        center, _y = self._center(snow, progress)
        return (center + self.direction * (max(0., progress - 1) * distance - .56 * width))

    def wind_entry(self, snow):
        return self._rear_x(snow, self.wake_start)

    def wind_front(self, snow, progress):
        # Wind keeps moving a little after the sleigh goes out of frame.
        head = max(self.wake_start, progress - .025)
        front = self._rear_x(snow, head)
        cleared = self._rear_x(snow, max(self.wake_start - .018, head - SNOW_CLEAR_PROGRESS))
        return cleared, front

    def wind_arrival(self, snow, x):
        if (x - self.wind_entry(snow)) * self.direction < 0:
            return float("inf")
        lo, hi = self.wake_start, 1.5
        for _ in range(11):
            mid = (lo + hi) / 2
            if (self._rear_x(snow, mid) - x) * self.direction < 0:
                lo = mid
            else:
                hi = mid
        return hi + .025


ANGLED_FLIGHTS = {
    "Corner dive": AngledFlight(
        -1, ((.94, -64), (.90, 6), (.76, 58), (.57, 49),
             (.38, 40), (.24, 8), (.18, -64)), .15,
    ),
    "Center swoop": AngledFlight(
        1, ((.39, -64), (.43, -2), (.48, 44), (.65, 52),
            (.82, 60), (.95, 59), (1.09, 54)), .19,
    ),
}
