"""Verisk / AIR Touchstone 2025 (v13.0), Touchstone Re (v13.0), CEDE & Synergy Studio adapter.

Implements:
1. Exact WCF SOAP 1.2 + WS-Addressing client for Touchstone & Touchstone Re v13.0
   (`https://[ServerHost]/FEP/AirServiceFacade.svc`) covering:
   - CEDE exposure import (`SubmitImportCede`)
   - Detailed Loss Analysis submission (`SubmitDetailedLossAnalysis`) with `FinancialPerspectives` bitmask
   - HPC activity polling (`GetActivity`)
   - Paginated event-level YELT/ELT extraction (`GetLossAnalysisEventResults`)
   - Touchstone -> Touchstone Re CLF/DLF workflow (`SubmitClfExport`, `SubmitImportClf`,
     `SubmitProgramAggregateLossAnalysis`, `SubmitPortfolioAggregateLossAnalysis`,
     `SubmitExportPortfolioDlfCsv`)
2. SQL Server query builders & normalizers for all five Verisk v13.0 databases:
   - `AIRExposure` (CEDE): `tExposureSet`, `tContract`, `tLayer`, `tLocation`, `tLocFeature`, `tLocTerm`
   - `AIRResults`: `tAnalysisResult`, `tLossAnalysisOption`, `t{ResultSID}_LOSS_ByEvent`, `t{ResultSID}_LOSS_AnnualEP`
   - `AIRCompanyLoss`: `tCompanyLossSet`, `tCompanyLossCatalog`, `tCompanyLossAssociation`
   - `AIRExposureRe`: `tReinsuranceProgram`, `tPortfolio`, `tPortfolioReinsuranceTreaty`
   - `AIRResultRe`: `t{ResultSID}_LOSS_ByReProgram`, `t{ResultSID}_LOSS_ByRePortfolio`, `t{ResultSID}_LOSS_ByReAnnualEP`
3. Verisk Synergy Studio v1.0.0 (2026) OAuth 2.0 Client Credentials token helper (`apicatalog.verisk.com`).
4. `VeriskTouchstoneAdapter` drop-in `CatModelAdapter` for `CatModelOrchestrator` (live when
   `VERISK_TOUCHSTONE_HOST` is configured, deterministic mock fallback when unset).
"""

from __future__ import annotations

import os
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntFlag
from pathlib import Path
from typing import Any, Iterable, Mapping

import httpx
import numpy as np
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from app.engine.sim_generator import RP_TO_ID, YeltTable
from app.exposure.edm_schema import ERT_PERILS, gross_tiv_column, net_tiv_column
from app.models.domain import BreadcrumbStep
from app.models.enums import SimSetFormat
from app.services.lineage import canonical_hash
from app.services.outbound_urls import check_outbound_url

# ── WCF SOAP 1.2 & WS-Addressing Namespaces ──

SOAP12_ENV_NS = "http://www.w3.org/2003/05/soap-envelope"
WSA_NS = "http://www.w3.org/2005/08/addressing"
AIR_COMMON_NS = "http://schemas.datacontract.org/2004/07/AIR.Services.Common.Api"
AIR_DATA_NS = "http://schemas.datacontract.org/2004/07/AIR.Services.Common.Data"

# Canonical WCF SOAP Action URIs from Touchstone & Touchstone Re v13.0 API Reference
SOAP_ACTIONS: dict[str, str] = {
    # Touchstone v13.0
    "GetBusinessUnits": "AIR.Services.SecurityService.Api/ISecurityService/GetBusinessUnits",
    "GetActivity": "AIR.Services.ActivityManagementService.Api/IActivityManagementService/GetActivity",
    "GetActivities": "AIR.Services.ActivityManagementService.Api/IActivityManagementService/GetActivities",
    "CancelActivity": "AIR.Services.ActivityManagementService.Api/IActivityManagementService/CancelActivity",
    "SubmitImportCede": "AIR.Services.DataImportService.Api/IDataImportService/SubmitImportCede",
    "SubmitImportOED": "AIR.Services.DataImportService.Api/IDataImportService/SubmitImportOED",
    "GetExposureSets": "AIR.Services.DataSourceManagementService.Api/IDataSourceManagementService/GetExposureSets",
    "SubmitDetailedLossAnalysis": "AIR.Services.LossAnalysisService.Api/ILossAnalysisService/SubmitDetailedLossAnalysis",
    "GetLossAnalysisEventResults": "AIR.Services.LossAnalysisService.Api/ILossAnalysisService/GetLossAnalysisEventResults",
    "GetLossAnalysisAnnualResults": "AIR.Services.LossAnalysisService.Api/ILossAnalysisService/GetLossAnalysisAnnualResults",
    "GetLossAnalysisSummaryResults": "AIR.Services.LossAnalysisService.Api/ILossAnalysisService/GetLossAnalysisSummaryResults",
    "SubmitLossAnalysisExport": "AIR.Services.DataExportService.Api/IDataExportService/SubmitLossAnalysisExport",
    "SubmitClfExport": "AIR.Services.DataExportService.Api/IDataExportService/SubmitClfExport",
    "ImportReinsuranceProgram": "AIR.Services.ReinsuranceManagementService.Api/IReinsuranceManagementService/ImportReinsuranceProgram",
    "SubmitExposureConcentrationAnalysis": "AIR.Services.ExposureConcentrationAnalysisService.Api/IExposureConcentrationAnalysisService/SubmitExposureConcentrationAnalysis",
    # Touchstone Re v13.0
    "SubmitImportClf": "AIR.Services.ReinsuranceDataImportService.Api/IReinsuranceDataImportService/SubmitImportClf",
    "GetCompanyLossSets": "AIR.Services.ReinsuranceCompanyLossSetManagementService.Api/IReinsuranceCompanyLossSetManagementService/GetCompanyLossSets",
    "SubmitProgramAggregateLossAnalysis": "AIR.Services.ReinsuranceAggregateLossAnalysisService.Api/IReinsuranceAggregateLossAnalysisService/SubmitProgramAggregateLossAnalysis",
    "SubmitPortfolioAggregateLossAnalysis": "AIR.Services.ReinsuranceAggregateLossAnalysisService.Api/IReinsuranceAggregateLossAnalysisService/SubmitPortfolioAggregateLossAnalysis",
    "SubmitExportPortfolioDlfCsv": "AIR.Services.DataExportService.Api/IDataExportService/SubmitExportPortfolioDlfCsv",
}


class FinancialPerspective(IntFlag):
    """Exact `AIR.Services.Common.Data.FinancialPerspectives` bitmask (Touchstone v13.0)."""

    GROUND_UP = 1
    GROSS = 2
    RETAINED = 4
    GROSS_PRE_LAYER = 8
    NET_PRE_CATASTROPHE = 16
    NET_POST_CATASTROPHE = 32
    GROSS_LESS_PRE_CAT_NET = 64
    GROSS_LESS_POST_CAT_NET = 128
    POST_CAT_NET_LESS_PRE_CAT_NET = 256
    TREATY = 512
    ALL = -1


# Exact `AIR.Services.Common.Data.PerilSetCode` 25-bit integer bitmask (Touchstone v13.0)
class AirPerilBit(IntFlag):
    """Exact powers-of-two bitmask from `AIRReference.dbo.tPerilSet` / `AIR.Services.Common.Data.PerilSetCode`."""

    TC = 1          # Tropical Cyclone (Wind)
    ST = 2          # Severe Thunderstorm
    EQ = 4          # Earthquake Shake
    FF = 8          # Fire Following Earthquake
    CF = 16         # Coastal Flood
    TR = 32         # Terrorism
    WS = 64         # Winter Storm
    SL = 128        # Sprinkler Leakage (EQ)
    SU = 256        # Storm Surge
    WF = 512        # Wildfire / Bushfire
    AG = 1024       # Multi-Peril Crop
    IF = 2048       # Inland Flood
    PF = 4096       # Precipitation Flood
    TS = 8192       # Tsunami
    PN = 16384      # Pandemic Flu
    CH = 32768      # Crop Hail
    NC = 65536      # Non-CAT
    LS = 131072     # Landslide
    HL = 1048576    # Hail
    TD = 2097152    # Tornado
    LQ = 4194304    # Liquefaction
    SLW = 8388608   # Straight-Line Winds
    SM = 16777216   # Smoke


# Map each Kraken ERT peril prefix to the AIR `PerilSetCode` bits that cover it
ERT_PERIL_TO_AIR_BITS: dict[str, int] = {
    "EQ": int(AirPerilBit.EQ | AirPerilBit.FF | AirPerilBit.SL | AirPerilBit.TS | AirPerilBit.LQ),
    "WS": int(AirPerilBit.TC | AirPerilBit.WS | AirPerilBit.SU),
    "WT": int(AirPerilBit.WS),
    "CS": int(AirPerilBit.ST | AirPerilBit.HL | AirPerilBit.TD | AirPerilBit.SLW),
    "FL": int(AirPerilBit.CF | AirPerilBit.IF | AirPerilBit.PF),
    "FR": int(AirPerilBit.WF | AirPerilBit.SM),
    "TR": int(AirPerilBit.TR),
}

EC_LOCATION_PERSPECTIVE_COLUMNS: frozenset[str] = frozenset(
    {"ExposedGroundUp", "ExposedGross", "ExposedPreCATNet", "ExposedPostCATNet"}
)


def air_peril_set_covers(peril_set_code: int | None, ert_peril: str) -> bool:
    """True when an AIR `PerilSetCode` integer bitmask covers the given Kraken ERT peril (`EQ/WS/CS/FL/FR/TR`)."""
    if peril_set_code is None:
        return True
    code = int(peril_set_code)
    if code == -1:  # AllLicensedPerils
        return True
    bits = ERT_PERIL_TO_AIR_BITS.get(ert_peril.strip().upper(), 0)
    return bool(code & bits) if bits else False


# Mapping from AIR PerilSetCode / peril code strings to Kraken canonical region-peril / ERT peril prefixes
AIR_PERIL_CODE_TO_ERT: dict[str, str] = {
    "EQ": "EQ",
    "WS": "WS",
    "TC": "WS",
    "HU": "WS",
    "WT": "WT",
    "ST": "CS",
    "SCS": "CS",
    "CS": "CS",
    "FL": "FL",
    "WF": "FR",
    "FR": "FR",
    "TR": "TR",
}

AIR_RESULT_PERSPECTIVE_COLUMNS: frozenset[str] = frozenset(
    {
        "GroundUpLoss",
        "RetainedLoss",
        "PreLayerGrossLoss",
        "GrossLoss",
        "NetOfPreCATLoss",
        "PostCATNetLoss",
        "TotalPerRiskReRecoveryLoss",
    }
)

TSRE_RESULT_PERSPECTIVE_COLUMNS: frozenset[str] = frozenset(
    {
        "TreatyLoss100Participation",
        "TreatyLossGrossParticipation",
        "TreatyLossNetParticipation",
        "TreatyLossPlacedAmount",
        "TreatyFinalNetLoss100Participation",
        "TreatyFinalNetLossGrossParticipation",
        "TreatyFinalNetLossNetParticipation",
    }
)


@dataclass(frozen=True)
class TouchstoneConfig:
    """Connection settings for Verisk Touchstone / Touchstone Re v13.0 and Synergy Studio."""

    host: str = ""
    endpoint_path: str = "/FEP/AirServiceFacade.svc"
    business_unit_sid: int = 1
    sql_instance_sid: int = 1
    license_uid: str = ""
    product: str = "Touchstone"
    verify_ssl: bool = True
    timeout_s: float = 60.0
    poll_interval_s: float = 5.0
    max_poll_s: float = 1800.0
    # Optional Synergy Studio v1.0.0 OAuth 2.0 Client Credentials
    synergy_token_url: str = ""
    synergy_client_id: str = ""
    synergy_client_secret: str = ""
    synergy_scope: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> TouchstoneConfig:
        src = os.environ if env is None else env
        return cls(
            host=(src.get("VERISK_TOUCHSTONE_HOST") or "").strip(),
            endpoint_path=(src.get("VERISK_TOUCHSTONE_ENDPOINT_PATH") or "/FEP/AirServiceFacade.svc").strip(),
            business_unit_sid=int((src.get("VERISK_TOUCHSTONE_BUSINESS_UNIT_SID") or "1").strip() or "1"),
            sql_instance_sid=int((src.get("VERISK_TOUCHSTONE_SQL_INSTANCE_SID") or "1").strip() or "1"),
            license_uid=(src.get("VERISK_TOUCHSTONE_LICENSE_UID") or "").strip(),
            product=(src.get("VERISK_TOUCHSTONE_PRODUCT") or "Touchstone").strip() or "Touchstone",
            verify_ssl=(src.get("VERISK_TOUCHSTONE_VERIFY_SSL") or "true").strip().lower() not in ("0", "false", "no"),
            timeout_s=float((src.get("VERISK_TOUCHSTONE_TIMEOUT_S") or "60").strip() or "60"),
            synergy_token_url=(src.get("VERISK_SYNERGY_TOKEN_URL") or "").strip(),
            synergy_client_id=(src.get("VERISK_SYNERGY_CLIENT_ID") or "").strip(),
            synergy_client_secret=(src.get("VERISK_SYNERGY_CLIENT_SECRET") or "").strip(),
            synergy_scope=(src.get("VERISK_SYNERGY_SCOPE") or "").strip(),
        )

    @property
    def is_live_configured(self) -> bool:
        return bool(self.host)

    @property
    def service_url(self) -> str:
        clean_host = self.host.rstrip("/")
        if not clean_host.startswith(("http://", "https://")):
            clean_host = f"https://{clean_host}"
        path = self.endpoint_path if self.endpoint_path.startswith("/") else f"/{self.endpoint_path}"
        return f"{clean_host}{path}"


# ── SOAP 1.2 Envelope Builder & Live Client ──


def _append_xml_fields(parent: ET.Element, fields: Mapping[str, Any]) -> None:
    for key, val in fields.items():
        if val is None:
            continue
        child = ET.SubElement(parent, key)
        if isinstance(val, Mapping):
            _append_xml_fields(child, val)
        elif isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, Mapping):
                    item_el = ET.SubElement(child, "Item")
                    _append_xml_fields(item_el, item)
                else:
                    item_el = ET.SubElement(child, "Value")
                    item_el.text = str(item)
        elif isinstance(val, bool):
            child.text = "true" if val else "false"
        else:
            child.text = str(val)


def build_soap12_envelope(
    *,
    action: str,
    to_url: str,
    operation: str,
    request_fields: Mapping[str, Any],
    cfg: TouchstoneConfig,
    request_uid: str | None = None,
) -> bytes:
    """Build a SOAP 1.2 + WS-Addressing envelope matching Touchstone v13.0 `wsHttpBinding`."""
    env = ET.Element(f"{{{SOAP12_ENV_NS}}}Envelope")
    header = ET.SubElement(env, f"{{{SOAP12_ENV_NS}}}Header")
    act_el = ET.SubElement(header, f"{{{WSA_NS}}}Action")
    act_el.set(f"{{{SOAP12_ENV_NS}}}mustUnderstand", "1")
    act_el.text = action
    to_el = ET.SubElement(header, f"{{{WSA_NS}}}To")
    to_el.set(f"{{{SOAP12_ENV_NS}}}mustUnderstand", "1")
    to_el.text = to_url

    body = ET.SubElement(env, f"{{{SOAP12_ENV_NS}}}Body")
    op_el = ET.SubElement(body, operation)
    req_el = ET.SubElement(op_el, "request")

    common_header = {
        "BusinessUnitSid": cfg.business_unit_sid,
        "SqlInstanceSid": cfg.sql_instance_sid,
        "LicenseUid": cfg.license_uid or None,
        "Product": cfg.product,
        "RequestUid": request_uid or str(uuid.uuid4()),
    }
    _append_xml_fields(req_el, common_header)
    _append_xml_fields(req_el, request_fields)
    return ET.tostring(env, encoding="utf-8", xml_declaration=True)


def parse_soap_value(xml_bytes: bytes, tag_suffix: str) -> str | None:
    """Extract the first text node whose local XML tag matches `tag_suffix`."""
    root = ET.fromstring(xml_bytes)
    for elem in root.iter():
        local = elem.tag.split("}", 1)[-1]
        if local == tag_suffix and elem.text is not None:
            return elem.text.strip()
    return None


@dataclass
class DetailedLossAnalysisParams:
    """Typed Touchstone v13.0 `DetailedLossAnalysisOptions` parameters."""

    exposure_target: str
    event_set_standard_name: str
    currency: str = "USD"
    enable_demand_surge: bool = True
    enable_correlation: bool = True
    apply_deductible_before_limit: bool = False
    apply_disaggregation: bool = True
    base_analysis_sid: int | None = None
    perspectives: FinancialPerspective = (
        FinancialPerspective.GROUND_UP | FinancialPerspective.GROSS | FinancialPerspective.NET_POST_CATASTROPHE
    )
    extra_options: dict[str, Any] = field(default_factory=dict)

    def to_request_dict(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "ExposureTarget": self.exposure_target,
            "EventSetStandardName": self.event_set_standard_name,
            "Currency": self.currency,
            "EnableDemandSurge": self.enable_demand_surge,
            "EnableCorrelation": self.enable_correlation,
            "ApplyDeductibleBeforeLimit": self.apply_deductible_before_limit,
            "ApplyDisaggregation": self.apply_disaggregation,
            "FinancialPerspectives": int(self.perspectives),
        }
        if self.base_analysis_sid is not None:
            opts["BaseAnalysisSID"] = int(self.base_analysis_sid)
        opts.update(self.extra_options)
        return {"DetailedLossAnalysisOptions": opts}


class VeriskTouchstoneClient:
    """HTTP/SOAP 1.2 client for Verisk Touchstone & Touchstone Re v13.0 WCF services."""

    def __init__(self, cfg: TouchstoneConfig, *, http_client: httpx.Client | None = None) -> None:
        self.cfg = cfg
        self._http = http_client

    def call(self, operation: str, request_fields: Mapping[str, Any]) -> bytes:
        if not self.cfg.is_live_configured:
            raise RuntimeError(
                "VERISK_TOUCHSTONE_HOST is not configured. Set VERISK_TOUCHSTONE_HOST to invoke live Touchstone APIs."
            )
        action = SOAP_ACTIONS.get(operation)
        if not action:
            raise ValueError(f"Unsupported Touchstone SOAP operation: {operation}")
        payload = build_soap12_envelope(
            action=action,
            to_url=self.cfg.service_url,
            operation=operation,
            request_fields=request_fields,
            cfg=self.cfg,
        )
        headers = {
            "Content-Type": f'application/soap+xml; charset=utf-8; action="{action}"',
        }
        if self._http is not None:
            resp = self._http.post(self.cfg.service_url, content=payload, headers=headers, timeout=self.cfg.timeout_s)
            resp.raise_for_status()
            return resp.content
        # Checked again here, with a name lookup, because this is the address that is called.
        check_outbound_url(self.cfg.service_url, field="airHost", allow_internal=True)
        with httpx.Client(
            verify=self.cfg.verify_ssl, timeout=self.cfg.timeout_s, follow_redirects=False
        ) as client:
            resp = client.post(self.cfg.service_url, content=payload, headers=headers)
            resp.raise_for_status()
            return resp.content

    def submit_import_cede(
        self,
        *,
        destination_server: str,
        destination_database: str,
        exposure_set_name: str,
        currency: str = "USD",
        preserve_geocode: bool = True,
    ) -> str:
        xml_bytes = self.call(
            "SubmitImportCede",
            {
                "ImportOptions": {
                    "DestinationServer": destination_server,
                    "DestinationDatabase": destination_database,
                    "DestinationExposureSetName": exposure_set_name,
                    "Currency": currency,
                    "Geocoder": "AIRGeocoder",
                    "PreserveGeocode": preserve_geocode,
                }
            },
        )
        return parse_soap_value(xml_bytes, "ActivitySid") or parse_soap_value(xml_bytes, "ActivityUid") or ""

    def submit_detailed_loss_analysis(self, params: DetailedLossAnalysisParams) -> tuple[str, str]:
        xml_bytes = self.call("SubmitDetailedLossAnalysis", params.to_request_dict())
        activity_sid = parse_soap_value(xml_bytes, "ActivitySid") or ""
        analysis_sid = parse_soap_value(xml_bytes, "AnalysisSid") or ""
        return activity_sid, analysis_sid

    def get_activity_status(self, activity_sid: str) -> str:
        xml_bytes = self.call("GetActivity", {"ActivitySid": activity_sid})
        return parse_soap_value(xml_bytes, "Status") or parse_soap_value(xml_bytes, "ActivityStatus") or "Unknown"

    def get_loss_analysis_event_results_page(
        self,
        *,
        analysis_sid: int,
        page_number: int = 1,
        page_size: int = 50_000,
        peril_filter: str | None = None,
        catalog_type: str = "AllTypes",
    ) -> bytes:
        req: dict[str, Any] = {
            "AnalysisSid": int(analysis_sid),
            "CatalogType": catalog_type,
            "PagingInfo": {"PageNumber": int(page_number), "PageSize": int(page_size)},
        }
        if peril_filter:
            req["PerilFilter"] = peril_filter
        return self.call("GetLossAnalysisEventResults", req)

    def submit_clf_export(self, *, analysis_sid: int, destination_folder: str, destination_file: str) -> str:
        xml_bytes = self.call(
            "SubmitClfExport",
            {
                "ExportOptions": {
                    "AnalysisSid": int(analysis_sid),
                    "DestinationFolder": destination_folder,
                    "DestinationFileName": destination_file,
                }
            },
        )
        return parse_soap_value(xml_bytes, "ActivitySid") or ""

    def import_reinsurance_program_rpx(
        self,
        *,
        rpx_file_path: str,
        program_name: str,
        exposure_set_name: str | None = None,
    ) -> str:
        """Import a Verisk `.rpx` reinsurance program definition into Touchstone (`ImportReinsuranceProgram`)."""
        opts: dict[str, Any] = {
            "FilePath": rpx_file_path,
            "ReinsuranceProgramName": program_name,
        }
        if exposure_set_name:
            opts["ExposureSetName"] = exposure_set_name
        xml_bytes = self.call("ImportReinsuranceProgram", {"ImportOptions": opts})
        return parse_soap_value(xml_bytes, "ReinsuranceProgramSid") or parse_soap_value(xml_bytes, "ActivitySid") or ""

    def submit_exposure_concentration_analysis(
        self,
        *,
        exposure_target: str,
        currency: str = "USD",
        perspectives: FinancialPerspective = (
            FinancialPerspective.GROUND_UP
            | FinancialPerspective.GROSS
            | FinancialPerspective.NET_PRE_CATASTROPHE
            | FinancialPerspective.NET_POST_CATASTROPHE
        ),
    ) -> tuple[str, str]:
        """Submit a Touchstone Exposure Concentration analysis producing `t{ResultSID}_EC_ByLocation`."""
        xml_bytes = self.call(
            "SubmitExposureConcentrationAnalysis",
            {
                "ExposureConcentrationOptions": {
                    "ExposureTarget": exposure_target,
                    "Currency": currency,
                    "FinancialPerspectives": int(perspectives),
                }
            },
        )
        activity_sid = parse_soap_value(xml_bytes, "ActivitySid") or ""
        analysis_sid = parse_soap_value(xml_bytes, "AnalysisSid") or ""
        return activity_sid, analysis_sid

    def submit_import_clf(
        self,
        *,
        clf_file_path: str,
        company_loss_set_name: str,
        currency: str = "USD",
    ) -> str:
        """Import a `.clf` results-only Company Loss File into Touchstone Re (`SubmitImportClf`)."""
        xml_bytes = self.call(
            "SubmitImportClf",
            {
                "ImportOptions": {
                    "FilePath": clf_file_path,
                    "CompanyLossSetName": company_loss_set_name,
                    "Currency": currency,
                }
            },
        )
        return parse_soap_value(xml_bytes, "ActivitySid") or ""


# ── Verisk Synergy Studio v1.0.0 OAuth 2.0 Client Credentials Helper ──


class SynergyStudioAuthClient:
    """OAuth 2.0 Client Credentials token manager for Verisk API Catalog / Synergy Studio."""

    def __init__(self, cfg: TouchstoneConfig, *, http_client: httpx.Client | None = None) -> None:
        self.cfg = cfg
        self._http = http_client
        self._token: str | None = None
        self._expires_at: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(self.cfg.synergy_token_url and self.cfg.synergy_client_id and self.cfg.synergy_client_secret)

    def get_access_token(self) -> str:
        now = time.monotonic()
        if self._token and now < self._expires_at - 60.0:
            return self._token
        if not self.is_configured:
            raise RuntimeError("Verisk Synergy Studio OAuth2 credentials are not configured.")
        form = {
            "grant_type": "client_credentials",
            "client_id": self.cfg.synergy_client_id,
            "client_secret": self.cfg.synergy_client_secret,
        }
        if self.cfg.synergy_scope:
            form["scope"] = self.cfg.synergy_scope
        if self._http is not None:
            resp = self._http.post(self.cfg.synergy_token_url, data=form, timeout=self.cfg.timeout_s)
            resp.raise_for_status()
            body = resp.json()
        else:
            check_outbound_url(self.cfg.synergy_token_url, field="synergyTokenUrl", allow_internal=True)
            with httpx.Client(
                verify=self.cfg.verify_ssl, timeout=self.cfg.timeout_s, follow_redirects=False
            ) as client:
                resp = client.post(self.cfg.synergy_token_url, data=form)
                resp.raise_for_status()
                body = resp.json()
        token = str(body["access_token"])
        ttl = float(body.get("expires_in", 3600))
        self._token = token
        self._expires_at = now + ttl
        return token


# ── SQL Server Schema Query Builders (CEDE, AIRResults, AIRCompanyLoss, AIRResultRe) ──


def _validate_positive_int(value: int, name: str) -> int:
    iv = int(value)
    if iv <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return iv


def build_cede_location_sql(
    *,
    exposure_set_sid: int | None = None,
    include_loc_features: bool = True,
) -> tuple[str, list[Any]]:
    """Build parameterized SQL Server query extracting CEDE exposure locations from `AIRExposure`."""
    feature_cols = (
        ", f.BuildingConditionCode, f.WallCode, f.RoofFireRatingCode, f.RoofHailImpactResistanceCode, "
        "f.WindowProtectionCode, f.IsFireSprinklerAvailable, f.BaseFloodElevation, f.DefensibleSpace"
        if include_loc_features
        else ""
    )
    feature_join = "LEFT JOIN dbo.tLocFeature f WITH (NOLOCK) ON f.LocationSID = l.LocationSID" if include_loc_features else ""
    where_clause = "WHERE l.ExposureSetSID = ?" if exposure_set_sid is not None else ""
    params: list[Any] = [_validate_positive_int(exposure_set_sid, "exposure_set_sid")] if exposure_set_sid is not None else []
    sql = f"""
SELECT
    es.ExposureSetSID,
    es.ExposureSetName,
    c.ContractSID,
    c.ContractID,
    c.PerilSetCode,
    c.CurrencyCode,
    l.LocationSID,
    l.LocationID,
    l.Latitude,
    l.Longitude,
    l.CountryCode,
    l.AreaCode,
    l.AreaName,
    l.SubareaCode,
    l.SubareaName,
    l.PostalCode,
    l.TotalReplacementValue,
    l.ReplacementValueA,
    l.ReplacementValueB,
    l.ReplacementValueC,
    l.ReplacementValueD,
    l.AIROccupancyCode,
    l.AIRConstructionCodeA,
    l.YearBuilt,
    l.Stories{feature_cols}
FROM dbo.tLocation l WITH (NOLOCK)
INNER JOIN dbo.tContract c WITH (NOLOCK) ON c.ContractSID = l.ContractSID
INNER JOIN dbo.tExposureSet es WITH (NOLOCK) ON es.ExposureSetSID = l.ExposureSetSID
{feature_join}
{where_clause}
ORDER BY l.ExposureSetSID, l.LocationSID
""".strip()
    return sql, params


def build_touchstone_result_metadata_sql(result_sid: int) -> tuple[str, list[Any]]:
    """Query `AIRResults.dbo.tAnalysisResult` + `dbo.tLossAnalysisOption` for Cat Model Recipe breadcrumbs."""
    sid = _validate_positive_int(result_sid, "result_sid")
    sql = """
SELECT
    ar.ResultSID,
    ar.AnalysisName,
    ar.AnalysisTypeCode,
    ar.CurrencyCode,
    ar.CurrencyExchangeRateSet,
    ar.CompletedDate,
    ar.AnalysisUID,
    opt.PerilSetCode,
    opt.EventSetSID,
    opt.EventSet,
    opt.EventSetStandardName,
    opt.EventSetProductVersion,
    opt.AnalysisProductVersion,
    opt.DemandSurgeOptionCode,
    opt.EnableCorrelation,
    opt.ApplyDisaggregation,
    opt.ApplyDeductibleBeforeLimit,
    opt.BaseAnalysisSID
FROM dbo.tAnalysisResult ar WITH (NOLOCK)
LEFT JOIN dbo.tLossAnalysisOption opt WITH (NOLOCK) ON opt.ResultSID = ar.ResultSID
WHERE ar.ResultSID = ?
""".strip()
    return sql, [sid]


def build_touchstone_yelt_sql(
    result_sid: int,
    *,
    perspective_column: str = "GrossLoss",
    catalog_type_code: str | None = "STC",
) -> tuple[str, list[Any]]:
    """Build SQL Server query reading `AIRResults.dbo.t{ResultSID}_LOSS_ByEvent` into YELT rows."""
    sid = _validate_positive_int(result_sid, "result_sid")
    if perspective_column not in AIR_RESULT_PERSPECTIVE_COLUMNS:
        raise ValueError(
            f"Unsupported AIRResults perspective column {perspective_column!r}. "
            f"Allowed: {sorted(AIR_RESULT_PERSPECTIVE_COLUMNS)}"
        )
    table = f"dbo.t{sid}_LOSS_ByEvent"
    params: list[Any] = []
    where_parts = [f"{perspective_column} > 0"]
    if catalog_type_code:
        where_parts.append("CatalogTypeCode = ?")
        params.append(catalog_type_code)
    sql = f"""
SELECT
    YearID,
    EventID,
    ModelCode,
    PerilSetCode,
    {perspective_column} AS LossAmount
FROM {table} WITH (NOLOCK)
WHERE {' AND '.join(where_parts)}
ORDER BY YearID, EventID
""".strip()
    return sql, params


def build_touchstone_re_yelt_sql(
    result_sid: int,
    *,
    level: str = "program",
    perspective_column: str = "TreatyLoss100Participation",
    target_sid: int | None = None,
    catalog_type_code: str | None = "STC",
) -> tuple[str, list[Any]]:
    """Build SQL Server query reading `AIRResultRe.dbo.t{ResultSID}_LOSS_ByReProgram` or `ByRePortfolio`."""
    sid = _validate_positive_int(result_sid, "result_sid")
    if perspective_column not in TSRE_RESULT_PERSPECTIVE_COLUMNS:
        raise ValueError(
            f"Unsupported AIRResultRe perspective column {perspective_column!r}. "
            f"Allowed: {sorted(TSRE_RESULT_PERSPECTIVE_COLUMNS)}"
        )
    if level == "program":
        table = f"dbo.t{sid}_LOSS_ByReProgram"
        target_col = "ReProgramSID"
    elif level == "portfolio":
        table = f"dbo.t{sid}_LOSS_ByRePortfolio"
        target_col = "PortfolioSID"
    else:
        raise ValueError(f"level must be 'program' or 'portfolio', got {level!r}")

    params: list[Any] = []
    where_parts = [f"{perspective_column} > 0"]
    if catalog_type_code:
        where_parts.append("CatalogTypeCode = ?")
        params.append(catalog_type_code)
    if target_sid is not None:
        where_parts.append(f"{target_col} = ?")
        params.append(_validate_positive_int(target_sid, "target_sid"))
    sql = f"""
SELECT
    YearID,
    EventID,
    DayID,
    ModelCode,
    PerilSetCode,
    {target_col} AS TargetSID,
    {perspective_column} AS LossAmount
FROM {table} WITH (NOLOCK)
WHERE {' AND '.join(where_parts)}
ORDER BY YearID, DayID, EventID
""".strip()
    return sql, params


def build_company_loss_catalog_sql(company_loss_set_sid: int) -> tuple[str, list[Any]]:
    """Query `AIRCompanyLoss.dbo.tCompanyLossCatalog` for exact trial counts (`YearCount`) & model metadata."""
    sid = _validate_positive_int(company_loss_set_sid, "company_loss_set_sid")
    sql = """
SELECT
    CompanyLossCatalogSID,
    CompanyLossSetSID,
    ModelVersion,
    ModelCode,
    YearMax,
    YearCount,
    EventMax,
    EventCount,
    PerilSetCode,
    DemandSurge,
    CurrencyCode,
    FinancialPerspectiveCode,
    TableName
FROM dbo.tCompanyLossCatalog WITH (NOLOCK)
WHERE CompanyLossSetSID = ?
ORDER BY CompanyLossCatalogSID
""".strip()
    return sql, [sid]


def build_ec_by_location_sql(
    result_sid: int,
    *,
    perspective_column: str = "ExposedPreCATNet",
) -> tuple[str, list[Any]]:
    """Query Touchstone's built-in `AIRResults.dbo.t{ResultSID}_EC_ByLocation` table.

    `ExposedPreCATNet` is Touchstone's direct native analog to RMS `EXPLIM_NET` (after
    location terms, contract layers/sublimits, facultative, per-risk, quota share & surplus).
    """
    sid = _validate_positive_int(result_sid, "result_sid")
    if perspective_column not in EC_LOCATION_PERSPECTIVE_COLUMNS:
        raise ValueError(
            f"Unsupported EC_ByLocation perspective {perspective_column!r}. "
            f"Allowed: {sorted(EC_LOCATION_PERSPECTIVE_COLUMNS)}"
        )
    table = f"dbo.t{sid}_EC_ByLocation"
    sql = f"""
SELECT
    ec.ExposureDataSourceSID,
    ec.LocationSID,
    ec.PerilSetCode,
    ec.TotalReplacementValue,
    ec.ExposedGroundUp,
    ec.ExposedGross,
    ec.ExposedPreCATNet,
    ec.ExposedPostCATNet,
    ec.{perspective_column} AS NetExposedLimit
FROM {table} ec WITH (NOLOCK)
WHERE ec.TotalReplacementValue > 0 OR ec.{perspective_column} > 0
ORDER BY ec.LocationSID, ec.PerilSetCode
""".strip()
    return sql, []


def build_cede_financial_terms_sql(exposure_set_sid: int | None = None) -> dict[str, tuple[str, list[Any]]]:
    """Return parameterized SQL queries for `tLocTerm`, `tLayer`, and `tLayerCondition` + xref.

    Used together with `build_cede_location_sql()` to compute location-level Net Exposed Limit
    (`{PERIL}_EXPLIM_NET`) directly from raw `AIRExposure` CEDE tables without an EC run.
    """
    has_es = exposure_set_sid is not None
    params = [_validate_positive_int(exposure_set_sid, "exposure_set_sid")] if has_es else []
    es_where = "WHERE c.ExposureSetSID = ?" if has_es else ""

    loc_term_sql = f"""
SELECT
    lt.LocTermSID, lt.LocationSID, lt.ContractSID, lt.PerilSetCode,
    lt.LimitTypeCode, lt.Limit1, lt.Limit2, lt.Limit3, lt.Limit4,
    lt.DeductibleTypeCode, lt.Deductible1, lt.Deductible2, lt.Deductible3, lt.Deductible4,
    lt.CededAmount, lt.Participation1, lt.Participation2,
    lt.MinimumDeductible, lt.MaximumDeductible, lt.AggregateLimit, lt.AggregateDeductible
FROM dbo.tLocTerm lt WITH (NOLOCK)
INNER JOIN dbo.tContract c WITH (NOLOCK) ON c.ContractSID = lt.ContractSID
{es_where}
""".strip()

    layer_sql = f"""
SELECT
    ly.LayerSID, ly.ContractSID, ly.LayerID, ly.PerilSetCode,
    ly.OccLimitTypeCode, ly.OccTotalLimit, ly.OccParticipation,
    ly.OccParticipationPercent, ly.OccTotalParticipation,
    ly.AttachmentPoint, ly.DeductibleTypeCode, ly.Deductible1, ly.Deductible2,
    ly.AggregateLimit, ly.AggregateAttachmentPoint, ly.AggregateDeductible
FROM dbo.tLayer ly WITH (NOLOCK)
INNER JOIN dbo.tContract c WITH (NOLOCK) ON c.ContractSID = ly.ContractSID
{es_where}
""".strip()

    cond_sql = f"""
SELECT
    x.LocationSID, x.LocTermSID, lc.LayerConditionSID, lc.ContractSID, lc.PerilSetCode,
    lc.LayerConditionTypeCode, lc.OccLimitTypeCode,
    lc.OccLimit1, lc.OccLimit2, lc.OccLimit3, lc.OccLimit4,
    lc.Deductible1, lc.Attachment1, lc.InuringSequenceNumber
FROM dbo.tLayerConditionLocationXref x WITH (NOLOCK)
INNER JOIN dbo.tLayerCondition lc WITH (NOLOCK) ON lc.LayerConditionSID = x.LayerConditionSID
INNER JOIN dbo.tContract c WITH (NOLOCK) ON c.ContractSID = lc.ContractSID
{es_where}
""".strip()

    return {
        "loc_terms": (loc_term_sql, list(params)),
        "layers": (layer_sql, list(params)),
        "layer_conditions": (cond_sql, list(params)),
    }


def _resolve_air_amount(value: Any, base_tiv: float) -> float:
    """Resolve Verisk CEDE value convention: values <= 1.0 are percentages of `base_tiv`; > 1.0 are dollars."""
    if value is None:
        return 0.0
    v = float(value)
    if v <= 0.0:
        return 0.0
    if v <= 1.0:
        return v * max(0.0, float(base_tiv))
    return v


def _resolve_air_share(value: Any, default: float = 1.0) -> float:
    """Resolve Verisk CEDE participation/cession fraction (0..1; values > 1 treated as 0..100%)."""
    if value is None:
        return default
    v = float(value)
    if v <= 0.0:
        return default
    if v <= 1.0:
        return v
    return min(1.0, v / 100.0)


def _location_coverage_tivs(row: Mapping[str, Any]) -> tuple[float, float, float, float, float]:
    """Compute `(covA, covB, covC, covD_annualized, total_trv)` matching `AIRExposure.dbo.tLocation`."""
    cov_a = max(0.0, float(row.get("ReplacementValueA") or 0.0))
    cov_b = max(0.0, float(row.get("ReplacementValueB") or 0.0))
    cov_c = max(0.0, float(row.get("ReplacementValueC") or 0.0))
    raw_d = max(0.0, float(row.get("ReplacementValueD") or 0.0))
    days = float(row.get("ReplacementValueDaysCovered") or 0.0)
    cov_d = raw_d if days <= 0.0 else (365.0 * raw_d) / days
    sum_cov = cov_a + cov_b + cov_c + cov_d
    trv = float(row.get("TotalReplacementValue") or 0.0)
    if trv <= 0.0:
        trv = sum_cov
    elif sum_cov <= 0.0:
        cov_a = trv
    return cov_a, cov_b, cov_c, cov_d, trv


def _apply_loc_term_to_tiv(
    covs: tuple[float, float, float, float, float],
    term: Mapping[str, Any] | None,
) -> float:
    """Apply `tLocTerm` deductibles, limits, participation, and facultative cession to location TIV."""
    cov_a, cov_b, cov_c, cov_d, trv = covs
    if trv <= 0.0:
        return 0.0
    if term is None:
        return trv

    ded_type = str(term.get("DeductibleTypeCode") or "N").strip().upper()
    lim_type = str(term.get("LimitTypeCode") or "N").strip().upper()

    # 1. Deductibles (`<= 1.0` = % of coverage/site TIV; `> 1.0` = dollar amount)
    c_vals = [cov_a, cov_b, cov_c, cov_d]
    if ded_type == "C":
        deds = [
            _resolve_air_amount(term.get(f"Deductible{i + 1}"), c_vals[i])
            for i in range(4)
        ]
        net_covs = [max(0.0, c_vals[i] - deds[i]) for i in range(4)]
        after_ded = sum(net_covs)
    elif ded_type in ("S", "CT", "AA"):
        ded = _resolve_air_amount(term.get("Deductible1"), trv)
        after_ded = max(0.0, trv - ded)
        scale = (after_ded / trv) if trv > 0.0 else 0.0
        net_covs = [c * scale for c in c_vals]
    elif ded_type == "CB":
        abc = cov_a + cov_b + cov_c
        ded = _resolve_air_amount(term.get("Deductible1"), abc)
        net_abc = max(0.0, abc - ded)
        scale_abc = (net_abc / abc) if abc > 0.0 else 0.0
        net_covs = [cov_a * scale_abc, cov_b * scale_abc, cov_c * scale_abc, cov_d]
        after_ded = net_abc + cov_d
    elif ded_type == "PL":
        pct = float(term.get("Deductible1") or 0.0)
        frac = pct if pct <= 1.0 else min(1.0, pct / 100.0)
        net_covs = [c * max(0.0, 1.0 - frac) for c in c_vals]
        after_ded = sum(net_covs)
    else:
        # N (No Deductible) or FR (Franchise — pays full TIV once exceeded)
        net_covs = list(c_vals)
        after_ded = trv

    # 2. Limits (`C` by coverage, `S` site combined, `N` no limit)
    if lim_type == "C":
        capped = []
        for i in range(4):
            raw_lim = term.get(f"Limit{i + 1}")
            if raw_lim is not None and float(raw_lim) > 0.0:
                lim_i = _resolve_air_amount(raw_lim, c_vals[i])
                capped.append(min(net_covs[i], lim_i))
            else:
                capped.append(net_covs[i])
        after_lim = sum(capped)
    elif lim_type == "S":
        raw_lim = term.get("Limit1")
        if raw_lim is not None and float(raw_lim) > 0.0:
            after_lim = min(after_ded, _resolve_air_amount(raw_lim, trv))
        else:
            after_lim = after_ded
    else:
        after_lim = after_ded

    # 3. Location participation & facultative cession (`CededAmount` stored as 0..1 fraction)
    part1 = _resolve_air_share(term.get("Participation1"), default=1.0)
    part2 = _resolve_air_share(term.get("Participation2"), default=1.0)
    raw_ceded = float(term.get("CededAmount") or 0.0)
    ceded_frac = raw_ceded if raw_ceded <= 1.0 else min(1.0, raw_ceded / 100.0)
    retained_frac = max(0.0, 1.0 - max(0.0, ceded_frac))
    return max(0.0, after_lim * part1 * part2 * retained_frac)


def compute_cede_location_net_tiv(
    locations: Iterable[Mapping[str, Any]],
    *,
    loc_terms: Iterable[Mapping[str, Any]] = (),
    layers: Iterable[Mapping[str, Any]] = (),
    layer_conditions: Iterable[Mapping[str, Any]] = (),
    default_perils: tuple[str, ...] = ERT_PERILS,
) -> list[dict[str, Any]]:
    """Compute per-location, per-peril Gross TIV (`{P}_TOTAL_TIV`) and Net Exposed Limit (`{P}_EXPLIM_NET`).

    Mirrors Touchstone's Exposure Concentration financial-term stack (`tLocation` -> `tLocTerm` ->
    `tLayerCondition` sublimits -> `tLayer` blanket limits/attachments/participations) so raw CEDE
    databases produce location-level net true TIV directly compatible with Kraken's `ert_fast` schema.
    """
    loc_list = [dict(r) for r in locations]
    if not loc_list:
        return []

    terms_by_loc: dict[str, list[Mapping[str, Any]]] = {}
    for lt in loc_terms:
        key = str(lt.get("LocationSID") or lt.get("LocationID") or "")
        if key:
            terms_by_loc.setdefault(key, []).append(lt)

    conds_by_loc: dict[str, list[Mapping[str, Any]]] = {}
    for lc in layer_conditions:
        key = str(lc.get("LocationSID") or "")
        if key:
            conds_by_loc.setdefault(key, []).append(lc)

    layers_by_contract: dict[str, list[Mapping[str, Any]]] = {}
    for ly in layers:
        ckey = str(ly.get("ContractSID") or ly.get("ContractID") or "")
        if ckey:
            layers_by_contract.setdefault(ckey, []).append(ly)

    # Pass 1: per-location gross TIV and pre-layer net exposed limit per peril
    per_loc_out: list[dict[str, Any]] = []
    contract_peril_sums: dict[tuple[str, str], float] = {}

    for row in loc_list:
        covs = _location_coverage_tivs(row)
        trv = covs[4]
        loc_key = str(row.get("LocationSID") or row.get("LocationID") or "")
        contract_key = str(row.get("ContractSID") or row.get("ContractID") or "")
        contract_ps = row.get("PerilSetCode")
        loc_tlist = terms_by_loc.get(loc_key, [])
        loc_clist = conds_by_loc.get(loc_key, [])

        out_row: dict[str, Any] = {
            "LOCID": str(row.get("LocationID") or row.get("LocationSID") or ""),
            "LATITUDE": float(row["Latitude"]) if row.get("Latitude") is not None else 0.0,
            "LONGITUDE": float(row["Longitude"]) if row.get("Longitude") is not None else 0.0,
            "STATE": str(row.get("AreaName") or ""),
            "STATECODE": str(row.get("AreaCode") or ""),
            "COUNTY": str(row.get("SubareaName") or ""),
            "COUNTYCODE": str(row.get("SubareaCode") or ""),
            "PORTID": str(row.get("ExposureSetSID") or ""),
            "PORTNUM": str(row.get("ContractID") or row.get("ContractSID") or ""),
            "PORTNAME": str(row.get("ExposureSetName") or "AIR_CEDE"),
            "_contract_key": contract_key,
        }
        for p in ERT_PERILS:
            if p not in default_perils:
                out_row[gross_tiv_column(p)] = 0.0
                out_row[net_tiv_column(p)] = 0.0
                continue
            # Match peril-specific tLocTerm first, else fall back to contract PerilSetCode
            matched_term = next(
                (lt for lt in loc_tlist if air_peril_set_covers(lt.get("PerilSetCode"), p)),
                None,
            )
            covered = (matched_term is not None) or air_peril_set_covers(contract_ps, p)
            if not covered or trv <= 0.0:
                out_row[gross_tiv_column(p)] = 0.0
                out_row[net_tiv_column(p)] = 0.0
                continue

            net_val = _apply_loc_term_to_tiv(covs, matched_term)
            # Apply any location-bound sublimits (`tLayerCondition` via `tLayerConditionLocationXref`)
            for lc in loc_clist:
                if not air_peril_set_covers(lc.get("PerilSetCode"), p):
                    continue
                sub_lim = lc.get("OccLimit1")
                if sub_lim is not None and float(sub_lim) > 0.0:
                    net_val = min(net_val, _resolve_air_amount(sub_lim, trv))

            out_row[gross_tiv_column(p)] = trv
            out_row[net_tiv_column(p)] = net_val
            contract_peril_sums[(contract_key, p)] = contract_peril_sums.get((contract_key, p), 0.0) + net_val
        per_loc_out.append(out_row)

    # Pass 2: apply contract blanket `tLayer` (AttachmentPoint, OccTotalLimit, OccParticipationPercent)
    # pro-rata across locations belonging to that contract and peril.
    contract_peril_scale: dict[tuple[str, str], float] = {}
    for (ckey, p), pre_layer_sum in contract_peril_sums.items():
        if pre_layer_sum <= 1e-9:
            continue
        c_layers = [ly for ly in layers_by_contract.get(ckey, []) if air_peril_set_covers(ly.get("PerilSetCode"), p)]
        if not c_layers:
            continue
        total_post_layer = 0.0
        for ly in c_layers:
            lim_type = str(ly.get("OccLimitTypeCode") or "B").strip().upper()
            att = max(0.0, float(ly.get("AttachmentPoint") or 0.0))
            excess = max(0.0, pre_layer_sum - att)
            occ_lim = float(ly.get("OccTotalLimit") or 0.0)
            if lim_type != "N" and occ_lim > 0.0:
                layer_gross = min(excess, occ_lim)
            else:
                layer_gross = excess
            part_pct = ly.get("OccParticipationPercent")
            if part_pct is None or float(part_pct) <= 0.0:
                part_pct = ly.get("OccParticipation")
            part = _resolve_air_share(part_pct, default=1.0)
            total_post_layer += layer_gross * part
        contract_peril_scale[(ckey, p)] = min(1.0, max(0.0, total_post_layer / pre_layer_sum))

    for out_row in per_loc_out:
        ckey = out_row.pop("_contract_key")
        for p in ERT_PERILS:
            scale = contract_peril_scale.get((ckey, p))
            if scale is not None:
                out_row[net_tiv_column(p)] = out_row[net_tiv_column(p)] * scale

    return per_loc_out


# ── Vectorized Polars CEDE Net True TIV (`EXPLIM_NET`) for Multi-Million-Row Portfolios ──


def _pl_resolve_air_amount(col_expr: pl.Expr, base_expr: pl.Expr) -> pl.Expr:
    v = col_expr.cast(pl.Float64).fill_null(0.0)
    return (
        pl.when(v <= 0.0)
        .then(0.0)
        .when(v <= 1.0)
        .then(v * base_expr.clip(lower_bound=0.0))
        .otherwise(v)
    )


def _pl_resolve_air_share(col_expr: pl.Expr, default: float = 1.0) -> pl.Expr:
    v = col_expr.cast(pl.Float64)
    return (
        pl.when(v.is_null() | (v <= 0.0))
        .then(default)
        .when(v <= 1.0)
        .then(v)
        .otherwise((v / 100.0).clip(upper_bound=1.0))
    )


def _pl_peril_covers(ps_col: str, ert_peril: str) -> pl.Expr:
    bits = ERT_PERIL_TO_AIR_BITS.get(ert_peril.strip().upper(), 0)
    code = pl.col(ps_col).cast(pl.Int64)
    if not bits:
        return code.is_null() | (code == -1)
    bit_checks = [((code // (1 << b)) % 2) == 1 for b in range(25) if bits & (1 << b)]
    return code.is_null() | (code == -1) | pl.any_horizontal(bit_checks)


def compute_cede_location_net_tiv_polars(
    locations_df: pl.DataFrame,
    *,
    loc_terms_df: pl.DataFrame | None = None,
    layers_df: pl.DataFrame | None = None,
    layer_conditions_df: pl.DataFrame | None = None,
    default_perils: tuple[str, ...] = ERT_PERILS,
) -> pl.DataFrame:
    """Vectorized Polars engine computing `{P}_TOTAL_TIV` and `{P}_EXPLIM_NET` for multi-million-row CEDE exports.

    Produces the exact Kraken `ert_fast` Location Parquet column layout (`LOCID`, `LATITUDE`, `LONGITUDE`,
    `STATE`, `STATECODE`, `COUNTY`, `COUNTYCODE`, `PORTID`, `PORTNUM`, `PORTNAME`, and `{P}_TOTAL_TIV` /
    `{P}_EXPLIM_NET` for all 6 ERT perils) in seconds on millions of rows.
    """
    if locations_df.is_empty():
        schema: dict[str, pl.DataType] = {
            "LOCID": pl.Utf8,
            "LATITUDE": pl.Float64,
            "LONGITUDE": pl.Float64,
            "STATE": pl.Utf8,
            "STATECODE": pl.Utf8,
            "COUNTY": pl.Utf8,
            "COUNTYCODE": pl.Utf8,
            "PORTID": pl.Utf8,
            "PORTNUM": pl.Utf8,
            "PORTNAME": pl.Utf8,
        }
        for p in ERT_PERILS:
            schema[net_tiv_column(p)] = pl.Float64
            schema[gross_tiv_column(p)] = pl.Float64
        return pl.DataFrame(schema=schema)

    def _opt_col(df: pl.DataFrame, name: str, default: Any, dtype: pl.DataType) -> pl.Expr:
        if name in df.columns:
            return pl.col(name).cast(dtype, strict=False).fill_null(default)
        return pl.lit(default, dtype=dtype)

    loc_key_expr = (
        pl.col("LocationSID").cast(pl.Utf8)
        if "LocationSID" in locations_df.columns
        else _opt_col(locations_df, "LocationID", "", pl.Utf8)
    )
    contract_key_expr = (
        pl.col("ContractSID").cast(pl.Utf8)
        if "ContractSID" in locations_df.columns
        else _opt_col(locations_df, "ContractID", "", pl.Utf8)
    )

    # Normalize base coverage TIVs once
    base = locations_df.with_columns(
        [
            loc_key_expr.alias("_loc_key"),
            contract_key_expr.alias("_contract_key"),
            _opt_col(locations_df, "ReplacementValueA", 0.0, pl.Float64).clip(lower_bound=0.0).alias("_cov_a"),
            _opt_col(locations_df, "ReplacementValueB", 0.0, pl.Float64).clip(lower_bound=0.0).alias("_cov_b"),
            _opt_col(locations_df, "ReplacementValueC", 0.0, pl.Float64).clip(lower_bound=0.0).alias("_cov_c"),
            _opt_col(locations_df, "ReplacementValueD", 0.0, pl.Float64).clip(lower_bound=0.0).alias("_raw_d"),
            _opt_col(locations_df, "ReplacementValueDaysCovered", 0.0, pl.Float64).alias("_days_d"),
            _opt_col(locations_df, "TotalReplacementValue", 0.0, pl.Float64).alias("_raw_trv"),
            (
                pl.col("PerilSetCode").cast(pl.Int64, strict=False)
                if "PerilSetCode" in locations_df.columns
                else pl.lit(None, dtype=pl.Int64)
            ).alias("_contract_ps"),
        ]
    ).with_columns(
        pl.when(pl.col("_days_d") > 0.0)
        .then((365.0 * pl.col("_raw_d")) / pl.col("_days_d"))
        .otherwise(pl.col("_raw_d"))
        .alias("_cov_d")
    ).with_columns(
        (pl.col("_cov_a") + pl.col("_cov_b") + pl.col("_cov_c") + pl.col("_cov_d")).alias("_sum_cov")
    ).with_columns(
        [
            pl.when(pl.col("_raw_trv") > 0.0).then(pl.col("_raw_trv")).otherwise(pl.col("_sum_cov")).alias("_trv"),
            pl.when((pl.col("_raw_trv") > 0.0) & (pl.col("_sum_cov") <= 0.0))
            .then(pl.col("_raw_trv"))
            .otherwise(pl.col("_cov_a"))
            .alias("_cov_a"),
        ]
    )

    # Prepare optional term / condition / layer frames
    has_terms = loc_terms_df is not None and not loc_terms_df.is_empty()
    terms_norm: pl.DataFrame | None = None
    if has_terms and loc_terms_df is not None:
        tk_expr = (
            pl.col("LocationSID").cast(pl.Utf8)
            if "LocationSID" in loc_terms_df.columns
            else _opt_col(loc_terms_df, "LocationID", "", pl.Utf8)
        )
        terms_norm = loc_terms_df.with_columns(
            [
                tk_expr.alias("_loc_key"),
                (
                    pl.col("PerilSetCode").cast(pl.Int64, strict=False)
                    if "PerilSetCode" in loc_terms_df.columns
                    else pl.lit(None, dtype=pl.Int64)
                ).alias("_lt_ps"),
                _opt_col(loc_terms_df, "DeductibleTypeCode", "N", pl.Utf8).str.strip_chars().str.to_uppercase().alias("_ded_type"),
                _opt_col(loc_terms_df, "LimitTypeCode", "N", pl.Utf8).str.strip_chars().str.to_uppercase().alias("_lim_type"),
                _opt_col(loc_terms_df, "Deductible1", 0.0, pl.Float64).alias("_ded1"),
                _opt_col(loc_terms_df, "Deductible2", 0.0, pl.Float64).alias("_ded2"),
                _opt_col(loc_terms_df, "Deductible3", 0.0, pl.Float64).alias("_ded3"),
                _opt_col(loc_terms_df, "Deductible4", 0.0, pl.Float64).alias("_ded4"),
                _opt_col(loc_terms_df, "Limit1", 0.0, pl.Float64).alias("_lim1"),
                _opt_col(loc_terms_df, "Limit2", 0.0, pl.Float64).alias("_lim2"),
                _opt_col(loc_terms_df, "Limit3", 0.0, pl.Float64).alias("_lim3"),
                _opt_col(loc_terms_df, "Limit4", 0.0, pl.Float64).alias("_lim4"),
                _opt_col(loc_terms_df, "Participation1", 0.0, pl.Float64).alias("_part1"),
                _opt_col(loc_terms_df, "Participation2", 0.0, pl.Float64).alias("_part2"),
                _opt_col(loc_terms_df, "CededAmount", 0.0, pl.Float64).alias("_ceded"),
            ]
        )

    has_conds = layer_conditions_df is not None and not layer_conditions_df.is_empty()
    conds_norm: pl.DataFrame | None = None
    if has_conds and layer_conditions_df is not None:
        conds_norm = layer_conditions_df.with_columns(
            [
                _opt_col(layer_conditions_df, "LocationSID", "", pl.Utf8).alias("_loc_key"),
                (
                    pl.col("PerilSetCode").cast(pl.Int64, strict=False)
                    if "PerilSetCode" in layer_conditions_df.columns
                    else pl.lit(None, dtype=pl.Int64)
                ).alias("_lc_ps"),
                _opt_col(layer_conditions_df, "OccLimit1", 0.0, pl.Float64).alias("_lc_lim"),
            ]
        )

    has_layers = layers_df is not None and not layers_df.is_empty()
    layers_norm: pl.DataFrame | None = None
    if has_layers and layers_df is not None:
        ck_expr = (
            pl.col("ContractSID").cast(pl.Utf8)
            if "ContractSID" in layers_df.columns
            else _opt_col(layers_df, "ContractID", "", pl.Utf8)
        )
        part_expr = (
            pl.when(_opt_col(layers_df, "OccParticipationPercent", 0.0, pl.Float64) > 0.0)
            .then(_opt_col(layers_df, "OccParticipationPercent", 0.0, pl.Float64))
            .otherwise(_opt_col(layers_df, "OccParticipation", 0.0, pl.Float64))
        )
        layers_norm = layers_df.with_columns(
            [
                ck_expr.alias("_contract_key"),
                (
                    pl.col("PerilSetCode").cast(pl.Int64, strict=False)
                    if "PerilSetCode" in layers_df.columns
                    else pl.lit(None, dtype=pl.Int64)
                ).alias("_ly_ps"),
                _opt_col(layers_df, "OccLimitTypeCode", "B", pl.Utf8).str.strip_chars().str.to_uppercase().alias("_ly_lim_type"),
                _opt_col(layers_df, "AttachmentPoint", 0.0, pl.Float64).clip(lower_bound=0.0).alias("_ly_att"),
                _opt_col(layers_df, "OccTotalLimit", 0.0, pl.Float64).alias("_ly_lim"),
                _pl_resolve_air_share(part_expr, default=1.0).alias("_ly_part"),
            ]
        )

    out_cols: dict[str, pl.Series] = {}
    for p in ERT_PERILS:
        g_col = gross_tiv_column(p)
        n_col = net_tiv_column(p)
        if p not in default_perils:
            zeros = pl.Series(name=g_col, values=np.zeros(base.height, dtype=np.float64))
            out_cols[g_col] = zeros
            out_cols[n_col] = zeros.alias(n_col)
            continue

        work = base.select(["_loc_key", "_contract_key", "_cov_a", "_cov_b", "_cov_c", "_cov_d", "_trv", "_contract_ps"])
        if terms_norm is not None:
            p_terms = (
                terms_norm.filter(_pl_peril_covers("_lt_ps", p))
                .unique(subset=["_loc_key"], keep="first")
                .select(
                    [
                        "_loc_key",
                        pl.lit(True).alias("_has_term"),
                        "_ded_type",
                        "_lim_type",
                        "_ded1",
                        "_ded2",
                        "_ded3",
                        "_ded4",
                        "_lim1",
                        "_lim2",
                        "_lim3",
                        "_lim4",
                        "_part1",
                        "_part2",
                        "_ceded",
                    ]
                )
            )
            work = work.join(p_terms, on="_loc_key", how="left")
        else:
            work = work.with_columns(
                [
                    pl.lit(False).alias("_has_term"),
                    pl.lit("N").alias("_ded_type"),
                    pl.lit("N").alias("_lim_type"),
                    *[pl.lit(0.0).alias(f"_ded{i}") for i in range(1, 5)],
                    *[pl.lit(0.0).alias(f"_lim{i}") for i in range(1, 5)],
                    pl.lit(0.0).alias("_part1"),
                    pl.lit(0.0).alias("_part2"),
                    pl.lit(0.0).alias("_ceded"),
                ]
            )

        work = work.with_columns(
            [
                pl.col("_has_term").fill_null(False),
                pl.col("_ded_type").fill_null("N"),
                pl.col("_lim_type").fill_null("N"),
                (_pl_peril_covers("_contract_ps", p) | pl.col("_has_term").fill_null(False)).alias("_covered"),
            ]
        )

        # Deductibles
        trv = pl.col("_trv")
        abc = pl.col("_cov_a") + pl.col("_cov_b") + pl.col("_cov_c")
        ded_s = _pl_resolve_air_amount(pl.col("_ded1"), trv)
        scale_s = pl.when(trv > 0.0).then((trv - ded_s).clip(lower_bound=0.0) / trv).otherwise(0.0)
        ded_cb = _pl_resolve_air_amount(pl.col("_ded1"), abc)
        scale_cb = pl.when(abc > 0.0).then((abc - ded_cb).clip(lower_bound=0.0) / abc).otherwise(0.0)
        ded_pl_frac = (
            pl.when(pl.col("_ded1").fill_null(0.0) <= 1.0)
            .then(pl.col("_ded1").fill_null(0.0).clip(lower_bound=0.0))
            .otherwise((pl.col("_ded1").fill_null(0.0) / 100.0).clip(lower_bound=0.0, upper_bound=1.0))
        )

        def _net_cov(cov_col: str, ded_col: str, is_d: bool = False) -> pl.Expr:
            c = pl.col(cov_col)
            return (
                pl.when(pl.col("_ded_type") == "C")
                .then((c - _pl_resolve_air_amount(pl.col(ded_col), c)).clip(lower_bound=0.0))
                .when(pl.col("_ded_type").is_in(["S", "CT", "AA"]))
                .then(c * scale_s)
                .when(pl.col("_ded_type") == "CB")
                .then(c if is_d else (c * scale_cb))
                .when(pl.col("_ded_type") == "PL")
                .then(c * (1.0 - ded_pl_frac).clip(lower_bound=0.0))
                .otherwise(c)
            )

        work = work.with_columns(
            [
                _net_cov("_cov_a", "_ded1").alias("_nc_a"),
                _net_cov("_cov_b", "_ded2").alias("_nc_b"),
                _net_cov("_cov_c", "_ded3").alias("_nc_c"),
                _net_cov("_cov_d", "_ded4", is_d=True).alias("_nc_d"),
            ]
        ).with_columns((pl.col("_nc_a") + pl.col("_nc_b") + pl.col("_nc_c") + pl.col("_nc_d")).alias("_after_ded"))

        # Limits
        def _cap_cov(nc_col: str, cov_col: str, lim_col: str) -> pl.Expr:
            lim_raw = pl.col(lim_col).fill_null(0.0)
            lim_amt = _pl_resolve_air_amount(lim_raw, pl.col(cov_col))
            return pl.when(lim_raw > 0.0).then(pl.min_horizontal(pl.col(nc_col), lim_amt)).otherwise(pl.col(nc_col))

        lim_c_sum = (
            _cap_cov("_nc_a", "_cov_a", "_lim1")
            + _cap_cov("_nc_b", "_cov_b", "_lim2")
            + _cap_cov("_nc_c", "_cov_c", "_lim3")
            + _cap_cov("_nc_d", "_cov_d", "_lim4")
        )
        lim_s_amt = _pl_resolve_air_amount(pl.col("_lim1").fill_null(0.0), trv)
        after_lim_expr = (
            pl.when(pl.col("_lim_type") == "C")
            .then(lim_c_sum)
            .when((pl.col("_lim_type") == "S") & (pl.col("_lim1").fill_null(0.0) > 0.0))
            .then(pl.min_horizontal(pl.col("_after_ded"), lim_s_amt))
            .otherwise(pl.col("_after_ded"))
        )

        ceded_raw = pl.col("_ceded").fill_null(0.0)
        ceded_frac = pl.when(ceded_raw <= 1.0).then(ceded_raw.clip(lower_bound=0.0)).otherwise((ceded_raw / 100.0).clip(lower_bound=0.0, upper_bound=1.0))
        retained_frac = (1.0 - ceded_frac).clip(lower_bound=0.0)
        part_mult = _pl_resolve_air_share(pl.col("_part1"), 1.0) * _pl_resolve_air_share(pl.col("_part2"), 1.0) * retained_frac

        work = work.with_columns(
            [
                pl.when(pl.col("_covered") & (trv > 0.0)).then(trv).otherwise(0.0).alias("_gross_p"),
                pl.when(pl.col("_covered") & (trv > 0.0))
                .then(
                    pl.when(pl.col("_has_term"))
                    .then((after_lim_expr * part_mult).clip(lower_bound=0.0))
                    .otherwise(trv)
                )
                .otherwise(0.0)
                .alias("_net_p"),
            ]
        )

        # Location-level sublimits (`tLayerCondition`)
        if conds_norm is not None:
            p_conds = (
                conds_norm.filter(_pl_peril_covers("_lc_ps", p) & (pl.col("_lc_lim") > 0.0))
                .group_by("_loc_key")
                .agg(pl.col("_lc_lim").min().alias("_min_sublim"))
            )
            if not p_conds.is_empty():
                work = work.join(p_conds, on="_loc_key", how="left").with_columns(
                    pl.when(pl.col("_min_sublim").is_not_null())
                    .then(pl.min_horizontal(pl.col("_net_p"), _pl_resolve_air_amount(pl.col("_min_sublim"), trv)))
                    .otherwise(pl.col("_net_p"))
                    .alias("_net_p")
                )

        # Contract blanket `tLayer` pro-rata scale
        if layers_norm is not None:
            p_layers = layers_norm.filter(_pl_peril_covers("_ly_ps", p))
            if not p_layers.is_empty():
                c_sums = work.group_by("_contract_key").agg(pl.col("_net_p").sum().alias("_pre_layer_sum"))
                c_eval = (
                    p_layers.join(c_sums, on="_contract_key", how="inner")
                    .filter(pl.col("_pre_layer_sum") > 1e-9)
                    .with_columns(
                        (pl.col("_pre_layer_sum") - pl.col("_ly_att")).clip(lower_bound=0.0).alias("_excess")
                    )
                    .with_columns(
                        pl.when((pl.col("_ly_lim_type") != "N") & (pl.col("_ly_lim") > 0.0))
                        .then(pl.min_horizontal(pl.col("_excess"), pl.col("_ly_lim")))
                        .otherwise(pl.col("_excess"))
                        .alias("_layer_gross")
                    )
                    .with_columns((pl.col("_layer_gross") * pl.col("_ly_part")).alias("_post_layer"))
                    .group_by("_contract_key")
                    .agg(
                        [
                            pl.col("_post_layer").sum().alias("_tot_post"),
                            pl.col("_pre_layer_sum").first().alias("_pre_sum"),
                        ]
                    )
                    .with_columns((pl.col("_tot_post") / pl.col("_pre_sum")).clip(lower_bound=0.0, upper_bound=1.0).alias("_ly_scale"))
                    .select(["_contract_key", "_ly_scale"])
                )
                if not c_eval.is_empty():
                    work = work.join(c_eval, on="_contract_key", how="left").with_columns(
                        (pl.col("_net_p") * pl.col("_ly_scale").fill_null(1.0)).alias("_net_p")
                    )

        out_cols[g_col] = work.get_column("_gross_p").alias(g_col)
        out_cols[n_col] = work.get_column("_net_p").alias(n_col)

    loc_id_expr = (
        pl.col("LocationID").cast(pl.Utf8).fill_null("")
        if "LocationID" in locations_df.columns
        else _opt_col(locations_df, "LocationSID", "", pl.Utf8)
    )
    port_num_expr = (
        pl.col("ContractID").cast(pl.Utf8).fill_null("")
        if "ContractID" in locations_df.columns
        else _opt_col(locations_df, "ContractSID", "", pl.Utf8)
    )
    meta_df = locations_df.select(
        [
            loc_id_expr.alias("LOCID"),
            _opt_col(locations_df, "Latitude", 0.0, pl.Float64).alias("LATITUDE"),
            _opt_col(locations_df, "Longitude", 0.0, pl.Float64).alias("LONGITUDE"),
            _opt_col(locations_df, "AreaName", "", pl.Utf8).alias("STATE"),
            _opt_col(locations_df, "AreaCode", "", pl.Utf8).alias("STATECODE"),
            _opt_col(locations_df, "SubareaName", "", pl.Utf8).alias("COUNTY"),
            _opt_col(locations_df, "SubareaCode", "", pl.Utf8).alias("COUNTYCODE"),
            _opt_col(locations_df, "ExposureSetSID", "", pl.Utf8).alias("PORTID"),
            port_num_expr.alias("PORTNUM"),
            _opt_col(locations_df, "ExposureSetName", "AIR_CEDE", pl.Utf8).alias("PORTNAME"),
        ]
    )
    ordered_peril_series: list[pl.Series] = []
    for p in ERT_PERILS:
        ordered_peril_series.append(out_cols[net_tiv_column(p)])
        ordered_peril_series.append(out_cols[gross_tiv_column(p)])
    return meta_df.with_columns(ordered_peril_series)


def cede_frames_to_location_parquet(
    locations_df: pl.DataFrame,
    dest_path: Path,
    *,
    peril_code: str | None = None,
    loc_terms_df: pl.DataFrame | None = None,
    layers_df: pl.DataFrame | None = None,
    layer_conditions_df: pl.DataFrame | None = None,
) -> Path:
    """Write vectorized Polars CEDE net TIV directly to Kraken's Location Parquet contract."""
    if peril_code is not None:
        ert_peril = AIR_PERIL_CODE_TO_ERT.get(peril_code.strip().upper(), "WS")
        default_perils: tuple[str, ...] = (ert_peril if ert_peril in ERT_PERILS else "WS",)
    else:
        default_perils = ERT_PERILS
    out_df = compute_cede_location_net_tiv_polars(
        locations_df,
        loc_terms_df=loc_terms_df,
        layers_df=layers_df,
        layer_conditions_df=layer_conditions_df,
        default_perils=default_perils,
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    out_df.write_parquet(dest_path, compression="zstd")
    return dest_path


# ── Cat Modeling File Auto-Classifier (CEDE / RPX / CLF / RMS EDM) ──


def detect_cat_model_files(filenames: Iterable[str]) -> dict[str, Any]:
    """Classify uploaded/downloaded cat-model filenames and recommend vendor & API workflow routing.

    Supports:
    - Verisk AIR CEDE exposure databases (`.bak`/`.mdf` containing `cede`/`air`/`touchstone`)
    - Verisk AIR Reinsurance Program files (`.rpx`) -> `ImportReinsuranceProgram`
    - Verisk Touchstone Re Company Loss Files (`.clf`) -> `SubmitImportClf` (results-only, no location exposure)
    - Moody's RMS EDM / `ert_fast` Location Parquets (`*edm*`, `*_location*.parquet`, `.mdf`/`.bak`)
    """
    cede_files: list[str] = []
    rpx_files: list[str] = []
    clf_files: list[str] = []
    rms_edm_files: list[str] = []
    unknown_files: list[str] = []

    for raw in filenames:
        name = Path(str(raw).strip()).name
        if not name:
            continue
        low = name.lower()
        suffix = Path(low).suffix
        if suffix == ".rpx":
            rpx_files.append(name)
        elif suffix == ".clf":
            clf_files.append(name)
        elif "cede" in low or "touchstone" in low or low.startswith("air_"):
            cede_files.append(name)
        elif "edm" in low or "ert_fast" in low or (suffix == ".parquet" and "loc" in low) or low.startswith("rms_"):
            rms_edm_files.append(name)
        elif suffix in {".bak", ".mdf"}:
            # Ambiguous SQL Server backup: default to RMS EDM unless AIR markers are present
            rms_edm_files.append(name)
        else:
            unknown_files.append(name)

    has_cede = bool(cede_files)
    has_rpx = bool(rpx_files)
    has_clf = bool(clf_files)
    has_rms = bool(rms_edm_files)

    if has_cede and has_rms:
        vendor = "AIR"
        workflow = "DUAL_MODEL_CEDE_AND_RMS_EDM"
        file_kind = "CEDE_AND_RMS"
        has_exposure = True
        recommended_steps = [
            "SubmitImportCede -> SubmitExposureConcentrationAnalysis (AIR CEDE)",
            *(["ImportReinsuranceProgram (.rpx)"] if has_rpx else []),
            "Ingest RMS EDM Location Parquet -> Compare EDM vs CEDE on Exposure & Map",
        ]
    elif has_cede:
        vendor = "AIR"
        workflow = "TOUCHSTONE_CEDE_WITH_RPX" if has_rpx else "TOUCHSTONE_CEDE_DLA"
        file_kind = "CEDE_RPX" if has_rpx else "CEDE"
        has_exposure = True
        recommended_steps = [
            "SubmitImportCede",
            *(["ImportReinsuranceProgram (.rpx)"] if has_rpx else []),
            "SubmitExposureConcentrationAnalysis (EC_ByLocation -> EXPLIM_NET)",
            "SubmitDetailedLossAnalysis -> YELT",
        ]
    elif has_clf and not has_rms:
        vendor = "AIR"
        workflow = "TOUCHSTONE_RE_CLF"
        file_kind = "CLF"
        has_exposure = False
        recommended_steps = [
            "SubmitImportClf (Touchstone Re)",
            "GetCompanyLossSets",
            "SubmitProgramAggregateLossAnalysis -> YELT (results-only; no location exposure)",
        ]
    elif has_rms:
        vendor = "RMS"
        workflow = "RMS_EDM_IRP"
        file_kind = "RMS_EDM"
        has_exposure = True
        recommended_steps = [
            "Ingest RMS EDM / ert_fast Location Parquet -> County/State Rollups",
            "Submit RMS IRP Analysis -> YELT",
        ]
    elif has_rpx:
        vendor = "AIR"
        workflow = "TOUCHSTONE_RPX_ONLY"
        file_kind = "RPX"
        has_exposure = False
        recommended_steps = ["Attach a CEDE exposure database alongside this .rpx program file."]
    else:
        vendor = "RMS"
        workflow = "UNKNOWN"
        file_kind = "UNKNOWN"
        has_exposure = False
        recommended_steps = ["Rename or select a CEDE (.bak/.mdf), RPX (.rpx), CLF (.clf), or RMS EDM file."]

    return {
        "recommendedVendor": vendor,
        "workflow": workflow,
        "fileKind": file_kind,
        "hasExposure": has_exposure,
        "cedeFiles": cede_files,
        "rpxFiles": rpx_files,
        "clfFiles": clf_files,
        "rmsEdmFiles": rms_edm_files,
        "unknownFiles": unknown_files,
        "recommendedSteps": recommended_steps,
    }


# ── Normalizers: CEDE -> Kraken Location Parquet & AIR Event Rows -> YeltTable ──


def cede_rows_to_location_parquet(
    rows: Iterable[Mapping[str, Any]],
    dest_path: Path,
    *,
    peril_code: str | None = None,
    loc_terms: Iterable[Mapping[str, Any]] = (),
    layers: Iterable[Mapping[str, Any]] = (),
    layer_conditions: Iterable[Mapping[str, Any]] = (),
) -> Path:
    """Convert Verisk CEDE `tLocation` + financial term rows directly into Kraken's Location Parquet contract.

    Writes full-dollar Gross TIV into `{PERIL}_TOTAL_TIV` and location-level Net Exposed Limit
    (after `tLocTerm` deductibles/limits/participation/facultative cession, `tLayerCondition`
    sublimits, and `tLayer` blanket attachment/limit/participation) into `{PERIL}_EXPLIM_NET`.
    """
    if peril_code is not None:
        ert_peril = AIR_PERIL_CODE_TO_ERT.get(peril_code.strip().upper(), "WS")
        default_perils: tuple[str, ...] = (ert_peril if ert_peril in ERT_PERILS else "WS",)
    else:
        default_perils = ERT_PERILS

    computed = compute_cede_location_net_tiv(
        rows,
        loc_terms=loc_terms,
        layers=layers,
        layer_conditions=layer_conditions,
        default_perils=default_perils,
    )
    cols: dict[str, list[Any]] = {
        "LOCID": [],
        "LATITUDE": [],
        "LONGITUDE": [],
        "STATE": [],
        "STATECODE": [],
        "COUNTY": [],
        "COUNTYCODE": [],
        "PORTID": [],
        "PORTNUM": [],
        "PORTNAME": [],
    }
    for p in ERT_PERILS:
        cols[net_tiv_column(p)] = []
        cols[gross_tiv_column(p)] = []

    for r in computed:
        for k in cols:
            cols[k].append(r[k])

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table(cols)
    pq.write_table(table, dest_path, compression="zstd")
    return dest_path


def air_event_rows_to_yelt_table(
    rows: Iterable[Mapping[str, Any]],
    *,
    sim_set_id: str,
    name: str,
    num_trials: int,
    loss_scale_to_m: float = 1e-6,
    default_region_peril: str = "US-SE-WS",
    event_catalog_id: str = "AIR_TOUCHSTONE_V13",
    currency: str | None = None,
) -> YeltTable:
    """Convert Touchstone (`tRRRR_LOSS_ByEvent`) or Touchstone Re (`ByReProgram`) rows to Kraken `YeltTable`.

    `currency` is the currency of the Touchstone result. Left out, the table is recorded as
    "currency not stated" and is never converted on a guess. An unknown code is refused.
    """
    from app.services.currency import resolve_loss_file_currency

    currency, _ = resolve_loss_file_currency(currency, None, what="The Touchstone result")
    t_ids: list[int] = []
    e_ids: list[int] = []
    days: list[int] = []
    rps: list[int] = []
    losses: list[float] = []
    default_rp_id = RP_TO_ID.get(default_region_peril, 0)

    for r in rows:
        loss_raw = float(r.get("LossAmount") or r.get("GrossLoss") or r.get("TreatyLoss100Participation") or 0.0)
        if loss_raw <= 0.0:
            continue
        yr = int(r.get("YearID") or 1)
        ev = int(r.get("EventID") or 1)
        day = int(r.get("DayID") or 180)
        rp_tag = str(r.get("RegionPeril") or default_region_peril)
        t_ids.append(max(1, yr))
        e_ids.append(max(1, ev))
        days.append(min(365, max(1, day)))
        rps.append(RP_TO_ID.get(rp_tag, default_rp_id))
        losses.append(loss_raw * float(loss_scale_to_m))

    t_arr = np.asarray(t_ids, dtype=np.uint32)
    e_arr = np.asarray(e_ids, dtype=np.uint64)
    d_arr = np.asarray(days, dtype=np.uint16)
    rp_arr = np.asarray(rps, dtype=np.int32)
    l_arr = np.asarray(losses, dtype=np.float64)
    c_hash = canonical_hash(
        {
            "sim_set_id": sim_set_id,
            "num_trials": int(num_trials),
            "n_rows": int(l_arr.size),
            "total_loss": round(float(np.sum(l_arr)), 6),
        }
    )
    return YeltTable(
        sim_set_id=sim_set_id,
        name=name,
        event_catalog_id=event_catalog_id,
        num_trials=int(num_trials),
        currency=currency,
        trial_ids=t_arr,
        event_ids=e_arr,
        day_of_year=d_arr,
        rp_ids=rp_arr,
        losses=l_arr,
        content_hash=c_hash,
    )
