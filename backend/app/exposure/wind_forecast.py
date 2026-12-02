"""GFS and ECMWF NWP wind grids, 850-200 hPa shear, point & daily forecasts,
and outer parametric wind-field capping via Open-Meteo.

Ported from ExposureEclipse (`backend/app/services/wind_forecast.py`).
All fetches fail soft (empty grid / empty forecasts) when Open-Meteo is
unreachable or rate-limited, and never cache failures.
"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone

from app.exposure.ttl_cache import TtlCache

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
FETCH_TIMEOUT_S = 15

MODELS: tuple[tuple[str, str], ...] = (
    ("gfs_seamless", "gfs"),
    ("ecmwf_ifs025", "ecmwf"),
)


@dataclass(slots=True, frozen=True)
class ModelForecast:
    model: str
    valid_time_utc: str
    wind_kt: float
    wind_dir_deg: float | None
    wind_gust_kt: float | None


@dataclass(slots=True, frozen=True)
class PointForecast:
    lat: float
    lon: float
    fetched_at_utc: str
    forecasts: list[ModelForecast]


def _mps_to_kt(v: float | None) -> float | None:
    return v * 1.94384 if v is not None else None


_POINT_CACHE_MAX = 256
_point_cache: OrderedDict[tuple[float, float, str], dict] = OrderedDict()


def _fetch_open_meteo_hourly(lat: float, lon: float, model_key: str) -> dict | None:
    key = (lat, lon, model_key)
    hit = _point_cache.get(key)
    if hit is not None:
        _point_cache.move_to_end(key)
        return hit

    params = {
        "latitude": f"{lat:.3f}",
        "longitude": f"{lon:.3f}",
        "hourly": "wind_speed_10m,wind_direction_10m,wind_gusts_10m",
        "wind_speed_unit": "ms",
        "timezone": "UTC",
        "forecast_days": 1,
        "models": model_key,
    }
    url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    _point_cache[key] = data
    while len(_point_cache) > _POINT_CACHE_MAX:
        _point_cache.popitem(last=False)
    return data


def _nearest_hour_index(times: list[str], now: datetime) -> int | None:
    best_i: int | None = None
    best_delta: float | None = None
    for i, t in enumerate(times):
        try:
            dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = abs((dt - now).total_seconds())
        if best_delta is None or delta < best_delta:
            best_delta = delta
            best_i = i
    return best_i


def _extract_hourly_row(
    data: dict, wire_name: str, now: datetime,
) -> ModelForecast | None:
    hourly = (data or {}).get("hourly") or {}
    times = hourly.get("time") or []
    speeds = hourly.get("wind_speed_10m") or []
    dirs = hourly.get("wind_direction_10m") or []
    gusts = hourly.get("wind_gusts_10m") or []
    if not times or not speeds:
        return None
    idx = _nearest_hour_index(times, now)
    if idx is None or idx >= len(speeds):
        return None
    speed_ms = speeds[idx]
    if speed_ms is None:
        return None
    dir_deg = dirs[idx] if idx < len(dirs) else None
    gust_ms = gusts[idx] if idx < len(gusts) else None
    valid_time = times[idx]
    if valid_time and not valid_time.endswith("Z"):
        valid_time = valid_time + "Z"
    return ModelForecast(
        model=wire_name,
        valid_time_utc=valid_time,
        wind_kt=round(float(_mps_to_kt(float(speed_ms)) or 0.0), 1),
        wind_dir_deg=float(dir_deg) if dir_deg is not None else None,
        wind_gust_kt=(
            round(float(_mps_to_kt(float(gust_ms)) or 0.0), 1)
            if gust_ms is not None
            else None
        ),
    )


def point_forecast(lat: float, lon: float) -> PointForecast:
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    lat_q = round(lat * 20) / 20
    lon_q = round(lon * 20) / 20

    forecasts: list[ModelForecast] = []
    with ThreadPoolExecutor(max_workers=len(MODELS)) as pool:
        futures = {
            pool.submit(_fetch_open_meteo_hourly, lat_q, lon_q, key): wire
            for key, wire in MODELS
        }
        for fut, wire in futures.items():
            try:
                data = fut.result()
            except Exception:
                data = None
            if data is None:
                continue
            row = _extract_hourly_row(data, wire, now)
            if row is not None:
                forecasts.append(row)

    order = {wire: i for i, (_k, wire) in enumerate(MODELS)}
    forecasts.sort(key=lambda f: order.get(f.model, 999))
    return PointForecast(lat=lat, lon=lon, fetched_at_utc=now_iso, forecasts=forecasts)


_DAILY_FIELDS = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_sum",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "wind_direction_10m_dominant",
)
_DAILY_DAYS = 5
_DAILY_CACHE: TtlCache[tuple[float, float, str], dict] = TtlCache(
    ttl_s=30 * 60, maxsize=128,
)


@dataclass(slots=True, frozen=True)
class DailyDay:
    date: str
    weather_code: int | None
    temp_max_f: float | None
    temp_min_f: float | None
    precip_in: float | None
    wind_max_kt: float | None
    gust_max_kt: float | None
    wind_dir_deg: float | None


@dataclass(slots=True, frozen=True)
class ModelDaily:
    model: str
    days: list[DailyDay]


@dataclass(slots=True, frozen=True)
class DailyForecast:
    lat: float
    lon: float
    timezone: str | None
    fetched_at_utc: str
    models: list[ModelDaily]


def _opt_float(v: object) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _opt_int(v: object) -> int | None:
    f = _opt_float(v)
    return int(f) if f is not None else None


def _round(v: float | None, places: int) -> float | None:
    return round(v, places) if v is not None else None


def _fetch_open_meteo_daily(lat: float, lon: float, model_key: str) -> dict | None:
    key = (lat, lon, model_key)
    hit = _DAILY_CACHE.get(key)
    if hit is not None:
        return hit
    params = {
        "latitude": f"{lat:.3f}",
        "longitude": f"{lon:.3f}",
        "daily": ",".join(_DAILY_FIELDS),
        "forecast_days": _DAILY_DAYS,
        "wind_speed_unit": "kn",
        "temperature_unit": "fahrenheit",
        "precipitation_unit": "inch",
        "timezone": "auto",
        "models": model_key,
    }
    url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    times = ((data or {}).get("daily") or {}).get("time") or []
    if not times:
        return None
    _DAILY_CACHE.set(key, data)
    return data


def _extract_daily(data: dict, wire_name: str) -> ModelDaily | None:
    daily = (data or {}).get("daily") or {}
    times = daily.get("time") or []
    if not times:
        return None
    days: list[DailyDay] = []
    codes = daily.get("weather_code") or []
    tmax = daily.get("temperature_2m_max") or []
    tmin = daily.get("temperature_2m_min") or []
    precip = daily.get("precipitation_sum") or []
    wind = daily.get("wind_speed_10m_max") or []
    gust = daily.get("wind_gusts_10m_max") or []
    direc = daily.get("wind_direction_10m_dominant") or []
    for i, date in enumerate(times[:_DAILY_DAYS]):
        if not isinstance(date, str) or not date:
            continue
        days.append(
            DailyDay(
                date=date,
                weather_code=_opt_int(codes[i] if i < len(codes) else None),
                temp_max_f=_round(_opt_float(tmax[i] if i < len(tmax) else None), 1),
                temp_min_f=_round(_opt_float(tmin[i] if i < len(tmin) else None), 1),
                precip_in=_round(_opt_float(precip[i] if i < len(precip) else None), 2),
                wind_max_kt=_round(_opt_float(wind[i] if i < len(wind) else None), 1),
                gust_max_kt=_round(_opt_float(gust[i] if i < len(gust) else None), 1),
                wind_dir_deg=_round(_opt_float(direc[i] if i < len(direc) else None), 0),
            )
        )
    if not days:
        return None
    return ModelDaily(model=wire_name, days=days)


def daily_forecast(lat: float, lon: float) -> DailyForecast:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lat_q = round(lat * 20) / 20
    lon_q = round(lon * 20) / 20
    payloads: list[tuple[str, dict]] = []
    with ThreadPoolExecutor(max_workers=len(MODELS)) as pool:
        futures = {
            pool.submit(_fetch_open_meteo_daily, lat_q, lon_q, key): wire
            for key, wire in MODELS
        }
        for fut, wire in futures.items():
            try:
                data = fut.result()
            except Exception:
                data = None
            if data is not None:
                payloads.append((wire, data))
    order = {wire: i for i, (_k, wire) in enumerate(MODELS)}
    payloads.sort(key=lambda item: order.get(item[0], 999))
    models: list[ModelDaily] = []
    tz: str | None = None
    for wire, data in payloads:
        if tz is None:
            raw_tz = data.get("timezone")
            if isinstance(raw_tz, str) and raw_tz:
                tz = raw_tz
        row = _extract_daily(data, wire)
        if row is not None:
            models.append(row)
    return DailyForecast(
        lat=lat, lon=lon, timezone=tz, fetched_at_utc=now_iso, models=models,
    )


@dataclass(slots=True, frozen=True)
class WindCoord:
    lat: float
    lon: float


@dataclass(slots=True, frozen=True)
class ModelWindFrame:
    hour: int
    valid_time_utc: str
    wind_kt: list[float | None]
    wind_dir_deg: list[float | None]


@dataclass(slots=True, frozen=True)
class ModelWindGrid:
    model: str
    step_deg: float
    cells: list[WindCoord]
    frames: list[ModelWindFrame]
    rate_limited: bool = False

    @property
    def valid_time_utc(self) -> str:
        return self.frames[0].valid_time_utc if self.frames else ""


_CHUNK_SIZE = 200
_RETRY_ATTEMPTS = 2
_RETRY_BACKOFF_S = 0.6
_FORECAST_HOURS: tuple[int, ...] = (0, 6, 12, 18, 24, 30, 36, 42, 48, 60, 72, 96, 120)
_MAX_MODEL_CELLS = 250
_LOCATION_BUDGET = 500
_LOCATION_WINDOW_S = 60.0
_location_events: deque[tuple[float, int]] = deque()
_location_lock = threading.Lock()
_GRID_DEADLINE_S = 28.0
_GRID_CACHE: TtlCache[tuple, ModelWindGrid] = TtlCache(ttl_s=180, maxsize=12)
_SHEAR_CACHE: TtlCache[tuple, ModelWindGrid] = TtlCache(ttl_s=180, maxsize=12)


class OpenMeteoRateLimited(Exception):
    """The free-tier minute window is full."""


def _try_reserve_locations(n: int) -> bool:
    if n <= 0:
        return True
    now = time.monotonic()
    with _location_lock:
        while _location_events and now - _location_events[0][0] >= _LOCATION_WINDOW_S:
            _location_events.popleft()
        spent = sum(count for _, count in _location_events)
        if spent + n > _LOCATION_BUDGET:
            return False
        _location_events.append((now, n))
        return True


def choose_model_step(
    west: float, south: float, east: float, north: float,
    preferred: float = 0.25,
) -> float:
    span_lat = max(north - south, 0.5)
    span_lon = max(east - west, 0.5)
    step = max(preferred, 0.25)
    while step < 2.0:
        nlat = int(span_lat / step) + 1
        nlon = int(span_lon / step) + 1
        if nlat * nlon <= _MAX_MODEL_CELLS:
            return round(step, 2)
        step = round(step + 0.25, 2)
    return 2.0


def _extract_bulk_frames(
    requested_coords: list[tuple[float, float]],
    items: list[dict],
    now: datetime,
) -> tuple[list[WindCoord], dict[int, tuple[list[float | None], list[float | None], str]]]:
    coords: list[WindCoord] = []
    frame_kts: dict[int, list[float | None]] = {h: [] for h in _FORECAST_HOURS}
    frame_dirs: dict[int, list[float | None]] = {h: [] for h in _FORECAST_HOURS}
    frame_vt: dict[int, str] = {h: "" for h in _FORECAST_HOURS}

    for i, req in enumerate(requested_coords):
        item = items[i] if i < len(items) else {}
        hourly = (item or {}).get("hourly") or {}
        times = hourly.get("time") or []
        speeds = hourly.get("wind_speed_10m") or []
        dirs = hourly.get("wind_direction_10m") or []
        if not any(s is not None for s in speeds):
            continue
        req_lat, req_lon = req
        coords.append(WindCoord(lat=round(float(req_lat), 3), lon=round(float(req_lon), 3)))

        base_idx = _nearest_hour_index(times, now) if times else None

        for h in _FORECAST_HOURS:
            kt: float = 0.0
            dir_deg_out: float | None = None
            if base_idx is not None and times:
                idx = base_idx + h
                if idx < len(times):
                    speed_ms = speeds[idx] if idx < len(speeds) else None
                    if speed_ms is not None:
                        kt = round(float(_mps_to_kt(float(speed_ms)) or 0.0), 1)
                        dir_raw = dirs[idx] if idx < len(dirs) else None
                        dir_deg_out = round(float(dir_raw), 1) if dir_raw is not None else None
                        if not frame_vt[h]:
                            t = times[idx]
                            frame_vt[h] = t if t.endswith("Z") else (t + "Z")
            frame_kts[h].append(kt)
            frame_dirs[h].append(dir_deg_out)

    frames_per_hour = {
        h: (frame_kts[h], frame_dirs[h], frame_vt[h]) for h in _FORECAST_HOURS
    }
    return coords, frames_per_hour


_BULK_CACHE_MAX = 48
_bulk_cache: OrderedDict[tuple[str, str, str, str], tuple[dict, ...]] = OrderedDict()

_SURFACE_HOURLY = "wind_speed_10m,wind_direction_10m"
_SHEAR_HOURLY = (
    "wind_speed_850hPa,wind_direction_850hPa,"
    "wind_speed_200hPa,wind_direction_200hPa"
)
_SURFACE_FIELDS = ("wind_speed_10m",)
_SHEAR_FIELDS = ("wind_speed_850hPa", "wind_speed_200hPa")


def deep_layer_shear(
    kt_850: float, dir_850: float, kt_200: float, dir_200: float,
) -> tuple[float, float | None]:
    """850-200 hPa shear as (magnitude kt, meteorological FROM degrees)."""
    def uv(kt: float, deg: float) -> tuple[float, float]:
        r = math.radians(deg)
        return -kt * math.sin(r), -kt * math.cos(r)

    u850, v850 = uv(kt_850, dir_850)
    u200, v200 = uv(kt_200, dir_200)
    us, vs = u200 - u850, v200 - v850
    mag = math.hypot(us, vs)
    if mag < 0.5:
        return round(mag, 1), None
    to_deg = math.degrees(math.atan2(us, vs))
    return round(mag, 1), round((to_deg + 180.0) % 360.0, 1)


def _chunk_has_real_wind(
    items: tuple[dict, ...],
    fields: tuple[str, ...] = _SURFACE_FIELDS,
) -> bool:
    for item in items:
        hourly = (item or {}).get("hourly") or {}
        if all(
            any(speed is not None for speed in (hourly.get(field) or []))
            for field in fields
        ):
            return True
    return False


def _fetch_bulk_chunk(
    lat_str: str, lon_str: str, model_key: str, *,
    refresh: bool = False,
    hourly: str = _SURFACE_HOURLY,
    fields: tuple[str, ...] = _SURFACE_FIELDS,
) -> tuple[dict, ...]:
    key = (lat_str, lon_str, model_key, hourly)
    if not refresh:
        hit = _bulk_cache.get(key)
        if hit is not None:
            _bulk_cache.move_to_end(key)
            return hit

    params = {
        "latitude": lat_str,
        "longitude": lon_str,
        "hourly": hourly,
        "wind_speed_unit": "ms",
        "timezone": "UTC",
        "forecast_days": 6,
        "models": model_key,
    }
    url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    items: tuple[dict, ...] = ()
    for attempt in range(_RETRY_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            payload = data if isinstance(data, list) else [data]
            items = tuple(payload)
            break
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 429:
                raise OpenMeteoRateLimited() from e
            if 500 <= e.code < 600 and attempt < _RETRY_ATTEMPTS:
                time.sleep(_RETRY_BACKOFF_S * (2 ** attempt))
                continue
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
            if attempt < _RETRY_ATTEMPTS:
                time.sleep(_RETRY_BACKOFF_S * (2 ** attempt))
                continue
            break
        except Exception:
            break

    if items and _chunk_has_real_wind(items, fields):
        _bulk_cache[key] = items
        while len(_bulk_cache) > _BULK_CACHE_MAX:
            _bulk_cache.popitem(last=False)
    return items


def _extract_shear_frames(
    requested_coords: list[tuple[float, float]],
    items: list[dict],
    now: datetime,
) -> tuple[list[WindCoord], dict[int, tuple[list[float | None], list[float | None], str]]]:
    coords: list[WindCoord] = []
    frame_kts: dict[int, list[float | None]] = {h: [] for h in _FORECAST_HOURS}
    frame_dirs: dict[int, list[float | None]] = {h: [] for h in _FORECAST_HOURS}
    frame_vt: dict[int, str] = {h: "" for h in _FORECAST_HOURS}

    for i, req in enumerate(requested_coords):
        item = items[i] if i < len(items) else {}
        hourly = (item or {}).get("hourly") or {}
        times = hourly.get("time") or []
        s850 = hourly.get("wind_speed_850hPa") or []
        d850 = hourly.get("wind_direction_850hPa") or []
        s200 = hourly.get("wind_speed_200hPa") or []
        d200 = hourly.get("wind_direction_200hPa") or []
        base_idx = _nearest_hour_index(times, now) if times else None
        if base_idx is None:
            continue
        samples: list[tuple[int, tuple[float, float | None] | None, str]] = []
        any_real = False
        for h in _FORECAST_HOURS:
            idx = base_idx + h
            shear: tuple[float, float | None] | None = None
            vt = ""
            if idx < len(times):
                sp850 = s850[idx] if idx < len(s850) else None
                sp200 = s200[idx] if idx < len(s200) else None
                di850 = d850[idx] if idx < len(d850) else None
                di200 = d200[idx] if idx < len(d200) else None
                if (
                    sp850 is not None and sp200 is not None
                    and di850 is not None and di200 is not None
                ):
                    shear = deep_layer_shear(
                        float(_mps_to_kt(float(sp850)) or 0.0),
                        float(di850),
                        float(_mps_to_kt(float(sp200)) or 0.0),
                        float(di200),
                    )
                    t = times[idx]
                    vt = t if str(t).endswith("Z") else (str(t) + "Z")
                    any_real = True
            samples.append((h, shear, vt))
        if not any_real:
            continue
        coords.append(WindCoord(lat=round(float(req[0]), 3), lon=round(float(req[1]), 3)))
        for h, shear, vt in samples:
            if shear is None:
                frame_kts[h].append(None)
                frame_dirs[h].append(None)
            else:
                frame_kts[h].append(shear[0])
                frame_dirs[h].append(shear[1])
            if vt and not frame_vt[h]:
                frame_vt[h] = vt
    return coords, {
        h: (frame_kts[h], frame_dirs[h], frame_vt[h]) for h in _FORECAST_HOURS
    }


def _assemble_model_grid(
    west: float, south: float, east: float, north: float,
    model_wire: str, *,
    hourly: str,
    fields: tuple[str, ...],
    extract,
    cache: TtlCache[tuple, ModelWindGrid],
    step_deg: float | None = None,
    refresh: bool = False,
) -> ModelWindGrid:
    model_key = next((k for (k, wire) in MODELS if wire == model_wire), None)
    if model_key is None:
        raise ValueError(f"unknown model wire name: {model_wire!r}")

    step_deg = choose_model_step(
        west, south, east, north, preferred=step_deg if step_deg else 0.25,
    )
    cache_key = (
        round(west, 2), round(south, 2), round(east, 2), round(north, 2),
        model_wire, step_deg,
    )
    if not refresh:
        hit = cache.get(cache_key)
        if hit is not None:
            return hit

    coords: list[tuple[float, float]] = []
    lat = south
    while lat <= north + 1e-9:
        lon = west
        while lon <= east + 1e-9:
            coords.append((round(lat, 3), round(lon, 3)))
            lon += step_deg
        lat += step_deg

    if not coords:
        return ModelWindGrid(model=model_wire, step_deg=step_deg, cells=[], frames=[])
    if not _try_reserve_locations(len(coords)):
        return ModelWindGrid(
            model=model_wire, step_deg=step_deg, cells=[], frames=[], rate_limited=True,
        )

    now = datetime.now(timezone.utc)
    chunks = [coords[i : i + _CHUNK_SIZE] for i in range(0, len(coords), _CHUNK_SIZE)]

    all_coords: list[WindCoord] = []
    all_kts: dict[int, list[float | None]] = {h: [] for h in _FORECAST_HOURS}
    all_dirs: dict[int, list[float | None]] = {h: [] for h in _FORECAST_HOURS}
    frame_valid_times: dict[int, str] = {h: "" for h in _FORECAST_HOURS}

    pool = ThreadPoolExecutor(max_workers=min(2, len(chunks)))
    fut_to_chunk: dict = {}
    rate_limited = False
    try:
        for ch in chunks:
            lat_str = ",".join(f"{c[0]:.3f}" for c in ch)
            lon_str = ",".join(f"{c[1]:.3f}" for c in ch)
            fut = pool.submit(
                _fetch_bulk_chunk, lat_str, lon_str, model_key,
                refresh=refresh, hourly=hourly, fields=fields,
            )
            fut_to_chunk[fut] = ch
        done, _pending = wait(set(fut_to_chunk), timeout=_GRID_DEADLINE_S)
        for fut in done:
            ch = fut_to_chunk[fut]
            try:
                items = fut.result()
            except OpenMeteoRateLimited:
                rate_limited = True
                items = ()
            except Exception:
                items = ()
            if not items or not _chunk_has_real_wind(tuple(items), fields):
                continue
            chunk_coords, chunk_frames = extract(ch, list(items), now)
            all_coords.extend(chunk_coords)
            for h in _FORECAST_HOURS:
                kts, dirs, vt = chunk_frames.get(h, ([], [], ""))
                all_kts[h].extend(kts)
                all_dirs[h].extend(dirs)
                if vt and not frame_valid_times[h]:
                    frame_valid_times[h] = vt
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    frames: list[ModelWindFrame] = []
    for h in _FORECAST_HOURS:
        vt = frame_valid_times[h]
        if not vt:
            continue
        frames.append(
            ModelWindFrame(
                hour=h,
                valid_time_utc=vt,
                wind_kt=all_kts[h],
                wind_dir_deg=all_dirs[h],
            )
        )

    has_wind = any(
        kt is not None and kt > 0 for frame in frames for kt in frame.wind_kt
    )
    grid = ModelWindGrid(
        model=model_wire,
        step_deg=step_deg,
        cells=all_coords,
        frames=frames,
        rate_limited=rate_limited and not has_wind,
    )
    if has_wind:
        cache.set(cache_key, grid)
    return grid


def fetch_model_wind_grid(
    west: float, south: float, east: float, north: float,
    model_wire: str, *, step_deg: float | None = None, refresh: bool = False,
) -> ModelWindGrid:
    return _assemble_model_grid(
        west, south, east, north, model_wire,
        hourly=_SURFACE_HOURLY, fields=_SURFACE_FIELDS,
        extract=_extract_bulk_frames, cache=_GRID_CACHE,
        step_deg=step_deg, refresh=refresh,
    )


def fetch_model_shear_grid(
    west: float, south: float, east: float, north: float,
    model_wire: str, *, step_deg: float | None = None, refresh: bool = False,
) -> ModelWindGrid:
    return _assemble_model_grid(
        west, south, east, north, model_wire,
        hourly=_SHEAR_HOURLY, fields=_SHEAR_FIELDS,
        extract=_extract_shear_frames, cache=_SHEAR_CACHE,
        step_deg=step_deg, refresh=refresh,
    )


_ONE_MIN_FROM_10M = 1.11
_OUTER_CAP_CACHE: TtlCache[tuple, list] = TtlCache(ttl_s=20 * 60, maxsize=4)
_OUTER_CAP_MAX_CELLS = 80
_OUTER_CAP_STEP = 1.2
_OUTER_CAP_PAD = 1.2
_OUTER_CAP_CORRIDOR = 1.6


def outer_cap_sample_points(
    track_points: list[tuple[float, float]],
    *,
    step: float = _OUTER_CAP_STEP,
    pad: float = _OUTER_CAP_PAD,
    corridor: float = _OUTER_CAP_CORRIDOR,
    limit: int = _OUTER_CAP_MAX_CELLS,
) -> list[tuple[float, float]]:
    """1.2° cells along the track, including the northern and inland end.

    Cells farther than ``corridor`` degrees from the track are dropped. If the
    corridor is still longer than ``limit``, points are taken at even spacing
    along the track so a south-to-north slice cannot discard landfall.
    """
    if not track_points:
        return []
    lats = [p[0] for p in track_points]
    lons = [p[1] for p in track_points]
    lat0 = math.floor(min(lats) - pad)
    lat1 = math.ceil(max(lats) + pad)
    lon0 = math.floor(min(lons) - pad)
    lon1 = math.ceil(max(lons) + pad)
    corridor2 = corridor * corridor
    along: list[tuple[int, float, float]] = []
    lat = lat0
    while lat <= lat1 + 0.01:
        lon = lon0
        while lon <= lon1 + 0.01:
            best_i = 0
            best_d = 1e18
            for i, (tlat, tlon) in enumerate(track_points):
                d = (lat - tlat) ** 2 + (lon - tlon) ** 2
                if d < best_d:
                    best_d = d
                    best_i = i
            if best_d <= corridor2:
                along.append((best_i, round(lat, 2), round(lon, 2)))
            lon += step
        lat += step
    along.sort(key=lambda item: (item[0], item[1], item[2]))
    cells = [(la, lo) for _i, la, lo in along]
    if len(cells) <= limit:
        return cells
    if limit <= 1:
        return [cells[len(cells) // 2]]
    picked: list[tuple[float, float]] = []
    seen: set[int] = set()
    for i in range(limit):
        idx = round(i * (len(cells) - 1) / (limit - 1))
        if idx in seen:
            continue
        seen.add(idx)
        picked.append(cells[idx])
    return picked


def outer_wind_cap(track_points: list[tuple[float, float]]):
    """Max of GFS and ECMWF 1-minute wind over the next 3 days.

    Sampled on a 1.2 deg corridor around the forecast track, including
    landfall and inland points. Used only to cap the outer parametric wind
    field (outside the hurricane core). Returns a ``(lat, lon) -> kt``
    lookup, or None if neither model answers.
    """
    if len(track_points) < 1:
        return None
    grid = outer_cap_sample_points(track_points)
    if not grid:
        return None
    key = tuple(grid)
    cached = _OUTER_CAP_CACHE.get(key)
    if cached is None:
        cached = _fetch_outer_cap(grid)
        if cached:
            _OUTER_CAP_CACHE.set(key, cached)
    if not cached:
        return None

    def _at(lat_q: float, lon_q: float) -> float | None:
        num = 0.0
        den = 0.0
        for glat, glon, kt in cached:
            dlat = lat_q - glat
            dlon = lon_q - glon
            dist2 = dlat * dlat + dlon * dlon
            if dist2 > 0.85 * 0.85:
                continue
            w = 1.0 / max(dist2, 0.04)
            num += w * kt
            den += w
        if den <= 0:
            return None
        return num / den

    return _at


def _fetch_outer_cap(grid: list[tuple[float, float]]) -> list[tuple[float, float, float]]:
    lats = ",".join(f"{lat:.2f}" for lat, _lon in grid)
    lons = ",".join(f"{lon:.2f}" for _lat, lon in grid)
    peaks: list[list[float]] = [[0.0, 0.0] for _ in grid]

    def _one(model_key: str, slot: int) -> None:
        params = {
            "latitude": lats,
            "longitude": lons,
            "hourly": "wind_speed_10m",
            "wind_speed_unit": "kn",
            "timezone": "UTC",
            "forecast_days": 3,
            "models": model_key,
        }
        url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return
        rows = data if isinstance(data, list) else [data]
        for i, row in enumerate(rows):
            if i >= len(peaks):
                break
            speeds = ((row or {}).get("hourly") or {}).get("wind_speed_10m") or []
            vals = [float(v) for v in speeds if v is not None]
            if vals:
                peaks[i][slot] = max(vals) * _ONE_MIN_FROM_10M

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_one, "gfs_seamless", 0)
        f2 = pool.submit(_one, "ecmwf_ifs025", 1)
        f1.result()
        f2.result()
    out: list[tuple[float, float, float]] = []
    for (lat, lon), (gfs_kt, ecm_kt) in zip(grid, peaks):
        kt = max(gfs_kt, ecm_kt)
        if kt > 0:
            out.append((lat, lon, kt))
    return out


__all__ = [
    "DailyDay",
    "DailyForecast",
    "ModelDaily",
    "ModelForecast",
    "ModelWindFrame",
    "ModelWindGrid",
    "OpenMeteoRateLimited",
    "PointForecast",
    "WindCoord",
    "choose_model_step",
    "daily_forecast",
    "deep_layer_shear",
    "fetch_model_shear_grid",
    "fetch_model_wind_grid",
    "outer_cap_sample_points",
    "outer_wind_cap",
    "point_forecast",
]
