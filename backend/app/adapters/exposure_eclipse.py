"""Unified ExposureEclipse (Peril Vista) adapter backed by the embedded exposure engine.

Retains the ``ExposureProgrammeRef`` / ``BoundDealSyncEvent`` / ``ExposureEclipseClient``
surface for backward compatibility with existing routes and tests, while serving every
RoaringLion programme directly from the merged ``app.exposure.catalog`` engine.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from app.db.database import get_session
from app.db.models import ExposureSyncEventRecord
from app.exposure.catalog import build_client_exposure_detail
from app.models.common import CamelModel


class ExposureProgrammeRef(CamelModel):
    cedent_id: str
    cedent_name: str
    chain_id: str
    programme_id: str
    programme_name: str
    treaty_year: int
    office: str
    server_name: str
    edm_database_name: str
    currency: str = "USD"
    total_tiv_m: float
    granular_tiv_m: dict[str, float]


class BoundDealSyncEvent(CamelModel):
    programme_id: str
    exposure_eclipse_programme_id: str | None
    status: str
    signed_line: float
    limit_m: float
    rol: float
    synced_at: datetime
    mode: str


class ExposureEclipseClient:
    """Embedded Exposure Eclipse client backed by RoaringLion's ContractStore."""

    def __init__(
        self,
        contract_store=None,
        get_linked_edm_map: Callable[[], dict[str, tuple[str, str]]] | None = None,
    ) -> None:
        self._contract_store = contract_store
        self._get_linked_edm_map = get_linked_edm_map

    @property
    def sync_outbox(self) -> list[BoundDealSyncEvent]:
        with get_session() as db:
            rows = (
                db.query(ExposureSyncEventRecord)
                .order_by(ExposureSyncEventRecord.synced_at.desc(), ExposureSyncEventRecord.id.desc())
                .all()
            )
            return [
                BoundDealSyncEvent(
                    programme_id=r.programme_id,
                    exposure_eclipse_programme_id=r.exposure_eclipse_programme_id,
                    status=r.status,
                    signed_line=r.signed_line,
                    limit_m=r.limit_m,
                    rol=r.rol,
                    synced_at=r.synced_at,
                    mode=r.mode,
                )
                for r in rows
            ]

    def list_exposure_programmes(self) -> list[ExposureProgrammeRef]:
        if self._contract_store is not None:
            linked = self._get_linked_edm_map() if self._get_linked_edm_map else {}
            out: list[ExposureProgrammeRef] = []
            for c in self._contract_store.list_contracts():
                edm_ov, job_id = linked.get(c.programme_id, (None, None))
                detail = build_client_exposure_detail(
                    c,
                    linked_edm_override=edm_ov,
                    linked_job_id=job_id,
                )
                out.append(
                    ExposureProgrammeRef(
                        cedent_id=detail.cedent_id,
                        cedent_name=detail.cedent_name,
                        chain_id=detail.chain_id,
                        programme_id=detail.exposure_eclipse_programme_id,
                        programme_name=detail.programme_name,
                        treaty_year=detail.treaty_year,
                        office=detail.office,
                        server_name=detail.server_name,
                        edm_database_name=detail.edm_database_name,
                        currency=detail.currency,
                        total_tiv_m=detail.total_tiv_m,
                        granular_tiv_m=detail.granular_tiv_m,
                    )
                )
            return out

        return [
            ExposureProgrammeRef(
                cedent_id="ced-farmers-group",
                cedent_name="Farmers Group",
                chain_id="chain-prog-farmers-us",
                programme_id="ee-prog-farmers-us-27",
                programme_name="US Wind Occ + Agg Tower",
                treaty_year=2027,
                office="BDA",
                server_name="BERMUDA-SQL01",
                edm_database_name="Re_BDA_27_FARMERS_GROUP_WS_EDM_01",
                currency="USD",
                total_tiv_m=48_500.0,
                granular_tiv_m={"US-FL-WS": 14_200.0, "US-TX-WS": 11_800.0, "US-SE-WS": 9_400.0, "US-CA-EQ": 13_100.0},
            ),
        ]

    def record_bound_sync(
        self,
        *,
        programme_id: str,
        ee_programme_id: str | None,
        status: str,
        signed_line: float,
        limit_m: float,
        rol: float,
    ) -> BoundDealSyncEvent:
        now = datetime.now(timezone.utc)
        with get_session() as db:
            db.add(
                ExposureSyncEventRecord(
                    programme_id=programme_id,
                    exposure_eclipse_programme_id=ee_programme_id,
                    status=status,
                    signed_line=signed_line,
                    limit_m=limit_m,
                    rol=rol,
                    synced_at=now,
                    mode="embedded",
                )
            )
            db.commit()
        return BoundDealSyncEvent(
            programme_id=programme_id,
            exposure_eclipse_programme_id=ee_programme_id,
            status=status,
            signed_line=signed_line,
            limit_m=limit_m,
            rol=rol,
            synced_at=now,
            mode="embedded",
        )
