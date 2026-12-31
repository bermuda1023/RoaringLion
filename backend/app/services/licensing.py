"""Offline asymmetric Ed25519 (RFC 8032) enterprise license verification & entitlements.

Why asymmetric offline verification:
- S&P 500 / Tier-1 reinsurance carrier deployments frequently run inside air-gapped or
  zero-egress VPCs where external "phone-home" license servers are blocked by InfoSec.
- Only the 32-byte Ed25519 PUBLIC key ships inside the compiled customer appliance.
  The 32-byte Ed25519 PRIVATE signing seed stays strictly offline with the vendor
  (used via ``backend/scripts/issue_license.py`` to mint signed ``KRL1.<payload>.<sig>`` tokens).
- In compiled appliances (``APPLIANCE_LOCKED = True``), mandatory enforcement and the vendor
  public key are baked directly into the native ``.so`` binary so environment variables can
  never disable licensing or substitute an untrusted public key.
- Enforces:
  1. Cryptographic signature, deployment profile, expiry + grace window, and monotonic
     server clock-rollback protection (high-water mark persisted in ``DeskPreferenceRecord``).
  2. ``maxProgrammes`` across ALL contract creation paths (API, ILW, renewal, intake confirm).
  3. ``features`` route gating (``optimizer``, ``live_weather``, ``cat_model_api``,
     ``shadow_revaluation``, or ``all``).
  4. ``maxSeats`` rolling 30-day active SSO user enforcement (persisted in ``DeskPreferenceRecord``).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import threading
from typing import Any, Literal, Mapping

LICENSE_KEY_ENV = "KRAKEN_LICENSE_KEY"
LICENSE_PUBLIC_KEY_ENV = "KRAKEN_LICENSE_PUBLIC_KEY"
REQUIRE_LICENSE_ENV = "KRAKEN_REQUIRE_LICENSE"
TOKEN_PREFIX = "KRL1"

# Default vendor Ed25519 public key (hex, 32 bytes). Override via KRAKEN_LICENSE_PUBLIC_KEY
# in dev/tests only. In compiled customer appliances (`APPLIANCE_LOCKED = True`), this key
# and mandatory enforcement are baked directly into the native `.so` binary so environment
# variables can never disable licensing or substitute an untrusted public key.
DEFAULT_VENDOR_PUBLIC_KEY_HEX = (
    "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c"
)
APPLIANCE_LOCKED = False

CLOCK_HWM_PREF_KEY = "kraken_license_clock_hwm"
ACTIVE_SEATS_PREF_KEY = "kraken_license_active_seats"
CLOCK_ROLLBACK_TOLERANCE_S = 900  # Allow up to 15 minutes benign NTP adjustment
SEAT_WINDOW_DAYS = 30

LicenseStatusCode = Literal[
    "UNENFORCED_DEV",
    "VALID",
    "GRACE_PERIOD",
    "MISSING",
    "INVALID_FORMAT",
    "INVALID_SIGNATURE",
    "EXPIRED",
    "CLOCK_ROLLBACK",
    "MODE_NOT_PERMITTED",
]


class LicenseEntitlementError(PermissionError):
    """Raised when a licensed entitlement cap (programmes, seats, or feature) is exceeded."""

    def __init__(self, message: str, *, code: str = "ENTITLEMENT_EXCEEDED") -> None:
        super().__init__(message)
        self.code = code


# ─────────────────────────── Pure-Stdlib RFC 8032 Ed25519 ───────────────────────────

_P = (1 << 255) - 19
_L = (1 << 252) + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_BY = (4 * pow(5, _P - 2, _P)) % _P
_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BASE_EXT = (_BX, _BY, 1, (_BX * _BY) % _P)
_NEUTRAL_EXT = (0, 1, 1, 0)

EdPoint = tuple[int, int, int, int]


def _ed_add(p1: EdPoint, p2: EdPoint) -> EdPoint:
    """Unified extended twisted Edwards point addition (RFC 8032 Section 5.1.4)."""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return (e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P


def _ed_mul(pt: EdPoint, scalar: int) -> EdPoint:
    res = _NEUTRAL_EXT
    addend = pt
    k = scalar
    while k > 0:
        if k & 1:
            res = _ed_add(res, addend)
        addend = _ed_add(addend, addend)
        k >>= 1
    return res


def _encode_point(pt: EdPoint) -> bytes:
    x, y, z, _ = pt
    z_inv = pow(z, _P - 2, _P)
    ax = (x * z_inv) % _P
    ay = (y * z_inv) % _P
    encoded = ay | ((ax & 1) << 255)
    return encoded.to_bytes(32, "little")


def _decode_point(raw: bytes) -> EdPoint:
    if len(raw) != 32:
        raise ValueError("Ed25519 point must be 32 bytes")
    unpacked = int.from_bytes(raw, "little")
    x_sign = (unpacked >> 255) & 1
    y = unpacked & ((1 << 255) - 1)
    if y >= _P:
        raise ValueError("Ed25519 point y out of field range")
    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    x2 = (u * pow(v, _P - 2, _P)) % _P
    if x2 == 0:
        if x_sign:
            raise ValueError("Invalid Ed25519 point with x=0 and sign=1")
        return 0, y, 1, 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * _SQRT_M1) % _P
    if (x * x - x2) % _P != 0:
        raise ValueError("Point does not lie on Ed25519 curve")
    if (x & 1) != x_sign:
        x = _P - x
    return x, y, 1, (x * y) % _P


def _clamp_scalar(raw32: bytes) -> int:
    b = bytearray(raw32)
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return int.from_bytes(b, "little")


def ed25519_public_key_from_seed(seed32: bytes) -> bytes:
    """Derive 32-byte RFC 8032 Ed25519 public key from a 32-byte secret seed."""
    if len(seed32) != 32:
        raise ValueError("Ed25519 private seed must be 32 bytes")
    digest = hashlib.sha512(seed32).digest()
    a = _clamp_scalar(digest[:32])
    return _encode_point(_ed_mul(_BASE_EXT, a))


def ed25519_sign(seed32: bytes, message: bytes) -> bytes:
    """Produce 64-byte deterministic RFC 8032 Ed25519 signature."""
    if len(seed32) != 32:
        raise ValueError("Ed25519 private seed must be 32 bytes")
    digest = hashlib.sha512(seed32).digest()
    a = _clamp_scalar(digest[:32])
    prefix = digest[32:64]
    pub = _encode_point(_ed_mul(_BASE_EXT, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_bytes = _encode_point(_ed_mul(_BASE_EXT, r))
    k = int.from_bytes(hashlib.sha512(r_bytes + pub + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_bytes + s.to_bytes(32, "little")


def is_valid_ed25519_public_key(raw: bytes) -> bool:
    """True when `raw` is an on-curve 32-byte Ed25519 point outside the 8-torsion small subgroup."""
    if len(raw) != 32:
        return False
    try:
        pt = _decode_point(raw)
    except ValueError:
        return False
    return _encode_point(_ed_mul(pt, 8)) != _encode_point(_NEUTRAL_EXT)


def ed25519_verify(public_key32: bytes, message: bytes, signature64: bytes) -> bool:
    """Verify 64-byte RFC 8032 Ed25519 signature against 32-byte public key (rejects low-order keys)."""
    if len(public_key32) != 32 or len(signature64) != 64:
        return False
    s = int.from_bytes(signature64[32:64], "little")
    if s >= _L:
        return False
    try:
        a_pt = _decode_point(public_key32)
        r_pt = _decode_point(signature64[:32])
    except ValueError:
        return False
    if _encode_point(_ed_mul(a_pt, 8)) == _encode_point(_NEUTRAL_EXT):
        return False
    k = int.from_bytes(hashlib.sha512(signature64[:32] + public_key32 + message).digest(), "little") % _L
    lhs = _ed_mul(_ed_mul(_BASE_EXT, s), 8)
    rhs = _ed_mul(_ed_add(r_pt, _ed_mul(a_pt, k)), 8)
    return _encode_point(lhs) == _encode_point(rhs)


# ─────────────────────────── Monotonic Clock HWM & Seat Store ───────────────────────────

_STATE_LOCK = threading.Lock()
_CACHED_CLOCK_HWM: datetime | None = None
_LAST_HWM_DB_WRITE: datetime | None = None
_CACHED_SEATS: dict[str, str] | None = None
_LAST_SEAT_DB_WRITE: dict[str, datetime] = {}


def _read_pref_json(pref_key: str) -> dict[str, Any]:
    try:
        from app.db.database import get_session
        from app.db.models import DeskPreferenceRecord

        with get_session() as db:
            rec = db.get(DeskPreferenceRecord, pref_key)
            if rec is None or not rec.value_json:
                return {}
            parsed = json.loads(rec.value_json)
            return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _write_pref_json(pref_key: str, payload: dict[str, Any]) -> None:
    try:
        from app.db.database import get_session
        from app.db.models import DeskPreferenceRecord

        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        with get_session() as db:
            rec = db.get(DeskPreferenceRecord, pref_key)
            if rec is None:
                db.add(DeskPreferenceRecord(pref_key=pref_key, value_json=raw))
            else:
                rec.value_json = raw
            db.commit()
    except Exception:
        pass


def reset_license_runtime_state(*, clear_db: bool = False) -> None:
    """Reset in-memory clock HWM and seat caches (and optionally persisted rows in tests)."""
    global _CACHED_CLOCK_HWM, _LAST_HWM_DB_WRITE, _CACHED_SEATS
    with _STATE_LOCK:
        _CACHED_CLOCK_HWM = None
        _LAST_HWM_DB_WRITE = None
        _CACHED_SEATS = None
        _LAST_SEAT_DB_WRITE.clear()
    if clear_db:
        try:
            from app.db.database import get_session
            from app.db.models import DeskPreferenceRecord

            with get_session() as db:
                for key in (CLOCK_HWM_PREF_KEY, ACTIVE_SEATS_PREF_KEY):
                    rec = db.get(DeskPreferenceRecord, key)
                    if rec is not None:
                        db.delete(rec)
                db.commit()
        except Exception:
            pass


def _read_db_clock_hwm() -> datetime | None:
    stored = _read_pref_json(CLOCK_HWM_PREF_KEY).get("hwmUtc")
    if isinstance(stored, str) and stored.strip():
        try:
            return _parse_iso_utc(stored)
        except Exception:
            return None
    return None


def _observe_clock_hwm(wall_now: datetime) -> tuple[datetime, bool]:
    """Return ``(effective_now, rollback_detected)`` using a persisted monotonic high-water mark."""
    global _CACHED_CLOCK_HWM, _LAST_HWM_DB_WRITE
    with _STATE_LOCK:
        if _CACHED_CLOCK_HWM is None:
            _CACHED_CLOCK_HWM = _read_db_clock_hwm()

        hwm = _CACHED_CLOCK_HWM
        if hwm is not None and wall_now < hwm - timedelta(seconds=CLOCK_ROLLBACK_TOLERANCE_S):
            return hwm, True

        effective = max(wall_now, hwm) if hwm is not None else wall_now
        should_write = (
            _LAST_HWM_DB_WRITE is None
            or effective >= _LAST_HWM_DB_WRITE + timedelta(seconds=60)
        )
        if should_write:
            # Re-read DB HWM before writing so multi-worker API pods never overwrite a higher sibling HWM.
            db_hwm = _read_db_clock_hwm()
            if db_hwm is not None:
                if wall_now < db_hwm - timedelta(seconds=CLOCK_ROLLBACK_TOLERANCE_S):
                    _CACHED_CLOCK_HWM = max(effective, db_hwm)
                    return db_hwm, True
                effective = max(effective, db_hwm)
            _CACHED_CLOCK_HWM = effective
            _LAST_HWM_DB_WRITE = effective
            _write_pref_json(CLOCK_HWM_PREF_KEY, {"hwmUtc": effective.replace(microsecond=0).isoformat()})
        else:
            _CACHED_CLOCK_HWM = effective
        return effective, False


def _merge_seats_from_db_locked(ref_now: datetime) -> dict[str, str]:
    """Merge persisted seat timestamps from DB into `_CACHED_SEATS` so multi-worker pods never clobber seats."""
    global _CACHED_SEATS
    db_raw = _read_pref_json(ACTIVE_SEATS_PREF_KEY)
    merged: dict[str, str] = dict(_CACHED_SEATS or {})
    for raw_k, raw_v in db_raw.items():
        uid = str(raw_k).strip().lower()
        if not uid or not isinstance(raw_v, str):
            continue
        existing_ts = merged.get(uid)
        if not existing_ts:
            merged[uid] = raw_v
        else:
            try:
                if _parse_iso_utc(raw_v) > _parse_iso_utc(existing_ts):
                    merged[uid] = raw_v
            except Exception:
                pass
    _CACHED_SEATS = merged
    seats, _ = _load_pruned_seats_locked(ref_now)
    return seats


def _load_pruned_seats_locked(ref_now: datetime) -> tuple[dict[str, str], bool]:
    global _CACHED_SEATS
    if _CACHED_SEATS is None:
        raw = _read_pref_json(ACTIVE_SEATS_PREF_KEY)
        _CACHED_SEATS = {str(k).strip().lower(): str(v) for k, v in raw.items() if str(k).strip() and isinstance(v, str)}
    cutoff = ref_now - timedelta(days=SEAT_WINDOW_DAYS)
    pruned: dict[str, str] = {}
    changed = False
    for uid, ts_str in _CACHED_SEATS.items():
        try:
            seen_dt = _parse_iso_utc(ts_str)
            if seen_dt >= cutoff:
                pruned[uid] = ts_str
            else:
                changed = True
        except Exception:
            changed = True
    if changed:
        _CACHED_SEATS = pruned
    return _CACHED_SEATS, changed


def count_active_seats(*, now: datetime | None = None) -> int:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with _STATE_LOCK:
        seats = _merge_seats_from_db_locked(ref_now)
        return len(seats)


def record_and_enforce_seat(
    user_identity: str,
    lic: LicenseEvaluation,
    *,
    now: datetime | None = None,
) -> int:
    """Record a verified corporate SSO user or service identity against rolling 30-day active seats."""
    uid = user_identity.strip().lower()
    if not uid:
        return count_active_seats(now=now)
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with _STATE_LOCK:
        seats, changed = _load_pruned_seats_locked(ref_now)
        if uid not in seats:
            # Refresh from DB before admitting a new seat so sibling pods share the global cap.
            seats = _merge_seats_from_db_locked(ref_now)
            if uid not in seats:
                if lic.enforced and lic.max_seats is not None and len(seats) >= lic.max_seats:
                    raise LicenseEntitlementError(
                        f"Licensed seat limit reached ({len(seats)}/{lic.max_seats} active users in trailing {SEAT_WINDOW_DAYS}d).",
                        code="SEAT_LIMIT_REACHED",
                    )
                seats[uid] = ref_now.replace(microsecond=0).isoformat()
                _LAST_SEAT_DB_WRITE[uid] = ref_now
                _write_pref_json(ACTIVE_SEATS_PREF_KEY, seats)
                return len(seats)
        last_w = _LAST_SEAT_DB_WRITE.get(uid)
        if changed or last_w is None or (ref_now - last_w) >= timedelta(hours=1):
            seats = _merge_seats_from_db_locked(ref_now)
            seats[uid] = ref_now.replace(microsecond=0).isoformat()
            _LAST_SEAT_DB_WRITE[uid] = ref_now
            _write_pref_json(ACTIVE_SEATS_PREF_KEY, seats)
        return len(seats)


# ─────────────────────────── Feature & Programme Entitlements ───────────────────────────


def required_feature_for_path(path: str) -> str | None:
    """Return the license feature key gating an API path, or None for core underwriting routes."""
    p = ((path or "").strip().lower().rstrip("/")) or "/"
    if p.startswith("/api/optimizer"):
        return "optimizer"
    if (
        p == "/api/live"
        or p.startswith("/api/live/")
        or p.startswith("/api/exposure/live-weather")
        or p.startswith("/api/live-weather")
        or p.startswith("/api/exposure/overlays/live-storms")
        or p.startswith("/api/exposure/overlays/recon")
        or p.startswith("/api/exposure/overlays/wildfire")
        or p.startswith("/api/exposure/overlays/flood")
    ):
        return "live_weather"
    if p.startswith("/api/cat-models/book-revaluation"):
        return "shadow_revaluation"
    if (
        p.startswith("/api/cat-models")
        or p.startswith("/api/model-runs")
        or p.startswith("/api/settings/cat-model-connections")
        or p.endswith("/model-recipe/execute")
        or ("/program-changes/" in p and p.endswith("/rerun"))
    ):
        return "cat_model_api"
    return None


def is_feature_permitted(lic: LicenseEvaluation, feature: str | None) -> bool:
    if not feature or not lic.enforced:
        return True
    norm = {f.strip().lower() for f in lic.features if f.strip()}
    if "all" in norm:
        return True
    return feature.strip().lower() in norm


def enforce_programme_cap(live_count: int, *, env: Mapping[str, str] | None = None) -> None:
    """Enforce licensed customer programme cap centrally across every contract creation/renewal path."""
    from app.services.runtime_profile import resolve_profile_name

    lic = verify_license(env, active_profile=resolve_profile_name(env), check_clock_hwm=False)
    if lic.enforced and lic.max_programmes is not None and live_count >= lic.max_programmes:
        raise LicenseEntitlementError(
            f"Licensed programme cap reached ({live_count}/{lic.max_programmes} customer programmes).",
            code="PROGRAMME_CAP_REACHED",
        )


# ─────────────────────────── Token Encoding & Verification ───────────────────────────


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - (len(text) % 4)) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


@dataclass(frozen=True)
class LicenseEvaluation:
    enforced: bool
    permitted: bool
    status: LicenseStatusCode
    reason: str
    license_id: str | None = None
    customer: str | None = None
    issued_at: str | None = None
    expires_at: str | None = None
    grace_days: int = 14
    max_programmes: int | None = None
    max_seats: int | None = None
    deployment_modes: list[str] = field(default_factory=list)
    features: list[str] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        """Governance-safe status payload (never exposes raw license token or keys)."""
        return {
            "enforced": self.enforced,
            "permitted": self.permitted,
            "status": self.status,
            "reason": self.reason,
            "licenseId": self.license_id,
            "customer": self.customer,
            "issuedAt": self.issued_at,
            "expiresAt": self.expires_at,
            "graceDays": self.grace_days,
            "maxProgrammes": self.max_programmes,
            "maxSeats": self.max_seats,
            "deploymentModes": list(self.deployment_modes),
            "features": list(self.features),
        }


def issue_license_token(
    *,
    private_seed_hex: str,
    customer: str,
    license_id: str,
    expires_at: str,
    max_programmes: int | None = 500,
    max_seats: int | None = 40,
    grace_days: int = 14,
    deployment_modes: list[str] | None = None,
    features: list[str] | None = None,
    issued_at: str | None = None,
) -> str:
    """Mint a signed KRL1.<payload>.<signature> enterprise license certificate."""
    seed = bytes.fromhex(private_seed_hex.strip())
    _parse_iso_utc(expires_at)
    if issued_at is not None:
        _parse_iso_utc(issued_at)
    now_iso = issued_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    claims = {
        "v": 1,
        "licenseId": license_id.strip(),
        "customer": customer.strip(),
        "issuedAt": now_iso,
        "expiresAt": expires_at.strip(),
        "graceDays": max(0, int(grace_days)),
        "maxProgrammes": int(max_programmes) if max_programmes is not None else None,
        "maxSeats": int(max_seats) if max_seats is not None else None,
        "deploymentModes": (
            list(deployment_modes)
            if deployment_modes is not None
            else ["onprem", "enterprise_cloud", "starter_cloud"]
        ),
        "features": list(features) if features is not None else ["all"],
    }
    payload_bytes = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64u_encode(payload_bytes)
    signing_input = f"{TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    sig = ed25519_sign(seed, signing_input)
    return f"{TOKEN_PREFIX}.{payload_b64}.{_b64u_encode(sig)}"


def _parse_iso_utc(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_license_enforced(env: Mapping[str, str] | None = None) -> bool:
    if APPLIANCE_LOCKED:
        return True
    source = os.environ if env is None else env
    flag = (source.get(REQUIRE_LICENSE_ENV) or "").strip().lower()
    return flag in {"1", "true", "yes", "on"}


def resolve_public_key_bytes(env: Mapping[str, str] | None = None) -> bytes:
    if APPLIANCE_LOCKED:
        return bytes.fromhex(DEFAULT_VENDOR_PUBLIC_KEY_HEX.strip())
    source = os.environ if env is None else env
    configured = (source.get(LICENSE_PUBLIC_KEY_ENV) or "").strip()
    if configured:
        return bytes.fromhex(configured)
    if is_license_enforced(source):
        raise ValueError(
            "KRAKEN_LICENSE_PUBLIC_KEY must be explicitly set when KRAKEN_REQUIRE_LICENSE=1 on non-appliance builds."
        )
    return bytes.fromhex(DEFAULT_VENDOR_PUBLIC_KEY_HEX.strip())


def verify_license(
    env: Mapping[str, str] | None = None,
    *,
    now: datetime | None = None,
    active_profile: str | None = None,
    check_clock_hwm: bool = False,
) -> LicenseEvaluation:
    """Evaluate active license offline in <0.5 ms with zero network calls."""
    source = os.environ if env is None else env
    enforced = is_license_enforced(source)
    token = (source.get(LICENSE_KEY_ENV) or "").strip()

    if not token:
        if not enforced:
            return LicenseEvaluation(
                enforced=False,
                permitted=True,
                status="UNENFORCED_DEV",
                reason="Development / internal mode (KRAKEN_REQUIRE_LICENSE is off).",
            )
        return LicenseEvaluation(
            enforced=True,
            permitted=False,
            status="MISSING",
            reason="KRAKEN_LICENSE_KEY is required for this enterprise appliance deployment.",
        )

    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return LicenseEvaluation(
            enforced=enforced,
            permitted=False,
            status="INVALID_FORMAT",
            reason="Malformed KRAKEN_LICENSE_KEY certificate (expected KRL1.<payload>.<signature>).",
        )

    try:
        pub_bytes = resolve_public_key_bytes(source)
        payload_bytes = _b64u_decode(parts[1])
        sig_bytes = _b64u_decode(parts[2])
    except Exception:
        return LicenseEvaluation(
            enforced=enforced,
            permitted=False,
            status="INVALID_FORMAT",
            reason="Malformed base64url or public-key encoding in license configuration.",
        )

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    if not ed25519_verify(pub_bytes, signing_input, sig_bytes):
        return LicenseEvaluation(
            enforced=enforced,
            permitted=False,
            status="INVALID_SIGNATURE",
            reason="License cryptographic signature verification failed.",
        )

    try:
        claims = json.loads(payload_bytes.decode("utf-8"))
        if not isinstance(claims, dict):
            raise ValueError("Payload is not a JSON object")
        expires_dt = _parse_iso_utc(str(claims["expiresAt"]))
    except Exception:
        return LicenseEvaluation(
            enforced=enforced,
            permitted=False,
            status="INVALID_FORMAT",
            reason="License payload claims are invalid or missing expiresAt.",
        )

    grace_days = max(0, int(claims.get("graceDays", 14) or 0))
    raw_modes = claims.get("deploymentModes")
    modes_explicit = isinstance(raw_modes, list)
    modes = [str(m).strip().lower() for m in (raw_modes if modes_explicit else []) if str(m).strip()]
    raw_features = claims.get("features")
    features = [
        str(f).strip()
        for f in (raw_features if isinstance(raw_features, list) else ["all"])
        if str(f).strip()
    ]
    max_prog = claims.get("maxProgrammes")
    max_seats = claims.get("maxSeats")
    common = dict(
        license_id=str(claims.get("licenseId") or "") or None,
        customer=str(claims.get("customer") or "") or None,
        issued_at=str(claims.get("issuedAt") or "") or None,
        expires_at=str(claims.get("expiresAt") or "") or None,
        grace_days=grace_days,
        max_programmes=int(max_prog) if max_prog is not None else None,
        max_seats=int(max_seats) if max_seats is not None else None,
        deployment_modes=modes,
        features=features,
    )

    if active_profile and (
        (modes_explicit and not modes)
        or (modes and "all" not in modes and active_profile.lower() not in modes)
    ):
        return LicenseEvaluation(
            enforced=enforced,
            permitted=False,
            status="MODE_NOT_PERMITTED",
            reason=f"License does not authorize deployment profile '{active_profile}' (allowed: {', '.join(modes) or 'none'}).",
            **common,
        )

    wall_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rollback_detected = False
    ref_now = wall_now
    if check_clock_hwm:
        ref_now, rollback_detected = _observe_clock_hwm(wall_now)
        if rollback_detected and enforced:
            return LicenseEvaluation(
                enforced=enforced,
                permitted=False,
                status="CLOCK_ROLLBACK",
                reason=(
                    f"System clock rollback detected (clock {wall_now.isoformat()} is behind monotonic "
                    f"high-water mark {ref_now.isoformat()})."
                ),
                **common,
            )

    if ref_now <= expires_dt:
        return LicenseEvaluation(
            enforced=enforced,
            permitted=True,
            status="VALID",
            reason="Enterprise license verified offline.",
            **common,
        )

    grace_cutoff = expires_dt + timedelta(days=grace_days)
    if ref_now <= grace_cutoff:
        days_left = max(0, int((grace_cutoff - ref_now).total_seconds() // 86400))
        return LicenseEvaluation(
            enforced=enforced,
            permitted=True,
            status="GRACE_PERIOD",
            reason=f"License expired on {claims['expiresAt']}; running in {grace_days}-day renewal grace window ({days_left}d remaining).",
            **common,
        )

    return LicenseEvaluation(
        enforced=enforced,
        permitted=False,
        status="EXPIRED",
        reason=f"License expired on {claims['expiresAt']} and passed its {grace_days}-day grace window.",
        **common,
    )
