"""Persistence tests ensuring preferences, cat model runs, exposure sync logs, and fund ops
all survive new store instantiations via the SQLite/Postgres database (never RAM-only).
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.adapters.cat_models import CatModelOrchestrator
from app.adapters.exposure_eclipse import ExposureEclipseClient
from app.main import app
from app.services.fund_ops import FundOpsStore

client = TestClient(app)


def test_desk_preferences_crud_persists_in_database():
    put_resp = client.put(
        "/api/preferences/sshws-assumptions",
        json={"value": {"cat1": {"mean": 0.02, "sd": 0.01}}},
    )
    assert put_resp.status_code == 200, put_resp.text
    assert put_resp.json()["value"]["cat1"]["mean"] == 0.02

    get_resp = client.get("/api/preferences/sshws-assumptions")
    assert get_resp.status_code == 200
    assert get_resp.json()["value"]["cat1"]["mean"] == 0.02

    all_resp = client.get("/api/preferences")
    assert all_resp.status_code == 200
    assert "sshws-assumptions" in all_resp.json()

    del_resp = client.delete("/api/preferences/sshws-assumptions")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    after_resp = client.get("/api/preferences/sshws-assumptions")
    assert after_resp.status_code == 200
    assert after_resp.json()["value"] is None


def test_cat_model_runs_and_exposure_sync_survive_new_instance():
    contracts = client.get("/api/contracts").json()
    pid = contracts[0]["programmeId"]

    run_resp = client.post(
        "/api/model-runs",
        json={
            "vendor": "RMS",
            "programmeId": pid,
            "edmDatabaseName": "EDM_PERSIST_TEST",
            "numTrials": 500,
        },
    )
    assert run_resp.status_code == 200, run_resp.text
    job_id = run_resp.json()["jobId"]

    # Fresh orchestrator instance reads the job & linked EDM straight from the database
    fresh_orch = CatModelOrchestrator()
    assert any(j.job_id == job_id for j in fresh_orch.list_jobs())
    assert fresh_orch.linked_edms.get(pid) == ("EDM_PERSIST_TEST", job_id)

    sync_resp = client.post(f"/api/integrations/exposure-eclipse/sync-bound/{pid}")
    assert sync_resp.status_code == 200, sync_resp.text
    fresh_ee = ExposureEclipseClient()
    assert any(evt.programme_id == pid for evt in fresh_ee.sync_outbox)


def test_fund_ops_reads_from_database():
    fresh_ops = FundOpsStore()
    assert len(fresh_ops.investors) >= 2
    assert len(fresh_ops.reserves) >= 1
    assert len(fresh_ops.cash_entries) >= 3
    assert len(fresh_ops.market_marks) >= 2
