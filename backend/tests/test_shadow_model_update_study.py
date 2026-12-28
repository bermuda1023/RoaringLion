"""Tests for Core 5 Peril taxonomy (Winterstorm WT added, Cyber CY removed)
and Non-Destructive Shadow Model-Update Campaigns -> What-If Portfolio Branches
-> Portfolio Returns Compare.
"""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import CatModelRunRecord, PortfolioBranchRecord, SimSetRecord
from app.engine.sim_generator import REGION_PERILS, rp_keys_for
from app.main import SIM_STORE, app
from app.models.enums import PerilCode

client = TestClient(app)


@pytest.fixture(autouse=True)
def _cleanup_shadow_study_records():
    with get_session() as db:
        before_branches = {b.branch_id for b in db.query(PortfolioBranchRecord).all()}
        before_jobs = {j.job_id for j in db.query(CatModelRunRecord).all()}
        before_sims = {s.sim_set_id for s in db.query(SimSetRecord).all()}
    yield
    with get_session() as db:
        for b in db.query(PortfolioBranchRecord).all():
            if b.branch_id not in before_branches:
                db.delete(b)
        for j in db.query(CatModelRunRecord).all():
            if j.job_id not in before_jobs:
                db.delete(j)
        for s in db.query(SimSetRecord).all():
            if s.sim_set_id not in before_sims:
                db.delete(s)
        db.commit()


def test_winterstorm_wt_threaded_and_cyber_cy_removed():
    peril_values = {p.value for p in PerilCode}
    assert {"WS", "EQ", "CS", "WF", "WT"}.issubset(peril_values)
    assert "CY" not in peril_values

    assert "US-NE-WT" in REGION_PERILS
    assert "GL-CY-CY" not in REGION_PERILS
    assert len(REGION_PERILS) == 13

    contracts = client.get("/api/contracts").json()
    wt_deals = [c for c in contracts if "WT" in (c.get("perils") or [])]
    assert len(wt_deals) >= 2
    for c in contracts:
        assert "CY" not in (c.get("perils") or [])
        assert "GL-CY-CY" not in (c.get("regionPerils") or [])


def test_shadow_model_update_study_saves_what_if_branch_without_mutating_bound_book():
    # Snapshot official bound contracts and user-visible SimSet catalog before the study
    before_contracts = {c["programmeId"]: c for c in client.get("/api/contracts").json()}
    bound_before = {
        pid: (c.get("simSetId"), c.get("version"), c.get("exposureEclipseProgrammeId"))
        for pid, c in before_contracts.items()
        if c.get("status") in ("BOUND", "BOUND_FOR_OPS")
    }
    assert len(bound_before) > 0

    sim_ids_before = {s["simSetId"] for s in client.get("/api/sim-sets").json()}
    farmers_recipe_before = client.get("/api/programmes/prog-farmers-us-27/model-recipe").json()

    # Launch a non-destructive AIR/ALL WS -> v13.0 model update impact study
    reval_resp = client.post(
        "/api/cat-models/book-revaluation",
        json={
            "vendor": "ALL",
            "targetPeril": "WS",
            "toVersion": "v13.0",
            "scope": "BOUND_ONLY",
            "studyName": "WS v13.0 Shadow Impact Study",
            "launchShadowJobs": True,
            "saveAsBranch": True,
        },
    )
    assert reval_resp.status_code == 200, reval_resp.text
    study = reval_resp.json()

    assert study["affectedDealsCount"] > 0
    assert study["jobsLaunched"] == study["affectedDealsCount"]
    assert study["branchId"]
    assert study["branchName"] == "WS v13.0 Shadow Impact Study"
    assert abs(study["deltaPortfolioElM"]) > 0.01

    # 1. Official bound contracts, recipe versions, and /api/sim-sets must remain 100% untouched
    after_contracts = {c["programmeId"]: c for c in client.get("/api/contracts").json()}
    bound_after = {
        pid: (c.get("simSetId"), c.get("version"), c.get("exposureEclipseProgrammeId"))
        for pid, c in after_contracts.items()
        if c.get("status") in ("BOUND", "BOUND_FOR_OPS")
    }
    assert bound_after == bound_before

    sim_ids_after = {s["simSetId"] for s in client.get("/api/sim-sets").json()}
    assert sim_ids_after == sim_ids_before
    assert not any(sid.startswith("sim-shadow-") for sid in sim_ids_after)

    farmers_recipe_after = client.get("/api/programmes/prog-farmers-us-27/model-recipe").json()
    assert farmers_recipe_after["recipeVersion"] == farmers_recipe_before["recipeVersion"]
    assert farmers_recipe_after["contentHash"] == farmers_recipe_before["contentHash"]

    # 2. Shadow jobs appear in Live Cat Model Jobs Monitor with isShadow=True and SHADOW badge
    all_jobs = client.get("/api/model-runs").json()
    campaign_jobs = [j for j in all_jobs if j.get("campaignId") == study["campaignId"]]
    assert len(campaign_jobs) == study["jobsLaunched"]
    for j in campaign_jobs:
        assert j["isShadow"] is True
        assert str(j.get("simSetId") or "").startswith("sim-shadow-job-")
        assert any("SHADOW" in pill for pill in (j.get("settingsSummary") or []))

    # 3. Verify peril splicing on persisted shadow composite YELT: WS scaled, non-WS bit-for-bit identical
    sample_row = next(d for d in study["deals"] if d.get("shadowSimSetId"))
    shadow_yelt = SIM_STORE.get_yelt(sample_row["shadowSimSetId"])
    orig_sid = before_contracts[sample_row["programmeId"]].get("simSetId") or "sim-synth-cat-v1-100k"
    orig_yelt = SIM_STORE.get_book_yelt(orig_sid, fallback_master_id="sim-synth-cat-v1-100k")
    rp_keys = rp_keys_for(shadow_yelt)
    non_ws_indices = [idx for idx, key in enumerate(rp_keys) if not key.endswith("-WS")]
    non_ws_mask = np.isin(shadow_yelt.rp_ids, non_ws_indices)
    ws_mask = ~non_ws_mask
    assert np.array_equal(shadow_yelt.losses[non_ws_mask], orig_yelt.losses[non_ws_mask])
    if np.any(ws_mask):
        assert not np.allclose(shadow_yelt.losses[ws_mask], orig_yelt.losses[ws_mask])

    # 4. Saved What-If Branch is exposed in /api/portfolio/compare/options & executable in /api/portfolio/compare
    opts = client.get("/api/portfolio/compare/options").json()
    branch_ids = {b["branchId"] for b in opts.get("branches", [])}
    assert study["branchId"] in branch_ids

    preset_id = f"study-{study['branchId']}"
    study_preset = next((p for p in opts["presets"] if p["id"] == preset_id), None)
    assert study_preset is not None
    assert study_preset["portfolioB"]["branchId"] == study["branchId"]

    cmp_resp = client.post(
        "/api/portfolio/compare",
        json={
            "portfolioA": study_preset["portfolioA"],
            "portfolioB": study_preset["portfolioB"],
        },
    )
    assert cmp_resp.status_code == 200, cmp_resp.text
    cmp_body = cmp_resp.json()
    assert cmp_body["programmeCountA"] == cmp_body["programmeCountB"]
    assert cmp_body["programmeCountA"] > 0

    # Portfolio B uses updated WS losses while keeping net premium identical (no re-pricing of historical deals)
    assert abs(cmp_body["delta"]["deltaNetPremiumM"]) < 1e-4
    assert abs(cmp_body["delta"]["deltaExpectedLossM"]) > 0.01
    ws_peril_delta = next(r for r in cmp_body["perilDeltas"] if r["key"] == "WS")
    assert abs(ws_peril_delta["deltaAal"]) > 0.01


def test_shadow_model_update_study_cleans_up_shadow_rows_if_branch_save_fails(monkeypatch):
    from app.services.branching import BranchService

    with get_session() as db:
        sims_before = db.query(SimSetRecord).filter(SimSetRecord.sim_set_id.like("sim-shadow-%")).count()
        jobs_before = db.query(CatModelRunRecord).count()
        branches_before = db.query(PortfolioBranchRecord).count()

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated branch persistence failure")

    monkeypatch.setattr(BranchService, "create_branch", _boom)

    with pytest.raises(RuntimeError, match="simulated branch persistence failure"):
        client.post(
            "/api/cat-models/book-revaluation",
            json={
                "vendor": "ALL",
                "targetPeril": "WS",
                "toVersion": "v13.0",
                "scope": "BOUND_ONLY",
                "studyName": "Rollback Atomicity Test",
                "launchShadowJobs": True,
                "saveAsBranch": True,
            },
        )

    with get_session() as db:
        assert db.query(SimSetRecord).filter(SimSetRecord.sim_set_id.like("sim-shadow-%")).count() == sims_before
        assert db.query(CatModelRunRecord).count() == jobs_before
        assert db.query(PortfolioBranchRecord).count() == branches_before


def test_existing_database_with_legacy_cy_peril_migrates_cleanly_on_startup():
    import json
    from app.db.models import ContractRecord
    from app.main import CONTRACT_STORE, _sync_memory_aliases

    with get_session() as db:
        rec22 = db.get(ContractRecord, "prog-syn-022")
        rec38 = db.get(ContractRecord, "prog-syn-038")
        assert rec22 is not None and rec38 is not None
        # Simulate pre-0ff58d2 persisted database rows containing retired 'CY' and 'GL-CY-CY'
        rec22.cedent_name = "CyberShield Syndicate"
        rec22.programme_name = "Global Cyber Agg Stop-Loss"
        rec22.perils_json = json.dumps(["CY"])
        rec22.region_perils_json = json.dumps(["GL-CY-CY"])
        rec38.perils_json = json.dumps(["WS", "EQ", "CS", "WF", "CY"])
        db.commit()

    # 1. Even before migration runs, list_contracts() deserializes legacy CY -> WT without ValueError
    pre_mig = {c.programme_id: c for c in CONTRACT_STORE.list_contracts()}
    assert [p.value for p in pre_mig["prog-syn-022"].perils] == ["WT"]
    assert pre_mig["prog-syn-022"].region_perils == ["US-NE-WT"]
    assert "WT" in [p.value for p in pre_mig["prog-syn-038"].perils]

    # 2. Startup ensure_seeded migrates persisted DB rows in-place to Winterstorm
    CONTRACT_STORE.ensure_seeded(default_sim_set_id="sim-synth-cat-v1-100k")
    _sync_memory_aliases()
    post_mig = {c.programme_id: c for c in CONTRACT_STORE.list_contracts()}
    assert post_mig["prog-syn-022"].cedent_name == "Beacon Northeast Mutual"
    assert post_mig["prog-syn-022"].region_perils == ["US-NE-WT"]
    assert [p.value for p in post_mig["prog-syn-022"].perils] == ["WT"]
    assert [p.value for p in post_mig["prog-syn-038"].perils] == ["WS", "EQ", "CS", "WF", "WT"]


