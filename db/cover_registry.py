"""Canonical cover definitions, workflow rules, and safe document path validation."""

from __future__ import annotations

__all__ = [
    "CoverSpec",
    "COVER_SPECS",
    "cover_boolean_fields",
    "cover_map_for_category",
    "validate_workflow_rules",
    "resolve_upload_document_path",
]

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Mapping

from config.settings import PROJECT_ROOT, resolve_project_path


@dataclass(frozen=True, slots=True)
class CoverSpec:
    """Single source of truth for one insurance cover across DB, UI, and scraper."""

    category: str           # "od", "liability", or "addon"
    field_name: str         # CoverDetailsInput attribute & DB column name
    checkbox_terms: tuple[str, ...]
    scrape_keywords: tuple[str, ...]
    db_label_prefixes: tuple[str, ...]
    exclude_if_contains: tuple[str, ...] = ()


COVER_SPECS: tuple[CoverSpec, ...] = (
    # OD Package
    CoverSpec("od", "basic_od", ("basic od",), ("basic od",), ("Basic OD",)),
    CoverSpec(
        "od",
        "non_electrical_accessories",
        ("non electrical", "non-electrical"),
        ("non electrical",),
        ("Non Electrical",),
    ),
    CoverSpec(
        "od",
        "electrical_accessories",
        ("electrical accessories", "electrical accessory"),
        ("electrical acc",),
        ("Electrical Acc",),
        exclude_if_contains=("non electrical",),
    ),
    CoverSpec("od", "geo_extension", ("geo extension",), ("geo extension",), ("Geo Extension",)),
    CoverSpec("od", "driving_tuition", ("driving tuition", "driving tution"), ("driving tu",), ("Driving Tut",)),
    CoverSpec(
        "od",
        "fibre_glass_tank",
        ("fibre glass", "fiberglass"),
        ("fibre glass",),
        ("Fibre Glass",),
    ),
    CoverSpec(
        "od",
        "voluntary_deductible",
        ("voluntary deductible",),
        ("voluntary",),
        ("Voluntary Deductible",),
    ),
    CoverSpec(
        "od",
        "anti_theft_device",
        ("anti theft", "anti-theft"),
        ("anti-theft",),
        ("Anti-Theft",),
    ),
    CoverSpec(
        "od",
        "specially_designed",
        ("specially designed",),
        ("specially designed",),
        ("Specially Designed",),
    ),
    CoverSpec(
        "od",
        "automobile_association",
        ("automobile association",),
        ("automobile",),
        ("Automobile Association",),
    ),
    # Liability
    CoverSpec("liability", "tppd", ("tppd",), ("tppd",), ("TPPD",)),
    CoverSpec(
        "liability",
        "basic_liability",
        ("basic liability",),
        ("basic liability",),
        ("Basic Liability",),
    ),
    CoverSpec(
        "liability",
        "pa_to_owner_driver",
        ("pa to owner driver", "pa to owner"),
        ("pa to owner",),
        ("PA to Owner",),
    ),
    CoverSpec(
        "liability",
        "pa_to_named_passenger",
        ("pa to named passenger",),
        ("pa to named",),
        ("PA to Named Passenger",),
    ),
    CoverSpec(
        "liability",
        "pa_to_unnamed_passenger",
        ("pa to unnamed passenger",),
        ("pa to unnamed",),
        ("PA to Unnamed Passenger",),
    ),
    CoverSpec(
        "liability",
        "pa_to_paid_driver",
        ("pa to paid driver",),
        ("pa to paid",),
        ("PA to Paid Driver",),
    ),
    CoverSpec(
        "liability",
        "liability_to_paid_driver",
        ("liability to paid driver",),
        ("liability to paid",),
        ("Liability to Paid Driver",),
    ),
    CoverSpec(
        "liability",
        "liability_to_employees",
        ("liability to employees",),
        ("liability to emp",),
        ("Liability to Employees",),
    ),
    # AddOns
    CoverSpec(
        "addon",
        "nil_depreciation",
        ("nil depreciation", "nil dep"),
        ("nil depreciation",),
        ("Nil Depreciation",),
    ),
    CoverSpec(
        "addon",
        "electric_motor_protect",
        ("electric motor",),
        ("electric motor",),
        ("Electric Motor Protect",),
    ),
    CoverSpec(
        "addon",
        "ev_battery_protection",
        ("battery protection",),
        ("battery protection",),
        ("Battery Protection",),
    ),
    CoverSpec(
        "addon",
        "ev_charger_cover",
        ("charger cover",),
        ("charger cover",),
        ("Charger Cover",),
    ),
    CoverSpec(
        "addon",
        "hospi_cash_30",
        ("hospi cash 30",),
        ("hospi cash",),
        ("Hospi Cash (30",),
    ),
    CoverSpec(
        "addon",
        "hospi_cash_15",
        ("hospi cash 15",),
        ("hospi cash",),
        ("Hospi Cash (15",),
    ),
    CoverSpec(
        "addon",
        "emergency_medical",
        ("emergency medical",),
        ("emergency medical",),
        ("Emergency Medical",),
    ),
    CoverSpec(
        "addon",
        "assistance_cover_tw_shield",
        ("tw shield",),
        ("assistance cover",),
        ("Assistance Cover (Two Wheeler Shield)",),
    ),
    CoverSpec(
        "addon",
        "assistance_cover_tw",
        ("assistance cover tw",),
        ("assistance cover",),
        ("Assistance Cover - Two Wheeler Shield",),
        exclude_if_contains=("shield",),
    ),
    CoverSpec(
        "addon",
        "assistance_cover_24x7",
        ("24x7", "24 x 7", "24 7 rsa", "24/7 rsa"),
        ("assistance cover",),
        ("24/7 RSA",),
    ),
    CoverSpec("addon", "key_protect", ("key protect",), ("key protect",), ("Key Protect",)),
    CoverSpec(
        "addon",
        "daily_allowance_7days",
        ("daily allowance",),
        ("daily allowance",),
        ("Daily Allowance",),
    ),
    CoverSpec("addon", "emi_protection", ("emi protection",), ("emi",), ("EMI Protection",)),
    CoverSpec("addon", "helmet_cover", ("helmet cover",), ("helmet cover",), ("Helmet Cover",)),
    CoverSpec("addon", "is_side_car", ("side car",), ("side car",), ("Side Car",)),
)


@lru_cache(maxsize=8)
def cover_map_for_category(category: str) -> dict[str, str]:
    """Return {label_prefix: db_column} mapping for a cover category (cached)."""
    return {
        prefix: spec.field_name
        for spec in COVER_SPECS
        if spec.category == category
        for prefix in spec.db_label_prefixes
    }


@lru_cache(maxsize=1)
def cover_boolean_fields() -> tuple[str, ...]:
    """Return all canonical boolean cover field names (cached)."""
    return tuple(spec.field_name for spec in COVER_SPECS)


def resolve_upload_document_path(
    raw_path: str, *, require_exists: bool = True
) -> Path:
    """Resolve and validate upload document path strictly within ALLOWED_UPLOAD_DIR."""
    text = (raw_path or "").strip()
    if not text:
        raise ValueError("upload_doc_path is required when upload_document is true.")

    allowed_root = resolve_project_path("ALLOWED_UPLOAD_DIR", "sample_documents").resolve()
    raw = Path(text)

    candidates: list[Path] = []
    if raw.is_absolute():
        candidates.append(raw.resolve())
    else:
        candidates.append((PROJECT_ROOT / raw).resolve())
        candidates.append((allowed_root / raw).resolve())

    resolved: Path | None = None
    for candidate in candidates:
        if candidate.is_relative_to(allowed_root):
            resolved = candidate
            break

    if resolved is None:
        raise ValueError(
            "upload_doc_path must resolve inside the configured ALLOWED_UPLOAD_DIR."
        )

    if require_exists and not resolved.is_file():
        raise ValueError(
            f"Document configured in the DB row does not exist: {resolved.name}"
        )
    return resolved


def validate_workflow_rules(row: Mapping[str, object]) -> None:
    """Validate workflow flag dependencies shared across DB writes and scraper runs."""
    flow_flags = (
        "continue_to_buy",
        "validate_customer",
        "upload_document",
        "save_proposal",
        "proceed_to_payment",
        "click_get_coverage_details",
        "click_calculate_premium",
    )
    bad_flags = [k for k in flow_flags if not isinstance(row.get(k), bool)]
    if bad_flags:
        raise ValueError(
            "Scrape-input values must be booleans: " + ", ".join(bad_flags)
        )

    def _has(key: str) -> bool:
        val = row.get(key)
        return bool(val and str(val).strip())

    proposal_actions = (
        row["upload_document"],
        row["save_proposal"],
        row["proceed_to_payment"],
    )
    if any(proposal_actions) and not row["continue_to_buy"]:
        raise ValueError(
            "Upload, save, and payment actions require continue_to_buy to be true."
        )
    if any(proposal_actions) and not row["validate_customer"]:
        raise ValueError(
            "Upload, save, and payment actions require validate_customer to be true."
        )
    if row["continue_to_buy"] and not row["click_get_coverage_details"]:
        raise ValueError(
            "continue_to_buy requires click_get_coverage_details to be true."
        )
    if row["continue_to_buy"] and not row["click_calculate_premium"]:
        raise ValueError(
            "continue_to_buy requires click_calculate_premium to be true."
        )
    if row["proceed_to_payment"] and not row["save_proposal"]:
        raise ValueError("proceed_to_payment requires save_proposal to be true.")

    if row["continue_to_buy"]:
        for key in ("cust_first_name", "cust_last_name"):
            if not _has(key):
                raise ValueError(f"Missing required proposal DB value: {key}")

        if row["validate_customer"]:
            for key in ("engine_number", "chassis_number"):
                if not _has(key):
                    raise ValueError(f"Missing required proposal DB value: {key}")

        if row["validate_customer"] and row.get("cover_pa_to_owner_driver"):
            for key in ("nominee_name", "nominee_dob", "nominee_relation", "nominee_age"):
                if not _has(key):
                    raise ValueError(f"Missing required nominee DB value: {key}")

        if row["upload_document"]:
            if not _has("upload_doc_type"):
                raise ValueError("upload_doc_type is required when upload_document is true.")
            if not _has("upload_doc_path"):
                raise ValueError("upload_doc_path is required when upload_document is true.")
            resolve_upload_document_path(str(row["upload_doc_path"]), require_exists=True)
