"""Tests for programme inception/expiry dates, globally unique IDs, hard bind guard, and pricing-node-driven rollup."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.db.database import get_session
from app.db.models import ContractRecord, IssuedProgrammeIdRecord
from app.main import app
from app.services.contracts import _register_issued_identifier

client = TestClient(app)


def _create_deal(
    name: str,
    *,
    inception_date: str = "2027-04-01",
    expiry_date: str = "2028-03-31",
    status: str = "QUOTED",
    layers: list[dict] | None = None,
    programme_id: str | None = None,
    graph: dict | None = None,
):
    payload: dict = {
        "cedentName": f"{name} Mutual",
        "programmeName": f"{name} Cat XL",
        "treatyYear": 2027,
        "renewalPeriod": "AP27",
        "office": "BDA",
        "underwriter": "Lead Underwriter",
        "broker": "Broker A",
        "status": status,
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "inceptionDate": inception_date,
        "expiryDate": expiry_date,
        "limit": 40.0,
        "attachment": 60.0,
        "depositPremium": 8.0,
        "rol": 0.2,
        "writtenLine": 0.5,
        "signedLine": 0.4,
        "brokeragePct": 0.1,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
        "simSetId": "sim-synth-cat-v1-100k",
    }
    if layers is not None:
        payload["layers"] = layers
    if programme_id is not None:
        payload["programmeId"] = programme_id
    if graph is not None:
        payload["graph"] = graph
    return client.post("/api/contracts", json=payload)


def test_seeded_programmes_have_dates_and_globally_unique_ids():
    contracts = client.get("/api/contracts").json()
    assert len(contracts) >= 10

    seen_prog_ids: set[str] = set()
    seen_layer_ids: dict[str, str] = {}
    layer_types = {"OCC_XL", "AGG_XL", "QUOTA_SHARE", "AGG_QUOTA_SHARE", "SURPLUS_SHARE", "CASCADING_TOWER", "ILW_OPTION"}

    for c in contracts:
        pid = c["programmeId"]
        assert pid not in seen_prog_ids, f"Duplicate programmeId: {pid}"
        seen_prog_ids.add(pid)

        # Every seeded programme has ISO YYYY-MM-DD inception and expiry dates
        inc = c["inceptionDate"]
        exp = c["expiryDate"]
        assert inc and len(inc) == 10 and inc[4] == "-" and inc[7] == "-", f"{pid} missing ISO inceptionDate"
        assert exp and len(exp) == 10 and exp[4] == "-" and exp[7] == "-", f"{pid} missing ISO expiryDate"
        assert exp >= inc, f"{pid} expiryDate {exp} < inceptionDate {inc}"

        # Every layer node across the entire book has a globally unique ID
        for node in c["graph"]["nodes"]:
            if node["nodeType"] in layer_types:
                nid = node["nodeId"]
                assert nid not in seen_layer_ids, f"Duplicate layer ID {nid} on {pid} and {seen_layer_ids[nid]}"
                seen_layer_ids[nid] = pid


def test_inception_and_expiry_dates_round_trip_validation_and_renewal():
    # Invalid format rejected
    bad_fmt = _create_deal("BadFmt", inception_date="01/01/2027")
    assert bad_fmt.status_code == 422

    # Expiry before inception rejected
    bad_order = _create_deal("BadOrder", inception_date="2027-06-01", expiry_date="2027-05-31")
    assert bad_order.status_code == 422

    # Valid create round-trips on contracts, programmes, and dossier
    res = _create_deal("DatesOk", inception_date="2027-06-01", expiry_date="2028-05-31")
    assert res.status_code == 200, res.text
    created = res.json()
    pid = created["programmeId"]
    assert created["inceptionDate"] == "2027-06-01"
    assert created["expiryDate"] == "2028-05-31"

    prog = client.get(f"/api/programmes/{pid}").json()
    assert prog["inceptionDate"] == "2027-06-01"
    assert prog["expiryDate"] == "2028-05-31"

    dossier = client.get(f"/api/contracts/{pid}/dossier").json()["contract"]
    assert dossier["inceptionDate"] == "2027-06-01"
    assert dossier["expiryDate"] == "2028-05-31"

    # Update dates via PUT /api/contracts/{id}
    bad_upd = client.put(f"/api/contracts/{pid}", json={"expiryDate": "2027-05-01"})
    assert bad_upd.status_code == 422

    upd = client.put(
        f"/api/contracts/{pid}",
        json={"inceptionDate": "2027-07-01", "expiryDate": "2028-06-30"},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["inceptionDate"] == "2027-07-01"
    assert upd.json()["expiryDate"] == "2028-06-30"

    # Renewing shifts inception/expiry by +1 year and mints distinct globally unique layer IDs
    ren = client.post(f"/api/contracts/{pid}/renew", json={})
    assert ren.status_code == 200, ren.text
    renewed = ren.json()
    assert renewed["inceptionDate"] == "2028-07-01"
    assert renewed["expiryDate"] == "2029-06-30"
    orig_layers = {l["nodeId"] for l in client.get(f"/api/contracts/{pid}/layers").json()}
    new_layers = {l["nodeId"] for l in client.get(f"/api/contracts/{renewed['programmeId']}/layers").json()}
    assert orig_layers.isdisjoint(new_layers)


def test_unique_programme_and_layer_id_validation_and_pricing_node_link():
    r1 = _create_deal("UniqueA")
    assert r1.status_code == 200, r1.text
    c1 = r1.json()
    pid1 = c1["programmeId"]
    layers1 = client.get(f"/api/contracts/{pid1}/layers").json()
    assert len(layers1) == 1
    lyr1 = layers1[0]
    assert lyr1["programmeId"] == pid1
    assert lyr1["layerId"] == lyr1["nodeId"]
    assert pid1 in lyr1["nodeId"]
    assert lyr1["hasLinkedPricingOutput"] is True

    # Pricing Output shares the same canonical layerId
    px1 = next(n for n in c1["graph"]["nodes"] if n["nodeType"] == "PRICING_OUTPUT")
    assert px1["params"]["layerId"] == lyr1["nodeId"]
    assert px1["params"]["layerNodeId"] == lyr1["nodeId"]
    assert px1["params"]["contractId"] == pid1

    # Duplicate programmeId rejected with 422
    dup_prog = _create_deal("DupProg", programme_id=pid1)
    assert dup_prog.status_code == 422
    assert "already exists" in dup_prog.json()["detail"]

    # Duplicate layerId across programmes rejected on graph update
    r2 = _create_deal("UniqueB")
    assert r2.status_code == 200, r2.text
    c2 = r2.json()
    pid2 = c2["programmeId"]
    g2 = c2["graph"]
    flt2 = next(n["nodeId"] for n in g2["nodes"] if n["nodeType"] == "REGION_PERIL_FILTER")
    g2["nodes"].append({
        "nodeId": lyr1["nodeId"],  # collides with pid1's layer!
        "nodeType": "OCC_XL",
        "label": "Colliding Layer",
        "params": {"layerCode": "L2", "occLimit": 10.0, "occAttachment": 20.0, "depositPremium": 2.0, "placedShare": 1.0},
        "position": {"x": 600, "y": 240},
    })
    g2["edges"].append({"edgeId": "e-collide", "source": flt2, "target": lyr1["nodeId"], "sign": 1, "weight": 1.0})
    collide_res = client.put(f"/api/programmes/{pid2}/graph", json=g2)
    assert collide_res.status_code == 422
    assert "globally unique" in collide_res.json()["detail"]


def test_hard_bind_guard_rejects_unlinked_layer_and_allows_linked():
    r = _create_deal("BindGuard")
    assert r.status_code == 200, r.text
    c = r.json()
    pid = c["programmeId"]
    g = c["graph"]
    lyr_id = next(n["nodeId"] for n in g["nodes"] if n["nodeType"] == "OCC_XL")
    px_node = next(n for n in g["nodes"] if n["nodeType"] == "PRICING_OUTPUT")

    # Remove the Pricing Output node -> layer is now unlinked
    unlinked_g = {
        **g,
        "nodes": [n for n in g["nodes"] if n["nodeId"] != px_node["nodeId"]],
        "edges": [e for e in g["edges"] if e["target"] != px_node["nodeId"]],
    }
    assert client.put(f"/api/programmes/{pid}/graph", json=unlinked_g).status_code == 200

    # Bind and a deal status change must both refuse. Status change never binds a layer.
    assert client.put(f"/api/contracts/{pid}", json={"status": "FIRM_ORDER"}).status_code == 200
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    r_bind = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [layers[0]["nodeId"]], "actorName": "Alex Binder"},
    )
    assert r_bind.status_code == 422
    assert "Pricing Output" in r_bind.json()["detail"]

    r_put_bound = client.put(f"/api/contracts/{pid}", json={"status": "BOUND"})
    assert r_put_bound.status_code == 422
    assert "does not bind a layer" in r_put_bound.json()["detail"]

    # Re-attach Pricing Output node (with incoming edge) -> bind succeeds
    relinked_g = {
        **unlinked_g,
        "nodes": [*unlinked_g["nodes"], px_node],
        "edges": [
            *unlinked_g["edges"],
            {"edgeId": f"e-relink-{lyr_id}", "source": lyr_id, "target": px_node["nodeId"], "sign": 1, "weight": 1.0},
        ],
    }
    assert client.put(f"/api/programmes/{pid}/graph", json=relinked_g).status_code == 200
    assert client.put(f"/api/contracts/{pid}", json={"status": "FIRM_ORDER"}).status_code == 200
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": layers[0]["nodeId"], "status": "FIRM_ORDER"}]},
    ).status_code == 200
    layers = client.get(f"/api/contracts/{pid}/layers").json()

    r_bind_ok = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [layers[0]["nodeId"]], "actorName": "Alex Binder"},
    )
    assert r_bind_ok.status_code == 200, r_bind_ok.text
    assert r_bind_ok.json()["contract"]["status"] == "BOUND"


def test_pricing_node_drives_layer_metrics_dossier_and_portfolio_rollup():
    r = _create_deal(
        "PricingDriven",
        layers=[
            {"layerCode": "L1", "name": "Primary XL", "limit": 30.0, "attachment": 50.0, "rol": 0.20, "writtenLine": 0.5, "signedLine": 0.5},
        ],
    )
    assert r.status_code == 200, r.text
    c = r.json()
    pid = c["programmeId"]

    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert len(layers) == 1
    l1 = layers[0]
    assert l1["expectedLoss"] is not None
    assert l1["expectedProfit"] is not None
    assert l1["technicalPrice"] is not None
    assert l1["rateAdequacyPct"] is not None
    assert l1["marginPct"] is not None

    eval_res = client.post(f"/api/programmes/{pid}/evaluate").json()
    px_metrics = next(m for m in eval_res["views"]["ADJUSTED"] if m["nodeType"] == "PRICING_OUTPUT")
    p = px_metrics["pricing"]
    assert p["layerId"] == l1["nodeId"]
    assert abs(l1["expectedLoss"] - p["expectedLoss"]) < 1e-5
    assert abs(l1["expectedProfit"] - p["expectedProfit"]) < 1e-5
    assert abs(l1["technicalPrice"] - p["technicalPrice"]) < 1e-4
    assert abs(l1["rateAdequacyPct"] - p["rateAdequacyPct"]) < 1e-3
    assert abs(l1["marginPct"] - p["marginPct"]) < 1e-3

    # Dossier pricingLink summary matches linked Pricing Output node
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    pl = dossier["pricingLink"]
    assert abs(pl["programmeExpectedLoss"] - p["expectedLoss"]) < 1e-5
    assert abs(pl["programmeExpectedProfit"] - p["expectedProfit"]) < 1e-5
    assert pl["programmeAdequacyPct"] is not None
    assert pl["programmeMarginPct"] is not None

    # Portfolio slice rollup matches linked Pricing Output node's EL
    rollup = client.post(
        "/api/portfolio/rollup/slice",
        json={"portfolioName": "Pricing Driven Slice", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
    )
    assert rollup.status_code == 200, rollup.text
    body = rollup.json()
    assert len(body["layerAllocations"]) == 1
    assert body["layerAllocations"][0]["layerId"] == l1["nodeId"]
    assert abs(body["layerAllocations"][0]["el"] - p["expectedLoss"]) < 1e-3


def test_programme_identifiers_are_immutable_via_api():
    r = _create_deal("ImmutableId")
    assert r.status_code == 200, r.text
    created = r.json()
    pid = created["programmeId"]
    ucode = created["profile"]["uniqueCode"]
    assert ucode

    # Attempting to change programmeId via PUT is rejected with 422
    r_pid_change = client.put(f"/api/contracts/{pid}", json={"programmeId": f"{pid}-renamed"})
    assert r_pid_change.status_code == 422
    assert "immutable" in r_pid_change.json()["detail"].lower()

    # Sending the same programmeId is a benign no-op
    r_pid_same = client.put(f"/api/contracts/{pid}", json={"programmeId": pid})
    assert r_pid_same.status_code == 200
    assert r_pid_same.json()["programmeId"] == pid

    # Attempting to change uniqueCode (new value, different case, or clearing to empty) is rejected with 422
    for bad_code in (f"{ucode}-NEW", ucode.lower(), ""):
        r_ucode_change = client.put(
            f"/api/contracts/{pid}",
            json={"profile": {**created["profile"], "uniqueCode": bad_code}},
        )
        assert r_ucode_change.status_code == 422, f"Expected 422 for uniqueCode={bad_code!r}"
        assert "immutable" in r_ucode_change.json()["detail"].lower()

    # Partial profile update omitting uniqueCode preserves the original immutable uniqueCode
    r_partial = client.put(
        f"/api/contracts/{pid}",
        json={"profile": {"cedentCreditRating": "S&P AA-"}},
    )
    assert r_partial.status_code == 200, r_partial.text
    assert r_partial.json()["profile"]["uniqueCode"] == ucode
    assert r_partial.json()["profile"]["cedentCreditRating"] == "S&P AA-"

    # Linkages (layers, pricing output, dossier, claims) stay tied to the original immutable ID
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert all(l["programmeId"] == pid for l in layers)
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    assert dossier["contract"]["programmeId"] == pid
    assert dossier["contract"]["profile"]["uniqueCode"] == ucode


def test_retired_and_deleted_programme_ids_and_unique_codes_are_never_reused():
    # Create a quoted deal with explicit programmeId and uniqueCode
    suffix = uuid.uuid4().hex[:8]
    custom_pid = f"prog-retire-never-reuse-{suffix}"
    custom_code = f"RL-2027-R{suffix[:5].upper()}"
    r_create = client.post(
        "/api/contracts",
        json={
            "programmeId": custom_pid,
            "cedentName": "Retire Test Mutual",
            "programmeName": "Retire Test XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "inceptionDate": "2027-04-01",
            "expiryDate": "2028-03-31",
            "limit": 25.0,
            "attachment": 50.0,
            "depositPremium": 5.0,
            "rol": 0.2,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
            "profile": {"uniqueCode": custom_code, "cedentGroup": "Retire Test Mutual"},
        },
    )
    assert r_create.status_code == 200, r_create.text
    assert r_create.json()["programmeId"] == custom_pid
    assert r_create.json()["profile"]["uniqueCode"] == custom_code

    # Duplicate programmeId (case-insensitive) and uniqueCode (case-insensitive) are rejected while active
    r_dup_pid = _create_deal("DupCasePid", programme_id=custom_pid.upper())
    assert r_dup_pid.status_code == 422

    r_dup_code = client.post(
        "/api/contracts",
        json={
            "cedentName": "Dup Code Mutual",
            "programmeName": "Dup Code XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 20.0,
            "attachment": 40.0,
            "depositPremium": 4.0,
            "rol": 0.2,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
            "profile": {"uniqueCode": custom_code.lower()},
        },
    )
    assert r_dup_code.status_code == 422
    assert "already exists" in r_dup_code.json()["detail"]

    # Retire the programme to DECLINED -> IDs remain reserved
    r_retire = client.put(f"/api/contracts/{custom_pid}", json={"status": "DECLINED"})
    assert r_retire.status_code == 200
    assert r_retire.json()["status"] == "DECLINED"

    # Delete the non-bound programme -> contract removed, but identifiers permanently retired
    r_del = client.delete(f"/api/contracts/{custom_pid}")
    assert r_del.status_code == 200, r_del.text
    del_body = r_del.json()
    assert del_body["deleted"] is True
    assert custom_pid in del_body["retiredIdentifiers"]
    assert custom_code in del_body["retiredIdentifiers"]
    assert client.get(f"/api/programmes/{custom_pid}").status_code == 404

    # Re-issuing the deleted programmeId (same or different case) must be rejected with 422
    for reused_pid in (custom_pid, custom_pid.upper()):
        r_reuse_pid = _create_deal("ReusePid", programme_id=reused_pid)
        assert r_reuse_pid.status_code == 422
        assert "cannot be reused" in r_reuse_pid.json()["detail"]

    # Re-issuing the deleted uniqueCode (same or different case) must be rejected with 422
    for reused_code in (custom_code, custom_code.lower()):
        r_reuse_code = client.post(
            "/api/contracts",
            json={
                "cedentName": "Reuse Code Mutual",
                "programmeName": "Reuse Code XL",
                "treatyYear": 2027,
                "renewalPeriod": "AP27",
                "office": "BDA",
                "underwriter": "Lead Underwriter",
                "broker": "Broker A",
                "status": "QUOTED",
                "direction": "ASSUMED",
                "structure": "OCC_XL",
                "limit": 20.0,
                "attachment": 40.0,
                "depositPremium": 4.0,
                "rol": 0.2,
                "regionPerils": ["US-FL-WS"],
                "perils": ["WS"],
                "profile": {"uniqueCode": reused_code},
            },
        )
        assert r_reuse_code.status_code == 422
        assert "cannot be reused" in r_reuse_code.json()["detail"]

    # Bound live-book programmes cannot be deleted via DELETE /api/contracts/{id}
    r_del_bound = client.delete("/api/contracts/prog-farmers-us-27")
    assert r_del_bound.status_code == 422
    assert "bound" in r_del_bound.json()["detail"].lower()
    assert client.get("/api/programmes/prog-farmers-us-27").status_code == 200


def test_registry_helper_rejects_other_owner_and_db_enforces_uniqueness():
    suffix = uuid.uuid4().hex[:8]
    owner_pid = f"prog-owner-{suffix}"
    other_pid = f"prog-other-{suffix}"
    owner_code = f"RL-2027-O{suffix[:5].upper()}"

    r_owner = client.post(
        "/api/contracts",
        json={
            "programmeId": owner_pid,
            "cedentName": "Owner Mutual",
            "programmeName": "Owner Cat XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 20.0,
            "attachment": 40.0,
            "depositPremium": 4.0,
            "rol": 0.2,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
            "profile": {"uniqueCode": owner_code},
        },
    )
    assert r_owner.status_code == 200, r_owner.text

    # Regression test: _register_issued_identifier must NEVER silently ignore a row owned by another programme
    with get_session() as db:
        for allow_owner in (False, True):
            with pytest.raises(ValueError, match="cannot be reused"):
                _register_issued_identifier(
                    db,
                    id_kind="UNIQUE_CODE",
                    identifier=owner_code.lower(),
                    programme_id=other_pid,
                    allow_existing_owner=allow_owner,
                )
            with pytest.raises(ValueError, match="cannot be reused"):
                _register_issued_identifier(
                    db,
                    id_kind="PROGRAMME_ID",
                    identifier=owner_pid.upper(),
                    programme_id=other_pid,
                    allow_existing_owner=allow_owner,
                )

        # Database unique constraints reject duplicate unique_code_key and case-insensitive programme_id directly
        owner_rec = db.get(ContractRecord, owner_pid)
        assert owner_rec is not None
        assert owner_rec.unique_code_key == owner_code.lower()

        dup_code_rec = ContractRecord(
            programme_id=other_pid,
            unique_code_key=owner_code.lower(),
            chain_id=f"chain-{other_pid}",
            cedent_name="Dup Mutual",
            programme_name="Dup XL",
            treaty_year=2027,
            renewal_period="AP27",
            office="BDA",
            underwriter="Lead Underwriter",
            broker="Broker A",
            status="QUOTED",
            direction="ASSUMED",
            structure="OCC_XL",
            instrument="UNL",
            placement="OPEN_MARKET",
            sim_set_id=owner_rec.sim_set_id,
        )
        db.add(dup_code_rec)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        dup_case_pid_rec = ContractRecord(
            programme_id=owner_pid.upper(),
            unique_code_key=f"rl-2027-u{suffix[:5]}",
            chain_id=f"chain-{owner_pid.upper()}",
            cedent_name="Dup Case Mutual",
            programme_name="Dup Case XL",
            treaty_year=2027,
            renewal_period="AP27",
            office="BDA",
            underwriter="Lead Underwriter",
            broker="Broker A",
            status="QUOTED",
            direction="ASSUMED",
            structure="OCC_XL",
            instrument="UNL",
            placement="OPEN_MARKET",
            sim_set_id=owner_rec.sim_set_id,
        )
        db.add(dup_case_pid_rec)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # issued_programme_ids primary key rejects duplicate id_key directly
        db.add(
            IssuedProgrammeIdRecord(
                id_key=f"unique_code:{owner_code.lower()}",
                id_kind="UNIQUE_CODE",
                identifier=owner_code,
                programme_id=other_pid,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_concurrent_creates_cannot_commit_duplicate_unique_code_or_programme_id():
    suffix = uuid.uuid4().hex[:8]
    shared_code = f"RL-2027-C{suffix[:5].upper()}"
    barrier_code = threading.Barrier(2)

    def _create_with_code(idx: int):
        barrier_code.wait(timeout=5)
        code = shared_code if idx == 0 else shared_code.lower()
        return client.post(
            "/api/contracts",
            json={
                "cedentName": f"Concurrent Code {idx}",
                "programmeName": f"Concurrent Code XL {idx}",
                "treatyYear": 2027,
                "renewalPeriod": "AP27",
                "office": "BDA",
                "underwriter": "Lead Underwriter",
                "broker": "Broker A",
                "status": "QUOTED",
                "direction": "ASSUMED",
                "structure": "OCC_XL",
                "limit": 20.0,
                "attachment": 40.0,
                "depositPremium": 4.0,
                "rol": 0.2,
                "regionPerils": ["US-FL-WS"],
                "perils": ["WS"],
                "profile": {"uniqueCode": code},
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_create_with_code, i) for i in range(2)]
        responses = [f.result() for f in futs]

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 422], [(r.status_code, r.text) for r in responses]
    all_contracts = client.get("/api/contracts").json()
    matching = [c for c in all_contracts if (c["profile"]["uniqueCode"] or "").lower() == shared_code.lower()]
    assert len(matching) == 1

    # Same concurrency check for case-insensitive programmeId
    shared_pid = f"prog-conc-{suffix}"
    barrier_pid = threading.Barrier(2)

    def _create_with_pid(idx: int):
        barrier_pid.wait(timeout=5)
        pid = shared_pid if idx == 0 else shared_pid.upper()
        return _create_deal(f"ConcurrentPid{idx}", programme_id=pid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_create_with_pid, i) for i in range(2)]
        pid_responses = [f.result() for f in futs]

    pid_statuses = sorted(r.status_code for r in pid_responses)
    assert pid_statuses == [200, 422], [(r.status_code, r.text) for r in pid_responses]
    all_after = client.get("/api/contracts").json()
    matching_pids = [c for c in all_after if c["programmeId"].lower() == shared_pid.lower()]
    assert len(matching_pids) == 1


def test_legacy_shared_unique_code_allows_profile_save_retire_and_delete():
    """Legacy pre-migration rows sharing a uniqueCode (NULL unique_code_key, registry owned by first row)
    must still save other profile fields, retire, and delete while keeping identifiers blocked for new creates."""
    suffix = uuid.uuid4().hex[:8]
    first_pid = f"prog-leg-first-{suffix}"
    dup_pid = f"prog-leg-dup-{suffix}"
    shared_code = f"RL-2027-L{suffix[:5].upper()}"

    r_first = client.post(
        "/api/contracts",
        json={
            "programmeId": first_pid,
            "cedentName": "Legacy First Mutual",
            "programmeName": "Legacy First XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 20.0,
            "attachment": 40.0,
            "depositPremium": 4.0,
            "rol": 0.2,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
            "profile": {"uniqueCode": shared_code, "cedentGroup": "Legacy First Mutual"},
        },
    )
    assert r_first.status_code == 200, r_first.text

    # Insert a simulated legacy duplicate row directly (unique_code_key=None, matching startup backfill behavior)
    with get_session() as db:
        src = db.get(ContractRecord, first_pid)
        assert src is not None
        dup_rec = ContractRecord(
            programme_id=dup_pid,
            unique_code_key=None,
            chain_id=f"chain-{dup_pid}",
            cedent_name="Legacy Dup Mutual",
            programme_name="Legacy Dup XL",
            treaty_year=2027,
            renewal_period="AP27",
            office="BDA",
            underwriter="Lead Underwriter",
            broker="Broker A",
            status="QUOTED",
            direction="ASSUMED",
            structure="OCC_XL",
            instrument="UNL",
            placement="OPEN_MARKET",
            inception_date="2027-04-01",
            expiry_date="2028-03-31",
            limit=20.0,
            attachment=40.0,
            deposit_premium=4.0,
            rol=0.2,
            sim_set_id=src.sim_set_id,
            region_perils_json=src.region_perils_json,
            perils_json=src.perils_json,
            custom_tags_json="[]",
            uplift_set_json=src.uplift_set_json,
            graph_json=src.graph_json,
            profile_json=src.profile_json,  # carries shared_code
        )
        db.add(dup_rec)
        db.commit()

    # 1. Saving another profile field on the legacy duplicate (with preserved uniqueCode) must succeed (200)
    r_prof = client.put(
        f"/api/contracts/{dup_pid}",
        json={"profile": {"uniqueCode": shared_code, "cedentCreditRating": "AM Best A+"}},
    )
    assert r_prof.status_code == 200, r_prof.text
    assert r_prof.json()["profile"]["uniqueCode"] == shared_code
    assert r_prof.json()["profile"]["cedentCreditRating"] == "AM Best A+"

    # Partial profile update omitting uniqueCode also succeeds and preserves shared_code
    r_prof_partial = client.put(
        f"/api/contracts/{dup_pid}",
        json={"profile": {"brokerContact": "Legacy Desk"}},
    )
    assert r_prof_partial.status_code == 200, r_prof_partial.text
    assert r_prof_partial.json()["profile"]["uniqueCode"] == shared_code
    assert r_prof_partial.json()["profile"]["brokerContact"] == "Legacy Desk"

    # Attempting to mutate uniqueCode on the legacy duplicate is still rejected with 422
    r_prof_bad = client.put(
        f"/api/contracts/{dup_pid}",
        json={"profile": {"uniqueCode": f"{shared_code}-MOD"}},
    )
    assert r_prof_bad.status_code == 422

    # 2. Retiring the legacy duplicate to DECLINED must succeed (200)
    r_retire = client.put(f"/api/contracts/{dup_pid}", json={"status": "DECLINED"})
    assert r_retire.status_code == 200, r_retire.text
    assert r_retire.json()["status"] == "DECLINED"

    # 3. Deleting the non-bound legacy duplicate must succeed (200)
    r_del = client.delete(f"/api/contracts/{dup_pid}")
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["deleted"] is True
    assert client.get(f"/api/programmes/{dup_pid}").status_code == 404

    # 4. Both the deleted duplicate's programmeId and the shared uniqueCode remain blocked for new creates
    r_reuse_pid = _create_deal("ReuseLegDupPid", programme_id=dup_pid)
    assert r_reuse_pid.status_code == 422
    r_reuse_code = client.post(
        "/api/contracts",
        json={
            "cedentName": "Reuse Leg Code Mutual",
            "programmeName": "Reuse Leg Code XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 20.0,
            "attachment": 40.0,
            "depositPremium": 4.0,
            "rol": 0.2,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
            "profile": {"uniqueCode": shared_code},
        },
    )
    assert r_reuse_code.status_code == 422
