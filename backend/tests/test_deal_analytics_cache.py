"""Unit tests for the bounded Deal Analytics LRU cache and exact Experience Mix scalar re-projection."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import LayerPerilElFitRecord
from app.main import app
from app.services.deal_analytics_cache import (
    MAX_ENTRIES,
    clear_deal_analytics_cache,
    deal_analytics_cache_stats,
)

client = TestClient(app)


def test_deal_analytics_cache_reprojects_experience_mix_with_exact_parity():
    clear_deal_analytics_cache()
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Cache Parity Mutual",
            "programmeName": "Cache Parity Wind XL",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "UW",
            "broker": "Broker A",
            "status": "QUOTED",
            "structure": "OCC_XL",
            "limit": 40.0,
            "attachment": 60.0,
            "depositPremium": 10.0,
            "signedLine": 0.5,
            "writtenLine": 0.5,
            "simSetId": "sim-synth-cat-v1-100k",
            "perils": ["WS"],
            "regionPerils": ["US-FL-WS"],
        },
    )
    assert created.status_code == 200, created.text
    prog = created.json()
    pid = prog["programmeId"]
    layer_node = next(
        n for n in prog["graph"]["nodes"] if n["nodeType"] in {"OCC_XL", "AGG_XL", "QUOTA_SHARE"}
    )
    layer_id = layer_node["nodeId"]

    try:
        # 1. Cold compute populates the bounded LRU cache
        r1 = client.get(f"/api/programmes/{pid}/deal-analytics")
        assert r1.status_code == 200, r1.text
        stats = deal_analytics_cache_stats()
        assert 1 <= stats["entries"] <= MAX_ENTRIES

        # 2. Save a custom Experience Mix (shift EL by +$1.20m on 100% basis via historical burn)
        el_rows = client.get(f"/api/programmes/{pid}/layer-peril-el").json()
        layer_row = next(r for r in el_rows if r["layerId"] == layer_id)
        adj_ws = float(layer_row.get("byPeril", {}).get("WS", layer_row.get("totalCatEl100M", 0.0)))
        burn_ws = round(adj_ws + 1.2, 4)

        put_res = client.put(
            f"/api/programmes/{pid}/peril-el-fits",
            json={
                "fits": [
                    {
                        "layerId": layer_id,
                        "peril": "WS",
                        "unadjustedEl100M": adj_ws,
                        "catModelEl100M": adj_ws,
                        "histBurnEl100M": burn_ws,
                        "paretoEl100M": None,
                        "paretoModel": None,
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 0.0,
                        "histBurnWeight": 1.0,
                        "paretoWeight": 0.0,
                    }
                ]
            },
        )
        assert put_res.status_code == 200, put_res.text

        # 3. Cached re-projection path (must NOT require full rebuild)
        reprojected = client.get(f"/api/programmes/{pid}/deal-analytics")
        assert reprojected.status_code == 200, reprojected.text
        reproj_body = reprojected.json()

        # 4. Clear cache and run full build_deal_analytics from scratch to verify exact parity
        clear_deal_analytics_cache()
        fresh = client.get(f"/api/programmes/{pid}/deal-analytics")
        assert fresh.status_code == 200, fresh.text
        fresh_body = fresh.json()

        for view_key in ("UNADJUSTED", "ADJUSTED"):
            for pack_key in ("programmeFull", "programmeLine"):
                rp = reproj_body["views"][view_key][pack_key]
                fp = fresh_body["views"][view_key][pack_key]
                assert rp["expectedLoss"] == pytest.approx(fp["expectedLoss"], abs=1e-3)
                assert rp["expectedRip"] == pytest.approx(fp["expectedRip"], abs=1e-3)
                assert rp["expectedProfit"] == pytest.approx(fp["expectedProfit"], abs=1e-3)

        for horizon_key in ("current", "planned"):
            for case_key in ("grossFull", "grossLine", "netFull", "netLine"):
                rc = reproj_body["views"]["ADJUSTED"][horizon_key][case_key]
                fc = fresh_body["views"]["ADJUSTED"][horizon_key][case_key]
                assert rc["withProfit"] == pytest.approx(fc["withProfit"], abs=1e-3)
                assert rc["deltaProfit"] == pytest.approx(fc["deltaProfit"], abs=1e-3)
                assert rc["withBook"]["expectedLoss"] == pytest.approx(fc["withBook"]["expectedLoss"], abs=1e-3)
                assert rc["portfolioRoc"]["withExpectedProfit"] == pytest.approx(
                    fc["portfolioRoc"]["withExpectedProfit"], abs=1e-3
                )
    finally:
        clear_deal_analytics_cache()
        with get_session() as db:
            db.query(LayerPerilElFitRecord).filter(LayerPerilElFitRecord.programme_id == pid).delete()
            db.commit()
        client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
