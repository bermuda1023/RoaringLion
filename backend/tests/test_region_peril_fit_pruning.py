"""Regression test: saving parent-peril Experience Mix weights prunes stale Region-Peril rows
so Deal Analytics immediately updates instead of being shadowed by leftover hyphenated fits.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import LayerPerilElFitRecord
from app.main import app
from app.services.deal_analytics_cache import clear_deal_analytics_cache

client = TestClient(app)


def test_parent_peril_save_prunes_stale_region_peril_rows_and_updates_deal_analytics():
    clear_deal_analytics_cache()
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "RP Prune Mutual",
            "programmeName": "RP Prune Wind XL",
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
        el_rows = client.get(f"/api/programmes/{pid}/layer-peril-el").json()
        layer_row = next(r for r in el_rows if r["layerId"] == layer_id)
        adj_ws = float(layer_row.get("byPeril", {}).get("WS", layer_row.get("totalCatEl100M", 0.0)))

        # 1. Seed a stale Region-Peril override (`AU-QLD-WS` at 100% Adjusted) alongside parent `WS`
        seed_res = client.put(
            f"/api/programmes/{pid}/peril-el-fits",
            json={
                "fits": [
                    {
                        "layerId": layer_id,
                        "peril": "WS",
                        "unadjustedEl100M": adj_ws,
                        "catModelEl100M": adj_ws,
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 1.0,
                        "histBurnWeight": 0.0,
                        "paretoWeight": 0.0,
                    },
                    {
                        "layerId": layer_id,
                        "peril": "AU-QLD-WS",
                        "unadjustedEl100M": 0.05,
                        "catModelEl100M": 0.05,
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 1.0,
                        "histBurnWeight": 0.0,
                        "paretoWeight": 0.0,
                    },
                ]
            },
        )
        assert seed_res.status_code == 200, seed_res.text

        base_da = client.get(f"/api/programmes/{pid}/deal-analytics").json()
        base_el_full = float(base_da["views"]["ADJUSTED"]["programmeFull"]["expectedLoss"])

        # 2. Switch back to parent `WS` with a +$1.50m shift (omitting `AU-QLD-WS`)
        shifted_el = round(adj_ws + 1.5, 4)
        update_res = client.put(
            f"/api/programmes/{pid}/peril-el-fits",
            json={
                "fits": [
                    {
                        "layerId": layer_id,
                        "peril": "WS",
                        "unadjustedEl100M": adj_ws,
                        "catModelEl100M": adj_ws,
                        "histBurnEl100M": shifted_el,
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 0.0,
                        "histBurnWeight": 1.0,
                        "paretoWeight": 0.0,
                    }
                ]
            },
        )
        assert update_res.status_code == 200, update_res.text
        saved_perils = [f["peril"] for f in update_res.json()]
        assert "AU-QLD-WS" not in saved_perils
        assert "WS" in saved_perils

        # 3. Deal Analytics must immediately reflect the +$1.50m shift on 100% basis
        updated_da = client.get(f"/api/programmes/{pid}/deal-analytics").json()
        updated_el_full = float(updated_da["views"]["ADJUSTED"]["programmeFull"]["expectedLoss"])
        assert updated_el_full == pytest.approx(base_el_full + 1.5, abs=0.05)
    finally:
        clear_deal_analytics_cache()
        with get_session() as db:
            db.query(LayerPerilElFitRecord).filter(LayerPerilElFitRecord.programme_id == pid).delete()
            db.commit()
        client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
