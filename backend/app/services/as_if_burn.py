"""Persist manually entered as-if burn events for one programme.

Prior-year matching reads the prior programme's rows from this table.
The industry PCS catalogue is not written here.
"""

from __future__ import annotations

import uuid

from app.db.database import get_session
from app.db.models import AsIfBurnEventRecord
from app.engine.burn_cost import StoredAsIfEvent


def load_as_if_burn_events(programme_id: str) -> list[StoredAsIfEvent]:
    with get_session() as db:
        rows = (
            db.query(AsIfBurnEventRecord)
            .filter(AsIfBurnEventRecord.programme_id == programme_id)
            .order_by(AsIfBurnEventRecord.sort_order.asc(), AsIfBurnEventRecord.event_id.asc())
            .all()
        )
        loaded: list[StoredAsIfEvent] = []
        for row in rows:
            status = row.pcs_status if row.pcs_status in {"KNOWN", "ESTIMATED", "UNMAPPED"} else "UNMAPPED"
            loaded.append(
                StoredAsIfEvent(
                    year=row.year,
                    event_name=row.event_name,
                    occurrence_datetime=row.occurrence_datetime,
                    region=row.region,
                    peril=row.peril,
                    region_peril_key=row.region_peril_key,
                    ground_up_loss=row.raw_ground_up,
                    ldf=row.ldf,
                    pcs_id=row.pcs_id,
                    pcs_status=status,
                    industry_loss_m=row.industry_loss_m,
                )
            )
        return loaded


def save_as_if_burn_events(programme_id: str, events: list[StoredAsIfEvent]) -> None:
    """Replace this programme's as-if events. An empty list clears them."""
    with get_session() as db:
        db.query(AsIfBurnEventRecord).filter(AsIfBurnEventRecord.programme_id == programme_id).delete()
        for index, ev in enumerate(events):
            db.add(
                AsIfBurnEventRecord(
                    event_id=f"asif-{uuid.uuid4().hex[:12]}",
                    programme_id=programme_id,
                    sort_order=index,
                    year=ev.year,
                    event_name=ev.event_name,
                    occurrence_datetime=ev.occurrence_datetime,
                    pcs_id=ev.pcs_id,
                    pcs_status=ev.pcs_status,
                    region=ev.region,
                    peril=ev.peril,
                    region_peril_key=ev.region_peril_key,
                    industry_loss_m=ev.industry_loss_m,
                    raw_ground_up=ev.ground_up_loss,
                    ldf=ev.ldf,
                )
            )
        db.commit()
