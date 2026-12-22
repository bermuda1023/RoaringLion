"""Render 2 GB RAM (1400 MB process cap) memory-budget verification for RoaringLion + embedded Exposure Eclipse."""

from __future__ import annotations

import json
import subprocess
import sys

_PROBE_SCRIPT = """
import gc, json, resource, sys
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

r_port = client.get("/api/exposure/portfolio", params={"statuses": "ALL"})
assert r_port.status_code == 200
_port = r_port.json()
assert _port["statusScope"] == "active"
assert _port["programmeCount"] > 0
assert _port["programmeCount"] == sum(
    count for status, count in _port["statusCounts"].items() if status not in {"EXPIRED", "DECLINED", "NTU"}
)

r_ind = client.get("/api/exposure/industry", params={"segment": "BUNDLED"})
assert r_ind.status_code == 200
assert r_ind.json()["countyCount"] >= 1000

r_hurr = client.get("/api/exposure/overlays/hurricanes", params={"minCategory": 1})
assert r_hurr.status_code == 200
assert r_hurr.json()["count"] >= 10

for hazard in ("tornado", "hail", "wildfire"):
    r_haz = client.get(f"/api/exposure/overlays/hazards/{hazard}")
    assert r_haz.status_code == 200
    assert len(r_haz.json()["grid"]) > 100

# Exercise live weather endpoints under provider-down conditions (must return
# empty layers cleanly without raising or spiking RSS)
from unittest.mock import patch
with patch("urllib.request.urlopen", side_effect=OSError("offline")):
    for path, params in (
        ("/api/live/wind-model-grid", {"bbox": "-98,18,-72,36", "model": "gfs"}),
        ("/api/live/wind-shear-grid", {"bbox": "-98,18,-72,36", "model": "ecmwf"}),
        ("/api/live/buoys", {"bbox": "-98,18,-72,36"}),
        ("/api/live/sst", {"bbox": "-98,18,-72,36"}),
        ("/api/live/gtwo", {"basin": "atl"}),
        ("/api/live/jma-typhoons", {"refresh": "true"}),
        ("/api/live/storms/AL142024/models", {}),
        ("/api/live/flood/inundation", {"bbox": "-95.8,29.3,-94.8,30.1"}),
    ):
        r_live = client.get(path, params=params)
        assert r_live.status_code == 200, f"{path} failed: {r_live.status_code}"

r_impact = client.post(
    "/api/exposure/hurricanes/impact",
    json={"stormId": "AL092022", "scope": "portfolio", "statuses": ["ALL"]},
)
assert r_impact.status_code == 200
assert r_impact.json()["summary"]["countiesImpacted"] > 5

r_stress = client.post(
    "/api/exposure/portfolio/stress-test",
    json={"statuses": ["ALL"], "eventKind": "HURRICANE", "stormId": "AL122005"},
)
assert r_stress.status_code == 200

r_push = client.post(
    "/api/exposure/push-through-layers",
    json={
        "programmeId": "prog-farmers-us-27",
        "mode": "PRESET",
        "presetId": "preset-ian-2022",
        "exposedFraction": 0.45,
    },
)
assert r_push.status_code == 200

gc.collect()
raw_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
peak_mb = raw_peak / (1024 * 1024) if sys.platform == "darwin" else raw_peak / 1024.0
steady_mb = peak_mb
status_path = Path("/proc/self/status")
if status_path.exists():
    for line in status_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                steady_mb = int(parts[1]) / 1024.0
print(json.dumps({"peakMb": round(peak_mb, 2), "steadyMb": round(steady_mb, 2)}))
"""


def test_peak_rss_stays_within_2gb_render_budget():
    """Measure isolated backend worker RSS across Exposure Eclipse endpoints under Render's 2 GB RAM / 1400 MB process cap."""
    import gc

    gc.collect()
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
        start_new_session=True,
    )
    assert proc.returncode == 0, proc.stderr[-2000:] or proc.stdout[-2000:]
    metrics = json.loads(proc.stdout.strip().splitlines()[-1])
    peak_mb = float(metrics["peakMb"])
    steady_mb = float(metrics["steadyMb"])
    assert peak_mb < 1400.0, f"Peak RSS {peak_mb:.1f} MB exceeded 1400 MB Render budget"
    assert steady_mb < 1050.0, f"Steady RSS {steady_mb:.1f} MB exceeded 1050 MB Render budget"
