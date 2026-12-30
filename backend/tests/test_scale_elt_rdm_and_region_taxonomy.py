"""Tests for Rust Rayon ELT simulation, gzip/columnar RMS EQ ingest, Region Taxonomy, and RMS RDM connector."""

from __future__ import annotations

import gzip
import numpy as np
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from app.engine.elt_simulator import deterministic_non_seasonal_day
from app.engine.slice_runner import _allowed_rp_keys_for_filter, _compute_portfolio_ep_splits
from app.main import LINEAGE, SIM_STORE, app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec
from app.models.enums import NodeType
from app.services.loss_files import validate_filters_match_loss_files
from app.services.rdm_connector import ingest_rdm_elt_table, ingest_rdm_plt_table
from app.services.region_taxonomy import reset_region_taxonomy

client = TestClient(app)


def test_rms_eq_gzip_csv_without_rate_or_day_ingests_via_rust_rayon_when_non_seasonal_opted_in():
    """Real RMS 24.0 US EQ export shape: EventId, Loss, StdDevI, StdDevC, Exposure in USD + no-Day rate table."""
    rate_csv = (
        "EventId,Rate\n"
        "15003489,0.015\n"
        "15003540,0.025\n"
        "15084321,0.010\n"
    )
    elt_csv = (
        "EventId,Loss,Standard Deviation Independent,Standard Deviation Correlated,Exposure\n"
        "15003489,2.513858829,24.53832372,7.561479374,468011.1477\n"
        "15003540,23.38212991,102.7546122,59.66184278,3897751.52\n"
        "15084321,182807.4935,369411.2245,507732.9603,61232134.18\n"
    )
    elt_gz = gzip.compress(elt_csv.encode("utf-8"))
    rate_gz = gzip.compress(rate_csv.encode("utf-8"))

    # Default (assign_non_seasonal_days=False) still rejects missing Day on vendor rate table
    r_strict = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "RMS 24.0 US EQ Strict",
            "event_catalog_id": "RMS24_US_EQ_TEST",
            "loss_unit": "USD",
            "region": "US-ALL",
            "peril": "EQ",
            "vendor": "RMS",
        },
        files={
            "file": ("us_eq_elt.csv.gz", elt_gz, "application/gzip"),
            "event_rate_file": ("us_eq_rates.csv.gz", rate_gz, "application/gzip"),
        },
    )
    assert r_strict.status_code == 422, r_strict.text
    assert "day" in r_strict.json()["detail"].lower()

    # Opt-in assign_non_seasonal_days=true assigns deterministic catalog-seeded 1..365 days & succeeds
    r_ok = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "RMS 24.0 US EQ Nationwide",
            "event_catalog_id": "RMS24_US_EQ_TEST",
            "loss_unit": "USD",
            "region": "US-ALL",
            "peril": "EQ",
            "vendor": "RMS",
            "assign_non_seasonal_days": "true",
        },
        files={
            "file": ("us_eq_elt.csv.gz", elt_gz, "application/gzip"),
            "event_rate_file": ("us_eq_rates.csv.gz", rate_gz, "application/gzip"),
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["numTrials"] == 100_000
    assert body["totalEvents"] > 0
    assert "US-ALL-EQ" in body["regionPerils"]
    yelt = SIM_STORE.get_yelt(body["simSetId"])
    ev_mask = yelt.event_ids == np.uint64(15084321)
    if np.any(ev_mask):
        expected_day = deterministic_non_seasonal_day("RMS24_US_EQ_TEST", 15084321)
        assert set(yelt.day_of_year[ev_mask].tolist()) == {expected_day}


def test_region_taxonomy_api_validation_csv_roundtrip_and_multistate_rollup():
    """Licensee-configured US-GULF=[US-TX,US-LA,US-AL] merges multi-state storms in Rust EP splits & Studio filters."""
    try:
        # 1. Duplicate area across two regions must be rejected with HTTP 422
        bad = client.put(
            "/api/settings/region-taxonomy",
            json={
                "active": True,
                "regions": [
                    {"regionCode": "US-GULF", "label": "US Gulf", "country": "US", "areas": ["US-TX", "US-LA"]},
                    {"regionCode": "US-SE", "label": "Southeast", "country": "US", "areas": ["US-LA", "US-GA"]},
                ],
            },
        )
        assert bad.status_code == 422
        assert "US-LA" in bad.json()["detail"]

        # 2. Save & activate firm Region Taxonomy
        saved = client.put(
            "/api/settings/region-taxonomy",
            json={
                "active": True,
                "regions": [
                    {"regionCode": "US-GULF", "label": "US Gulf", "country": "US", "areas": ["US-TX", "US-LA", "US-AL"]},
                    {"regionCode": "US-CA", "label": "California", "country": "US", "areas": ["US-CA"]},
                ],
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["active"] is True

        # 3. Preview + CSV export/import round-trip
        prev = client.post(
            "/api/settings/region-taxonomy/preview",
            json={"keys": ["US-TX-WS", "US-LA-WS", "US-AL-WS", "US-CA-EQ"]},
        )
        assert prev.status_code == 200
        assert prev.json()["groupedCounts"]["US-GULF-WS"] == 3
        assert prev.json()["groupedCounts"]["US-CA-EQ"] == 1

        exp = client.get("/api/settings/region-taxonomy/export")
        assert exp.status_code == 200
        assert "US-GULF,US Gulf,US,US-TX" in exp.text
        imp = client.post("/api/settings/region-taxonomy/import", json={"csvText": exp.text, "save": False})
        assert imp.status_code == 200
        assert imp.json()["count"] == 2

        # 4. Ingest state-level PLT where ONE hurricane (event 777, trial 1) hits TX ($6M), LA ($4M), AL ($2M)
        plt_tbl = pa.table({
            "trial_id": pa.array([1, 1, 1, 2], type=pa.uint32()),
            "event_id": pa.array([777, 777, 777, 888], type=pa.uint64()),
            "day_of_year": pa.array([240, 240, 240, 120], type=pa.uint16()),
            "loss": pa.array([6_000_000.0, 4_000_000.0, 2_000_000.0, 5_000_000.0], type=pa.float64()),
            "area_code": pa.array(["TX", "LA", "AL", "CA"]),
        })
        detail = ingest_rdm_plt_table(
            sim_store=SIM_STORE,
            lineage=LINEAGE,
            plt_table=plt_tbl,
            name="State-Level Gulf PLT",
            event_catalog_id="RMS_HD_GULF_V1",
            peril="WS",
            num_trials=2,
            loss_unit="USD",
        )
        raw_yelt = SIM_STORE.get_yelt(detail.sim_set_id)
        assert set(raw_yelt.region_peril_keys or []) == {"US-TX-WS", "US-LA-WS", "US-AL-WS", "US-CA-WS"}

        # 5. Live Rust portfolio EP splits aggregate TX+LA+AL into ONE $12M US-GULF occurrence!
        _curve, by_region, _by_peril, by_rp = _compute_portfolio_ep_splits(raw_yelt.losses, raw_yelt)
        gulf_reg = next(s for s in by_region if s.key == "US-GULF")
        assert gulf_reg.label == "US Gulf"
        assert gulf_reg.max_occ == pytest.approx(12.0, abs=1e-4)
        assert gulf_reg.aal == pytest.approx(6.0, abs=1e-4)
        gulf_rp = next(s for s in by_rp if s.key == "US-GULF-WS")
        assert gulf_rp.max_occ == pytest.approx(12.0, abs=1e-4)

        # 6. Structuring Studio REGION_PERIL_FILTER expands US-GULF to member states and never collides US-CA with Canada CA-BC-EQ
        matched = _allowed_rp_keys_for_filter(
            {"zones": ["US-GULF"]},
            universe={"US-TX-WS", "US-LA-WS", "US-AL-WS", "US-CA-WS"},
        )
        assert matched == {"US-TX-WS", "US-LA-WS", "US-AL-WS"}
        ca_matched = _allowed_rp_keys_for_filter(
            {"zones": ["US-CA"]},
            universe={"US-CA-EQ", "CA-BC-EQ"},
        )
        assert ca_matched == {"US-CA-EQ"}

        # 7. Graph-save validator accepts firm region US-GULF on state-level loss source
        graph = GraphSpec(
            graph_id="g-tax-test",
            name="Gulf Taxonomy Test",
            nodes=[
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={"simSetId": detail.sim_set_id}),
                GraphNodeSpec(node_id="flt", node_type=NodeType.REGION_PERIL_FILTER, label="Gulf Filter", params={"zones": ["US-GULF"], "perils": ["WS"]}),
            ],
            edges=[GraphEdgeSpec(edge_id="e1", source="src", target="flt")],
        )
        sim_files = {
            detail.sim_set_id: [f.model_dump(by_alias=True) for f in detail.loss_files],
        }
        validate_filters_match_loss_files(graph, sim_files, detail.sim_set_id)

        # 8. Explicit derived regional SimSet aggregation merges 3 state rows -> 1 Gulf row
        agg_resp = client.post(f"/api/sim-sets/{detail.sim_set_id}/aggregate-regions", json={})
        assert agg_resp.status_code == 200, agg_resp.text
        agg_body = agg_resp.json()
        assert agg_body["totalEvents"] == 2
        assert set(agg_body["regionPerils"]) == {"US-GULF-WS", "US-CA-WS"}
        assert agg_body["expectedAnnualLoss"] == pytest.approx(8.5, abs=1e-4)
    finally:
        reset_region_taxonomy()


def test_rdm_connections_secret_redaction_sql_validation_and_area_to_all_reconciliation():
    """RDM SQL settings keep passwords write-only, block SQL injection, and reconcile area ELTs to portfolio ALL."""
    try:
        # 1. SQL injection in schema override is rejected with 422
        bad_sql = client.put(
            "/api/settings/cat-model-connections",
            json={"rmsRdmSchemaOverrides": {"eltTable": "rdm_elt; DROP TABLE contracts;--"}},
        )
        assert bad_sql.status_code == 422

        # 2. Save RDM config with password & valid schema override — GET masks secret
        save_r = client.put(
            "/api/settings/cat-model-connections",
            json={
                "rmsRdmHost": "sql-rms.corp.internal,1433",
                "rmsRdmDatabase": "RMS_RDM_2027",
                "rmsRdmAuthMode": "SQL_LOGIN",
                "rmsRdmUsername": "svc_kraken_ro",
                "rmsRdmPassword": "SuperSecretRdmPassword!99",
                "rmsRdmDefaultPerspective": "RL",
                "rmsRdmDefaultGranularity": "STATE",
                "rmsRdmSchemaOverrides": {"eltTable": "dbo.rdm_elt_custom", "areaCol": "STATE_CODE"},
            },
        )
        assert save_r.status_code == 200, save_r.text
        assert save_r.json()["rmsRdmHasPassword"] is True
        assert "SuperSecretRdmPassword" not in save_r.text

        schema_r = client.get("/api/cat-models/rdm/schema")
        assert schema_r.status_code == 200
        s_body = schema_r.json()
        assert s_body["configured"] is True
        assert "dbo.rdm_elt_custom" in s_body["sampleQueries"]["eltArea"]
        assert "STATE_CODE" in s_body["sampleQueries"]["eltArea"]
        assert "DATEPART(dayofyear" in s_body["sampleQueries"]["pltArea"]

        # 3. Dry-run pull returns parameterized SQL + Region preview without hitting network
        dry = client.post(
            "/api/cat-models/rdm/pull",
            json={"analysisId": 4058, "peril": "EQ", "perspective": "RL", "tableKind": "ELT", "dryRun": True},
        )
        assert dry.status_code == 200, dry.text
        assert dry.json()["mode"] == "dry_run"
        assert ":analysis_id" in dry.json()["sql"]

        # 4. Area-level ELT reconciled against deterministic Portfolio ALL ELT ($10M cap/mean, zero SDs)
        # Every occurring trial must sum across TX + LA to exactly $10.0M!
        rates_pa = pa.table({
            "event_id": pa.array([91001], type=pa.uint64()),
            "rate": pa.array([0.25], type=pa.float64()),
        })
        area_elt = pa.table({
            "event_id": pa.array([91001, 91001], type=pa.uint64()),
            "mean_loss": pa.array([6_000_000.0, 4_000_000.0], type=pa.float64()),
            "sd_indep": pa.array([1_200_000.0, 800_000.0], type=pa.float64()),
            "sd_corr": pa.array([1_500_000.0, 1_000_000.0], type=pa.float64()),
            "exposure": pa.array([30_000_000.0, 20_000_000.0], type=pa.float64()),
            "area_code": pa.array(["TX", "LA"]),
        })
        all_elt = pa.table({
            "event_id": pa.array([91001], type=pa.uint64()),
            "mean_loss": pa.array([10_000_000.0], type=pa.float64()),
            "sd_indep": pa.array([0.0], type=pa.float64()),
            "sd_corr": pa.array([0.0], type=pa.float64()),
            "exposure": pa.array([10_000_000.0], type=pa.float64()),
        })
        reconciled_detail = ingest_rdm_elt_table(
            sim_store=SIM_STORE,
            lineage=LINEAGE,
            elt_table=area_elt,
            all_elt_table=all_elt,
            rate_table=rates_pa,
            name="Reconciled Gulf EQ ELT",
            event_catalog_id="RMS24_RECON_CAT",
            peril="EQ",
            loss_unit="USD",
            allow_non_seasonal_days=True,
        )
        assert set(reconciled_detail.region_perils) == {"US-TX-EQ", "US-LA-EQ"}
        assert reconciled_detail.total_events > 0
        rec_yelt = SIM_STORE.get_yelt(reconciled_detail.sim_set_id)
        per_trial = np.bincount(rec_yelt.trial_ids - 1, weights=rec_yelt.losses, minlength=rec_yelt.num_trials)
        nonzero_trials = per_trial[per_trial > 0]
        assert len(nonzero_trials) > 0
        # Because ALL ELT is deterministic $10M per occurrence, every occurrence trial (1..k hits) is an exact multiple of $10M
        remainders = np.abs(nonzero_trials - np.round(nonzero_trials / 10.0) * 10.0)
        assert float(np.max(remainders)) < 1e-6
    finally:
        client.put(
            "/api/settings/cat-model-connections",
            json={"rmsRdmHost": "", "rmsRdmDatabase": "", "clearRmsRdmPassword": True, "rmsRdmSchemaOverrides": {}},
        )
