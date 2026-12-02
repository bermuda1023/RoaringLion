"""Ensemble-consensus envelope from ATCF a-deck model tracks.

Ported from ExposureEclipse (`backend/app/services/ensemble_envelope.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.exposure.atcf_adecks import ENSEMBLE_FAMILIES, ModelTrack

LEAD_ANCHORS_H: tuple[int, ...] = (12, 24, 36, 48, 72, 96, 120, 144, 168)


@dataclass(slots=True, frozen=True)
class EnvelopePoint:
    hours_out: int
    lat: float
    lon: float


@dataclass(slots=True, frozen=True)
class EnsembleEnvelope:
    members_used: int
    ring: list[tuple[float, float]]
    anchor_hulls: dict[int, list[EnvelopePoint]]


def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _convex_hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts
    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _corridor_points(members: list[ModelTrack]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for track in members:
        fixes = track.fixes
        for i, fix in enumerate(fixes):
            if i + 1 < len(fixes):
                nxt = fixes[i + 1]
                dlon, dlat = nxt.lon - fix.lon, nxt.lat - fix.lat
            elif i > 0:
                prv = fixes[i - 1]
                dlon, dlat = fix.lon - prv.lon, fix.lat - prv.lat
            else:
                dlon, dlat = 1.0, 0.0
            norm = (dlon * dlon + dlat * dlat) ** 0.5 or 1.0
            ox = -dlat / norm * 0.45
            oy = dlon / norm * 0.45
            out.append((fix.lon + ox, fix.lat + oy))
            out.append((fix.lon - ox, fix.lat - oy))
    return out


def _member_position_at(track: ModelTrack, hours: int) -> tuple[float, float] | None:
    for f in track.fixes:
        if f.hours_out == hours:
            return (f.lon, f.lat)
    return None


def build_envelope(
    tracks: list[ModelTrack],
    *,
    include_families: frozenset[str] | None = None,
    min_members: int = 5,
) -> EnsembleEnvelope | None:
    families = include_families or ENSEMBLE_FAMILIES
    members = [t for t in tracks if t.family in families]
    if len(members) < min_members:
        return None

    union_pts: list[tuple[float, float]] = []
    anchor_hulls: dict[int, list[EnvelopePoint]] = {}
    for h in LEAD_ANCHORS_H:
        positions = [
            p for t in members if (p := _member_position_at(t, h)) is not None
        ]
        if len(positions) < 3:
            continue
        hull = _convex_hull(positions)
        anchor_hulls[h] = [
            EnvelopePoint(hours_out=h, lat=lat, lon=lon) for (lon, lat) in hull
        ]
        union_pts.extend(hull)

    if not union_pts:
        union_pts = _corridor_points(members)
    if not union_pts:
        return None

    ring = _convex_hull(union_pts)
    if len(ring) < 3:
        ring = _convex_hull(_corridor_points(members))
    if len(ring) < 3:
        return None
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return EnsembleEnvelope(
        members_used=len(members),
        ring=ring,
        anchor_hulls=anchor_hulls,
    )


__all__ = [
    "EnsembleEnvelope",
    "EnvelopePoint",
    "LEAD_ANCHORS_H",
    "build_envelope",
]
