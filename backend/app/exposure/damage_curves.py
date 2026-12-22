"""Exposure Eclipse damage-ratio curve sets by segment, on Form V-1 10 mph bands.

Ported directly from ExposureEclipse ``backend/app/services/damage_curves.py`` and
``event_loss.py`` (lognormal band math) so calibrated hurricane/wind damage curves
run natively inside RoaringLion.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

LOSS_SEGMENTS: tuple[str, ...] = ("RESIDENTIAL", "COMMERCIAL", "AUTO")
BAND_MPH_LO: tuple[int, ...] = (41, 51, 61, 71, 81, 91, 101, 111, 121, 131, 141, 151, 161)
BAND_MID: tuple[float, ...] = tuple(lo + 4.5 for lo in BAND_MPH_LO)
ZERO_DAMAGE_MPH = 39.0
REF_MARINE_MPH = 64.0 * 1.15078
Z90 = 1.2815515655446004

_PRIOR_PCT: tuple[float, ...] = (
    0.11, 0.26, 0.73, 1.68, 3.79, 7.66, 14.6, 26.1, 32.6, 43.5, 52.4, 60.8, 72.1
)
PRIOR_ID = "form-v1-prior"
RETIRED_CURVE_SET_IDS = frozenset({"air", "kcc", "rms"})
UNCALIBRATED_SEGMENT_SCALE: dict[str, float] = {
    "RESIDENTIAL": 1.0,
    "COMMERCIAL": 1.0,
    "AUTO": 0.15,
}
DEFAULT_WIND_FACTOR = 0.80
DEFAULT_DEDUCTIBLE: dict[str, float] = {"RESIDENTIAL": 0.013, "COMMERCIAL": 0.03, "AUTO": 0.03}
DEFAULT_SIGMA_COUNTY = 0.9
DEFAULT_SIGMA_EVENT = 0.45


def land_mph(
    marine_mph: float,
    factor: float,
    exponent: float = 0.0,
    floor: float = 0.0,
) -> float:
    """Convert marine 1-minute sustained wind (mph) to over-land curve wind (mph)."""
    if marine_mph <= 0:
        return 0.0
    shape = (marine_mph / REF_MARINE_MPH) ** exponent if exponent else 1.0
    return factor * marine_mph * max(floor, shape)


def interp_weights(curve_mph: float) -> list[tuple[int, float]]:
    """Linear weights on band midpoints so DR(mph) = sum(w * DR_b)."""
    if curve_mph <= ZERO_DAMAGE_MPH:
        return []
    if curve_mph <= BAND_MID[0]:
        return [(0, (curve_mph - ZERO_DAMAGE_MPH) / (BAND_MID[0] - ZERO_DAMAGE_MPH))]
    if curve_mph >= BAND_MID[-1]:
        return [(len(BAND_MID) - 1, 1.0)]
    i = int((curve_mph - BAND_MID[0]) // 10)
    t = (curve_mph - BAND_MID[i]) / (BAND_MID[i + 1] - BAND_MID[i])
    return [(i, 1.0 - t), (i + 1, t)]


def lognormal_band(mean: float, sigma: float) -> dict[str, float]:
    """Lognormal P10 / P50 / P90 uncertainty band around a deterministic mean loss."""
    if mean <= 0:
        return {"mean": 0.0, "p10": 0.0, "p50": 0.0, "p90": 0.0}
    s = max(0.0, sigma)
    median = mean * math.exp(-0.5 * s * s)
    return {
        "mean": round(mean, 4),
        "p10": round(median * math.exp(-Z90 * s), 4),
        "p50": round(median, 4),
        "p90": round(median * math.exp(Z90 * s), 4),
    }


@dataclass(frozen=True)
class CurveSet:
    id: str
    label: str
    kind: str  # "calibrated" | "vendor"
    segments: dict[str, tuple[float, ...]]
    wind_factor: float = DEFAULT_WIND_FACTOR
    wind_exponent: float = 0.0
    wind_floor: float = 0.0
    deductible: dict[str, float] = field(default_factory=dict)
    sigma_log_county: float = DEFAULT_SIGMA_COUNTY
    sigma_log_event: float = DEFAULT_SIGMA_EVENT
    created_at: str | None = None
    fit: dict | None = None

    def dr(self, segment: str, marine_mph: float, wind_multiplier: float = 1.0) -> float:
        """Insured damage ratio (0..1) for a segment at a given marine wind speed (mph)."""
        seg_key = segment.upper()
        if seg_key == "INDUSTRIAL":
            seg_key = "COMMERCIAL"
        elif seg_key in {"AUTOMOBILE", "AUTO"}:
            seg_key = "AUTO"
        elif seg_key == "RESIDENTIAL":
            seg_key = "RESIDENTIAL"
        elif seg_key == "COMMERCIAL":
            seg_key = "COMMERCIAL"
        table = self.segments.get(seg_key) or self.segments.get("COMMERCIAL")
        if not table or marine_mph <= 0:
            return 0.0
        mph = land_mph(marine_mph, self.wind_factor, self.wind_exponent, self.wind_floor) * wind_multiplier
        weights = interp_weights(mph)
        raw = sum(w * table[idx] for idx, w in weights)
        ded = self.deductible.get(seg_key, 0.0)
        if ded > 0.0:
            raw = max(0.0, raw - ded)
        return max(0.0, min(1.0, raw))

    def to_wire(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "bandsMphLo": list(BAND_MPH_LO),
            "segments": {k: list(v) for k, v in self.segments.items()},
            "windFactor": self.wind_factor,
            "windExponent": self.wind_exponent,
            "windFloor": self.wind_floor,
            "sigmaLogCounty": self.sigma_log_county,
            "sigmaLogEvent": self.sigma_log_event,
            "createdAt": self.created_at,
            "fit": self.fit,
        }


def _prior_curve_set() -> CurveSet:
    base = tuple(v / 100.0 for v in _PRIOR_PCT)
    return CurveSet(
        id=PRIOR_ID,
        label="Form V-1 KCC Prior (uncalibrated)",
        kind="vendor",
        segments={
            seg: tuple(round(v * UNCALIBRATED_SEGMENT_SCALE[seg], 6) for v in base)
            for seg in LOSS_SEGMENTS
        },
        wind_factor=DEFAULT_WIND_FACTOR,
        deductible=dict(DEFAULT_DEDUCTIBLE),
        sigma_log_county=DEFAULT_SIGMA_COUNTY,
        sigma_log_event=DEFAULT_SIGMA_EVENT,
    )


@lru_cache(maxsize=1)
def load_curve_sets() -> tuple[CurveSet, ...]:
    """Load the PCS-calibrated curve set bundled in this package plus the Form V-1 prior."""
    path = Path(__file__).resolve().parent / "calibrated_curves.json"
    out: list[CurveSet] = []
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        out.append(
            CurveSet(
                id=raw["id"],
                label=raw["label"],
                kind=raw.get("kind", "calibrated"),
                segments={k: tuple(float(x) for x in v) for k, v in raw["segments"].items()},
                wind_factor=float(raw.get("windFactor", DEFAULT_WIND_FACTOR)),
                wind_exponent=float(raw.get("windExponent", 0.0)),
                wind_floor=float(raw.get("windFloor", 0.0)),
                deductible={k: float(v) for k, v in (raw.get("deductible") or {}).items()},
                sigma_log_county=float(raw.get("sigmaLogCounty", DEFAULT_SIGMA_COUNTY)),
                sigma_log_event=float(raw.get("sigmaLogEvent", DEFAULT_SIGMA_EVENT)),
                created_at=raw.get("createdAt"),
                fit=raw.get("fit"),
            )
        )
    out.append(_prior_curve_set())
    return tuple(out)


def default_curve_set() -> CurveSet:
    return load_curve_sets()[0]


def resolve_curve_set(curve_set_id: str | None) -> tuple[CurveSet, list[str]]:
    """Resolve a curve set by ID; retired vendor IDs fall back to the calibrated default."""
    notes: list[str] = []
    sets = load_curve_sets()
    if not curve_set_id:
        return sets[0], notes
    cid = curve_set_id.strip()
    if cid.lower() in RETIRED_CURVE_SET_IDS:
        notes.append(
            f"Curve set '{cid}' was retired; fell back to calibrated default '{sets[0].id}'."
        )
        return sets[0], notes
    for cs in sets:
        if cs.id == cid:
            return cs, notes
    raise KeyError(f"Unknown damage curve set '{curve_set_id}'")
