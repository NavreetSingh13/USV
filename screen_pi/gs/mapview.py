"""Map rendering for the operator console.

Pure ``tkinter.Canvas`` line art: no basemap tiles, no network fetch, no
shapely. That is a deliberate constraint for a boat with a 1 km radio link
— a tile server is a dependency that fails exactly when it matters, and a
cached basemap on a Pi's SD card is a liability.

What the operator actually needs from a map is: where the survey boundary
is, where the planned lawnmower lines are, the track the boat has sailed,
where the boat is *now*, and which way it is pointing. Every one of those is
a polyline or a marker in local metres, and all of them are drawn here.

Projection
----------
Web-Mercator at the boundary's centre latitude, good to well under a metre
for a survey-sized area. Longitude degrees are scaled by ``cos(lat)`` so a
metre is a metre in both axes; without that a 1 km east-west survey looks
stretched and every distance judgement is wrong.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# -- palette (dark, low-glare for a night survey) ------------------------- #
BG = "#0d1117"
GRID = "#1b2430"
BOUNDARY = "#3fb950"
BOUNDARY_FILL = "#12261a"
PLANNED = "#58a6ff"
TRACK = "#e3b341"
TRACK_OLD = "#6b5a20"
BOAT = "#f85149"
WAYPOINT = "#8b949e"
CURRENT = "#ff7b72"
CTE = "#d2a8ff"
TEXT = "#c9d1d9"
LABEL_BG = "#161b22"

#: Metres of grid spacing to aim for, adjusted by zoom.
_TARGET_GRID_M = 50.0


def metres_per_degree_lat() -> float:
    """~110.54 km per degree at the equator; constant enough for a survey."""
    return 110_540.0


def project(lat: float, lon: float, lat0: float) -> tuple[float, float]:
    """Local ENU projection to (x=east m, y=north m) about ``lat0``.

    Returns metres, not degrees. ``lat0`` is the reference latitude for the
    longitude scale so that a metre in x equals a metre in y.
    """
    m_per_deg_lat = metres_per_degree_lat()
    m_per_deg_lon = 111_320.0 * max(0.01, math.cos(math.radians(lat0)))
    return lon * m_per_deg_lon, lat * m_per_deg_lat


class LocalFrame:
    """Converts lat/lon to canvas pixels for a given viewport.

    The origin is fixed at construction (the survey centre) so that panning
    and zooming do not accumulate floating-point drift, and the projection
    is computed once per point rather than per frame.
    """

    def __init__(
        self, lat0: float, lon0: float, width: int, height: int, pad: int = 40
    ):
        self.lat0 = lat0
        self.lon0 = lon0
        self.m_per_deg_lat = metres_per_degree_lat()
        self.m_per_deg_lon = 111_320.0 * max(0.01, math.cos(math.radians(lat0)))
        self.x0, self.y0 = lon0 * self.m_per_deg_lon, lat0 * self.m_per_deg_lat
        self.width = width
        self.height = height
        self.pad = pad
        self.zoom = 1.0
        self.center_px = (width / 2.0, height / 2.0)

    def set_viewport(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.center_px = (width / 2.0, height / 2.0)

    def set_zoom(self, zoom: float) -> None:
        self.zoom = max(0.05, min(400.0, zoom))

    def to_px(self, lat: float, lon: float) -> tuple[float, float]:
        """Lat/lon to canvas pixel. Note the y flip: north is up."""
        east = lon * self.m_per_deg_lon - self.x0
        north = lat * self.m_per_deg_lat - self.y0
        return (
            self.center_px[0] + east * self.zoom,
            self.center_px[1] - north * self.zoom,
        )

    def to_latlon(self, px: tuple[float, float]) -> tuple[float, float]:
        """Canvas pixel back to lat/lon — for click-to-move-waypoint."""
        east = (px[0] - self.center_px[0]) / self.zoom
        north = (self.center_px[1] - px[1]) / self.zoom
        return (
            self.y0 / self.m_per_deg_lat + north / self.m_per_deg_lat,
            (self.x0 + east) / self.m_per_deg_lon,
        )

    def fit(
        self,
        lats: list[float],
        lons: list[float],
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        """Zoom and centre so every point fits with padding."""
        if not lats or not lons:
            return
        w = width if width is not None else self.width
        h = height if height is not None else self.height
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
        lat0 = (min_lat + max_lat) / 2.0
        lon0 = (min_lon + max_lon) / 2.0
        self.lat0, self.lon0 = lat0, lon0
        self.m_per_deg_lat = metres_per_degree_lat()
        self.m_per_deg_lon = 111_320.0 * max(0.01, math.cos(math.radians(lat0)))
        self.x0, self.y0 = lon0 * self.m_per_deg_lon, lat0 * self.m_per_deg_lat

        span_north = (max_lat - min_lat) * self.m_per_deg_lat
        span_east = (max_lon - min_lon) * self.m_per_deg_lon
        usable_w = max(40.0, w - 2 * self.pad)
        usable_h = max(40.0, h - 2 * self.pad)
        zx = usable_w / span_east if span_east > 1e-9 else 50.0
        zy = usable_h / span_north if span_north > 1e-9 else 50.0
        self.set_zoom(min(zx, zy))
        self.center_px = (w / 2.0, h / 2.0)

    def scale_bar_metres(self) -> float:
        """A round number of metres that occupies ~1/6 of the viewport width."""
        target_px = max(40.0, self.width / 6.0)
        raw_m = target_px / self.zoom
        if raw_m <= 0:
            return 1.0
        for candidate in (0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000):
            if candidate >= raw_m:
                return float(candidate)
        return 10_000.0

    def grid_spacing(self) -> float:
        """Grid spacing in metres, snapped to 1-2-5."""
        raw = _TARGET_GRID_M / max(0.05, self.zoom)
        exp = math.floor(math.log10(raw)) if raw > 0 else 0
        base = 10.0**exp
        for mult in (1.0, 2.0, 5.0, 10.0):
            if base * mult >= raw:
                return base * mult
        return base * 10.0


@dataclass
class ViewState:
    """What the map widget needs, decoupled from the link and the app."""

    boat_lat: float | None = None
    boat_lon: float | None = None
    boat_heading_deg: float | None = None
    track: list[tuple[float, float]] = None  # type: ignore[assignment]
    boundary: list[tuple[float, float]] = None  # type: ignore[assignment]
    planned: list[tuple[float, float]] = None  # type: ignore[assignment]
    waypoints: list[tuple[float, float]] = None  # type: ignore[assignment]
    current_wp: int = 0
    show_cte: bool = True
    cte_m: float | None = None
    track_heading_deg: float | None = None
    status: str = "no telemetry"
    armed: bool = False
    state: str = "IDLE"

    def __post_init__(self) -> None:
        for name in ("track", "boundary", "planned", "waypoints"):
            if getattr(self, name) is None:
                setattr(self, name, [])


def compass_points(
    heading_deg: float | None, radius: float, cx: float, cy: float
) -> list[float]:
    """Arrow polygon pointing along ``heading_deg`` (0 = north, CW).

    Returns a flat ``[x0, y0, x1, y1, ...]`` list ready for
    ``create_polygon``. Screen y grows downward, so a clockwise compass
    rotation from north becomes a *counter*-clockwise screen rotation, which
    is why the cosine term carries the ``fwd`` axis.
    """
    if heading_deg is None:
        return []
    rad = math.radians(heading_deg)

    def rot(fwd: float, right: float) -> tuple[float, float]:
        # (fwd along the heading, right to starboard) -> screen position.
        # A compass heading is 0 = north = up the screen and increases
        # clockwise, so the forward unit vector is (sin, -cos) in screen
        # axes. Getting this wrong points the boat 90 deg off, which is
        # exactly wrong at the cardinal headings an operator steers by.
        s, c = math.sin(rad), math.cos(rad)
        return (cx + fwd * s + right * c, cy - fwd * c + right * s)

    verts: list[float] = []
    for fwd, right in (
        (radius, 0.0),
        (-0.45 * radius, 0.55 * radius),
        (-0.2 * radius, 0.0),
        (-0.45 * radius, -0.55 * radius),
    ):
        vx, vy = rot(fwd, right)
        verts.extend((vx, vy))
    return verts


def draw_map(canvas: Any, frame: LocalFrame, view: ViewState) -> None:
    """Render one frame onto a ``tkinter.Canvas``.

    ``canvas`` is duck-typed on purpose (``create_line``, ``create_oval``,
    ...) so this module is testable with a recording fake and needs no
    display — which matters, because the test suite runs headless.
    """
    canvas.delete("all")
    w, h = frame.width, frame.height

    # -- background + grid ---------------------------------------------- #
    canvas.create_rectangle(0, 0, w, h, fill=BG, outline="")
    spacing = frame.grid_spacing()
    step_px = spacing * frame.zoom
    if 3 < step_px < 4000:
        i = 0
        while i * step_px < w + step_px:
            x = i * step_px
            canvas.create_line(x, 0, x, h, fill=GRID)
            i += 1
        j = 0
        while j * step_px < h + step_px:
            y = j * step_px
            canvas.create_line(0, y, w, y, fill=GRID)
            j += 1

    # -- boundary ------------------------------------------------------- #
    if len(view.boundary) >= 3:
        pts = [c for p in view.boundary for c in frame.to_px(*p)]
        canvas.create_polygon(*pts, fill=BOUNDARY_FILL, outline="", width=0)
        canvas.create_line(*pts, *pts[:2], fill=BOUNDARY, width=2)

    # -- planned lawnmower lines ---------------------------------------- #
    if len(view.planned) >= 2:
        pts = [c for p in view.planned for c in frame.to_px(*p)]
        canvas.create_line(*pts, fill=PLANNED, width=1, dash=(3, 3))

    # -- sailed track ---------------------------------------------------- #
    if len(view.track) >= 2:
        pts = [c for p in view.track for c in frame.to_px(*p)]
        # Oldest third dimmed, so recency is visible without animation.
        third = max(2, len(pts) // 3)
        canvas.create_line(*pts[0:third], fill=TRACK_OLD, width=2, smooth=False)
        canvas.create_line(*pts[third - 2 :], fill=TRACK, width=2, smooth=False)

    # -- waypoints ------------------------------------------------------- #
    for idx, (lat, lon) in enumerate(view.waypoints):
        x, y = frame.to_px(lat, lon)
        if idx == view.current_wp:
            canvas.create_oval(x - 5, y - 5, x + 5, y + 5, fill=CURRENT, outline="")
        else:
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=WAYPOINT, outline="")
            if 0 < idx < len(view.waypoints) - 1 and len(view.waypoints) <= 60:
                canvas.create_text(
                    x, y - 10, text=str(idx), fill=TEXT, font=("TkDefaultFont", 7)
                )

    # -- boat ------------------------------------------------------------ #
    if view.boat_lat is not None and view.boat_lon is not None:
        bx, by = frame.to_px(view.boat_lat, view.boat_lon)
        tri = compass_points(view.boat_heading_deg, 13.0, bx, by)
        if tri:
            canvas.create_polygon(*tri, fill=BOAT, outline="#ffffff", width=1)
        else:
            canvas.create_oval(bx - 5, by - 5, bx + 5, by + 5, fill=BOAT, outline="")
        # CTE vector: from the boat toward the active waypoint, only if shown.
        if view.show_cte and view.cte_m is not None and view.waypoints:
            if 0 <= view.current_wp < len(view.waypoints):
                tx, ty = frame.to_px(*view.waypoints[view.current_wp])
                canvas.create_line(bx, by, tx, ty, fill=CTE, width=1, dash=(2, 4))
        # CTD label
        canvas.create_text(
            bx + 14,
            by - 14,
            text="BOAT",
            fill=BOAT,
            anchor="w",
            font=("TkDefaultFont", 8, "bold"),
        )

    # -- scale bar + zoom + status ---------------------------------------- #
    bar_m = frame.scale_bar_metres()
    bar_px = bar_m * frame.zoom
    y0 = h - 26
    canvas.create_line(18, y0, 18 + bar_px, y0, fill=TEXT, width=2)
    canvas.create_line(18, y0 - 4, 18, y0 + 4, fill=TEXT, width=2)
    canvas.create_line(18 + bar_px, y0 - 4, 18 + bar_px, y0 + 4, fill=TEXT, width=2)
    canvas.create_text(
        18 + bar_px / 2,
        y0 - 12,
        text=f"{bar_m:.0f} m",
        fill=TEXT,
        font=("TkDefaultFont", 8),
    )
    canvas.create_text(
        w - 12,
        14,
        text=f"zoom x{frame.zoom:.1f}",
        fill=TEXT,
        anchor="ne",
        font=("TkDefaultFont", 8),
    )

    # Armed banner: the single most important thing on this screen.
    banner = "ARMED" if view.armed else view.state
    fill = "#7d1a1a" if view.armed else LABEL_BG
    canvas.create_rectangle(8, 8, 8 + 9 * len(banner), 28, fill=fill, outline="")
    canvas.create_text(
        12,
        18,
        text=banner,
        fill="#ffffff",
        anchor="w",
        font=("TkDefaultFont", 9, "bold"),
    )
    canvas.create_text(
        w - 12,
        h - 12,
        text=view.status,
        fill=TEXT,
        anchor="se",
        font=("TkDefaultFont", 8),
    )


__all__ = [
    "BG",
    "BOAT",
    "BOUNDARY",
    "CTE",
    "PLANNED",
    "TRACK",
    "LocalFrame",
    "ViewState",
    "compass_points",
    "draw_map",
    "metres_per_degree_lat",
    "project",
]
