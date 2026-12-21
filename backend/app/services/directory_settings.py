"""Desk directory: underwriters, pricing analysts, broker companies, and broker contacts.

Stored in desk_preferences under its own key. It never reads or writes AI provider settings.
When nothing has been saved, the lists are the distinct non-empty values already on contracts.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Literal

from pydantic import Field

from app.db.database import get_session
from app.db.models import ContractRecord, DeskPreferenceRecord
from app.models.common import CamelModel

DIRECTORY_PREF_KEY = "directory_settings"
_NAME_MAX = 120
_EMAIL_MAX = 200
_PHONE_MAX = 40
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^[0-9+().\-\s]{1,40}$")


class DirectoryEntry(CamelModel):
    id: str
    name: str


class BrokerContactEntry(CamelModel):
    id: str
    name: str
    company_id: str | None = None
    email: str | None = None
    phone: str | None = None


class DirectorySettings(CamelModel):
    underwriters: list[DirectoryEntry] = Field(default_factory=list)
    pricing_analysts: list[DirectoryEntry] = Field(default_factory=list)
    broker_companies: list[DirectoryEntry] = Field(default_factory=list)
    broker_contacts: list[BrokerContactEntry] = Field(default_factory=list)


class DirectorySettingsOut(DirectorySettings):
    source: Literal["saved", "bootstrap"]


class BrokerCompanyUpsert(CamelModel):
    name: str


class BrokerContactUpsert(CamelModel):
    name: str
    company_id: str | None = None
    company_name: str | None = None
    email: str | None = None
    phone: str | None = None


def _clean_name(value: str, *, label: str) -> str:
    name = (value or "").strip()
    if not name:
        raise ValueError(f"{label} name is required")
    if len(name) > _NAME_MAX:
        raise ValueError(f"{label} name must be at most {_NAME_MAX} characters")
    return name


def _clean_id(value: str, *, label: str) -> str:
    ident = (value or "").strip()
    if not _ID_RE.match(ident):
        raise ValueError(f"{label} id is invalid")
    return ident


def _clean_email(value: str | None) -> str | None:
    if value is None:
        return None
    email = value.strip()
    if not email:
        return None
    if len(email) > _EMAIL_MAX or not _EMAIL_RE.match(email):
        raise ValueError("Contact email is not a valid email address")
    return email


def _clean_phone(value: str | None) -> str | None:
    if value is None:
        return None
    phone = value.strip()
    if not phone:
        return None
    if not _PHONE_RE.match(phone):
        raise ValueError("Contact phone contains unsupported characters")
    return phone


def _unique_ids(entries: list[DirectoryEntry] | list[BrokerContactEntry], *, label: str) -> set[str]:
    ids: set[str] = set()
    for entry in entries:
        ident = entry.id.casefold()
        if ident in ids:
            raise ValueError(f"Duplicate {label} id '{entry.id}'")
        ids.add(ident)
    return ids


def _unique_names(entries: list[DirectoryEntry], *, label: str) -> None:
    seen: set[str] = set()
    _unique_ids(entries, label=label)
    for entry in entries:
        key = entry.name.casefold()
        if key in seen:
            raise ValueError(f"Duplicate {label} name '{entry.name}'")
        seen.add(key)


def _validate(doc: DirectorySettings) -> DirectorySettings:
    underwriters = [
        DirectoryEntry(id=_clean_id(row.id, label="Underwriter"), name=_clean_name(row.name, label="Underwriter"))
        for row in doc.underwriters
    ]
    analysts = [
        DirectoryEntry(id=_clean_id(row.id, label="Pricing analyst"), name=_clean_name(row.name, label="Pricing analyst"))
        for row in doc.pricing_analysts
    ]
    companies = [
        DirectoryEntry(id=_clean_id(row.id, label="Broker company"), name=_clean_name(row.name, label="Broker company"))
        for row in doc.broker_companies
    ]
    company_ids = {row.id for row in companies}
    contacts: list[BrokerContactEntry] = []
    for row in doc.broker_contacts:
        company_id = (row.company_id or "").strip() or None
        if company_id is not None:
            company_id = _clean_id(company_id, label="Broker company")
            if company_id not in company_ids:
                raise ValueError(f"Broker contact '{row.name}' is linked to an unknown company")
        contacts.append(
            BrokerContactEntry(
                id=_clean_id(row.id, label="Broker contact"),
                name=_clean_name(row.name, label="Broker contact"),
                company_id=company_id,
                email=_clean_email(row.email),
                phone=_clean_phone(row.phone),
            )
        )
    _unique_names(underwriters, label="underwriter")
    _unique_names(analysts, label="pricing analyst")
    _unique_names(companies, label="broker company")
    _unique_ids(contacts, label="broker contact")
    seen_contacts: set[tuple[str, str | None]] = set()
    for row in contacts:
        key = (row.name.casefold(), row.company_id)
        if key in seen_contacts:
            raise ValueError(f"Duplicate broker contact '{row.name}'")
        seen_contacts.add(key)
    return DirectorySettings(
        underwriters=underwriters,
        pricing_analysts=analysts,
        broker_companies=companies,
        broker_contacts=contacts,
    )


def _profile_text(raw: str | None, *keys: str) -> str:
    if not raw:
        return ""
    try:
        data = json.loads(raw)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _remember(bucket: dict[str, str], name: str) -> None:
    cleaned = name.strip()
    if not cleaned:
        return
    bucket.setdefault(cleaned.casefold(), cleaned)


def _slug_id(prefix: str, name: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "item"
    base = base[:48]
    candidate = f"{prefix}-{base}"
    n = 2
    while candidate.casefold() in used:
        candidate = f"{prefix}-{base}-{n}"
        n += 1
    used.add(candidate.casefold())
    return candidate


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _entries(prefix: str, names: dict[str, str]) -> list[DirectoryEntry]:
    used: set[str] = set()
    rows = [
        DirectoryEntry(id=_slug_id(prefix, name, used), name=name)
        for _, name in sorted(names.items(), key=lambda item: item[1].casefold())
    ]
    return rows


def bootstrap_directory_from_contracts(db) -> DirectorySettings:
    """Distinct non-empty names already stored on contracts. No invented people or firms."""
    underwriters: dict[str, str] = {}
    analysts: dict[str, str] = {}
    companies: dict[str, str] = {}
    # contact casefold -> (display name, broker names seen on the same contract)
    contacts: dict[str, tuple[str, set[str]]] = {}
    rows = db.query(ContractRecord).order_by(ContractRecord.programme_id).all()
    for rec in rows:
        _remember(underwriters, rec.underwriter or "")
        _remember(companies, rec.broker or "")
        _remember(analysts, _profile_text(rec.profile_json, "pricing_analyst", "pricingAnalyst"))
        _remember(companies, _profile_text(rec.profile_json, "placing_broker", "placingBroker"))
        _remember(companies, _profile_text(rec.profile_json, "closing_broker", "closingBroker"))
        contact = _profile_text(rec.profile_json, "broker_contact", "brokerContact")
        if not contact:
            continue
        key = contact.casefold()
        current = contacts.get(key)
        if current is None:
            contacts[key] = (contact, set())
            current = contacts[key]
        broker = (rec.broker or "").strip() or _profile_text(
            rec.profile_json, "placing_broker", "placingBroker", "closing_broker", "closingBroker"
        )
        if broker:
            current[1].add(broker)

    company_rows = _entries("br", companies)
    company_by_name = {row.name.casefold(): row.id for row in company_rows}
    used_contact_ids: set[str] = set()
    contact_rows: list[BrokerContactEntry] = []
    for _, (name, brokers) in sorted(contacts.items(), key=lambda item: item[1][0].casefold()):
        company_id = None
        if len(brokers) == 1:
            company_id = company_by_name.get(next(iter(brokers)).casefold())
        contact_rows.append(
            BrokerContactEntry(
                id=_slug_id("ct", name, used_contact_ids),
                name=name,
                company_id=company_id,
                email=None,
                phone=None,
            )
        )
    return DirectorySettings(
        underwriters=_entries("uw", underwriters),
        pricing_analysts=_entries("pa", analysts),
        broker_companies=company_rows,
        broker_contacts=contact_rows,
    )


def _load_saved(db) -> DirectorySettings | None:
    rec = db.get(DeskPreferenceRecord, DIRECTORY_PREF_KEY)
    if rec is None or not (rec.value_json or "").strip():
        return None
    try:
        raw = json.loads(rec.value_json)
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    raw.pop("source", None)
    try:
        return _validate(DirectorySettings(**raw))
    except Exception:
        return None


def _write(db, doc: DirectorySettings) -> None:
    payload = doc.model_dump_json(by_alias=True)
    rec = db.get(DeskPreferenceRecord, DIRECTORY_PREF_KEY)
    before = json.loads(rec.value_json) if rec is not None and rec.value_json else None
    if rec is None:
        rec = DeskPreferenceRecord(pref_key=DIRECTORY_PREF_KEY, value_json=payload)
        db.add(rec)
    else:
        rec.value_json = payload
    from app.services.audit_trail import record_settings_change

    record_settings_change(
        db,
        summary="Directory saved",
        before=before,
        after=json.loads(payload),
    )
    db.commit()


def _effective(db) -> tuple[DirectorySettings, Literal["saved", "bootstrap"]]:
    saved = _load_saved(db)
    if saved is not None:
        return saved, "saved"
    return bootstrap_directory_from_contracts(db), "bootstrap"


def get_directory() -> DirectorySettingsOut:
    with get_session() as db:
        doc, source = _effective(db)
        return DirectorySettingsOut(**doc.model_dump(), source=source)


def save_directory(doc: DirectorySettings) -> DirectorySettingsOut:
    cleaned = _validate(doc)
    with get_session() as db:
        _write(db, cleaned)
    return DirectorySettingsOut(**cleaned.model_dump(), source="saved")


def _find_named(rows: list[DirectoryEntry], name: str) -> DirectoryEntry | None:
    key = name.casefold()
    return next((row for row in rows if row.name.casefold() == key), None)


def upsert_broker_company(req: BrokerCompanyUpsert) -> DirectoryEntry:
    name = _clean_name(req.name, label="Broker company")
    with get_session() as db:
        doc, _source = _effective(db)
        existing = _find_named(doc.broker_companies, name)
        if existing is not None:
            _write(db, doc)
            return existing
        created = DirectoryEntry(id=_new_id("br"), name=name)
        doc.broker_companies.append(created)
        doc.broker_companies.sort(key=lambda row: row.name.casefold())
        _write(db, _validate(doc))
        return created


def upsert_broker_contact(req: BrokerContactUpsert) -> BrokerContactEntry:
    name = _clean_name(req.name, label="Broker contact")
    email = _clean_email(req.email)
    phone = _clean_phone(req.phone)
    with get_session() as db:
        doc, _source = _effective(db)
        company_id = (req.company_id or "").strip() or None
        company_name = (req.company_name or "").strip()
        if company_id:
            if not any(row.id == company_id for row in doc.broker_companies):
                raise ValueError("Broker contact is linked to an unknown company")
        elif company_name:
            company_name = _clean_name(company_name, label="Broker company")
            company = _find_named(doc.broker_companies, company_name)
            if company is None:
                company = DirectoryEntry(id=_new_id("br"), name=company_name)
                doc.broker_companies.append(company)
                doc.broker_companies.sort(key=lambda row: row.name.casefold())
            company_id = company.id

        match = next(
            (
                row
                for row in doc.broker_contacts
                if row.name.casefold() == name.casefold() and row.company_id == company_id
            ),
            None,
        )
        if match is not None:
            if email is not None:
                match.email = email
            if phone is not None:
                match.phone = phone
            _write(db, _validate(doc))
            return match
        created = BrokerContactEntry(
            id=_new_id("ct"),
            name=name,
            company_id=company_id,
            email=email,
            phone=phone,
        )
        doc.broker_contacts.append(created)
        doc.broker_contacts.sort(key=lambda row: row.name.casefold())
        _write(db, _validate(doc))
        return created
