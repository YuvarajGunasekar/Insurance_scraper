"""Configurable portal selectors, routes, and DOM interaction settings.

All site-specific selectors, routes, and thresholds live here (and can be
overridden via ``PORTAL_CONFIG_FILE`` JSON or environment variables) instead of
being hardcoded inline across scraper logic.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping

from config.settings import PROJECT_ROOT


@dataclass(frozen=True, slots=True)
class PortalConfig:
    """Site-specific portal routes, selectors, and UI control hints."""

    # Login / session detection
    login_path_marker: str = "IMDLogin"
    login_error_selectors: tuple[str, ...] = (
        ".validation-summary-errors",
        "#lblError",
        "[id*='Error']",
        "[id*='error']",
        ".alert-danger",
    )
    login_error_markers: tuple[str, ...] = (
        "does not match",
        "invalid captcha",
        "invalid",
        "check your user name",
    )
    captcha_image_selectors: tuple[str, ...] = (
        "#imgCaptcha",
        "#CaptchaImage",
        "img[src*='Captcha']",
        "img[src*='captcha']",
        "img[src*='CaptchaImage']",
        "#CaptchaInputText ~ img",
        "#CaptchaInputText + img",
        "img[alt*='captcha' i]",
        ".captcha-image img",
        "#divCaptcha img",
        "img[id*='captcha' i]",
    )
    captcha_refresh_selectors: tuple[str, ...] = (
        "#btnRefreshCaptcha",
        "#imgRefreshCaptcha",
        "#refreshCaptcha",
        "a[onclick*='Captcha']",
        "img[onclick*='Captcha']",
        "[id*='refresh' i][id*='captcha' i]",
        ".captcha-refresh",
        "a.captcha-reload",
        "#imgCaptcha",
    )
    captcha_expected_length: int = 4

    # Navigation & sub-product
    fallback_tw_paths: tuple[str, ...] = (
        "/IMDForms/TW/TWPolicyEntry.aspx",
        "/IMDForms/Motor/TW/NewPolicy.aspx",
        "/Motor/TW/PolicyEntry.aspx",
        "/NewBusiness/TW/PolicyEntry.aspx",
    )
    new_vehicle_subproduct_keywords: tuple[str, ...] = (
        "5 years",
        "only new veh",
    )
    form_page_markers: tuple[str, ...] = (
        "#VehicleDetailsMakeModel",
        "input[name*='FastlaneRegistration']",
        "#Registration_Number1Vehicle1",
        "input[id*='BusinessType']",
    )
    form_error_markers: tuple[str, ...] = (
        "Some Error",
        "Error has Occurred",
    )

    # Vehicle form mappings & validation thresholds
    business_type_values: dict[str, str] = field(
        default_factory=lambda: {"new": "2", "rollover": "5", "renewal": "6"}
    )
    min_valid_idv_threshold: int = 7000
    invalid_option_words: tuple[str, ...] = (
        "no record",
        "no data",
        "not available",
        "please choose",
        "select",
        "loading",
    )
    dropdown_placeholder_texts: tuple[str, ...] = (
        "select month",
        "select year",
        "select type",
        "select",
        "",
    )
    vehicle_dropdown_id_hints: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "fuel_type": ("FuelType", "fueltype", "ddlFuelType", "VehicleDetails_Fuel", "Fuel"),
            "manufacturing_year": ("MfgYear", "ManufYear", "ManufacturingYear"),
            "manufacturing_month": ("MfgMonth", "ManufMonth", "ManufacturingMonth"),
        }
    )
    vehicle_dropdown_row_hints: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "fuel_type": ("fuel",),
            "manufacturing_year": ("manufacturing", "year", "mfg"),
            "manufacturing_month": ("month", "manufacturing"),
        }
    )

    # Kendo / form field selectors & IDs
    model_input_id: str = "VehicleDetailsMakeModel"
    model_hidden_id: str = "HdnVehicleDetailsMakeModel"
    model_detail_ids: tuple[str, ...] = (
        "VehicleDetails_CubicCapacity",
        "VehicleDetails_SeatingCapacity",
        "VehicleDetails_LCC",
    )
    rto_input_id: str = "RTOCityLocation"
    rto_hidden_id: str = "HdnRto_State_City"
    zone_input_id: str = "Vehicle_Zone"
    year_listbox_id: str = "Manufacturing_YearVehicle_listbox"
    month_listbox_id: str = "Manufacturing_MonthVehicle_listbox"
    idv_label_selectors: tuple[str, ...] = ("#SpanIDVlbl", "#DivSpanIDVlbl", "[id*='SpanIDV']")
    idv_input_selectors: tuple[str, ...] = ("#IDVVehicle", "input[id*='IDV']", "input[name*='IDV']")
    ncb_default_radio_value: str = "2"
    prev_insurance_no_selectors: str = (
        "#IdPrevInsuranceDetailsNo, "
        "input[name='objPreviousInsurance.PrevInsAvailable'][value='0']"
    )
    ownership_transfer_no_selectors: str = (
        "#rdbVehicleOwnershipTransferInLastPolicyNo, "
        "input[name='objvehicleDetails.IsVehicleOwnershipTransferInLastPolicy'][value='False']"
    )

    # Action button selectors
    get_coverage_selectors: tuple[str, ...] = (
        "input[value='Get Coverage Details']",
        "input[value*='Coverage Details']",
        "button:has-text('Get Coverage Details')",
        "button:has-text('Coverage Details')",
        "#btnFetchIDV",
        "input[id*='FetchIDV']",
        "button[id*='FetchIDV']",
        "a:has-text('Get Coverage Details')",
        "a:has-text('Coverage Details')",
        "input[value*='Coverage']:not(#btnReady)",
        "input[id*='Coverage']:not(#btnReady)",
        "input[type='submit'][value*='Get']:not(#btnReady)",
        "input[type='button'][value*='Get']:not(#btnReady)",
    )
    excluded_action_button_id: str = "btnReady"
    calculate_premium_selectors: tuple[str, ...] = (
        "input[value*='Calculate Premium']",
        "button:has-text('Calculate Premium')",
        "#btnCalculatePremium",
        "input[id*='CalculatePremium']",
        "input[type='submit'][value*='Calculate']",
        "input[type='button'][value*='Calculate']",
        "a:has-text('Calculate Premium')",
        "#btnCalculate",
        "input[value*='Calculate']",
        "button:has-text('Calculate')",
    )
    continue_to_buy_selector: str = (
        "#continueToBuy, input[value='Continue to Buy'], button:has-text('Continue to Buy')"
    )
    proposal_url_marker: str = "proposalnumber"
    popup_close_selectors: tuple[str, ...] = (
        ".k-window-actions a.k-window-action",
        ".k-window-actions .k-i-close",
        ".k-window .k-i-close",
        "a[aria-label='Close']",
        ".modal-header .close",
        "button.close",
        "#window a.k-window-action",
        ".k-window-titlebar .k-i-close",
    )
    confirm_button_texts: tuple[str, ...] = ("yes", "proceed", "ok", "continue", "confirm")

    # Wait budgets (multipliers or overrides derived dynamically from base timeout)
    ajax_wait_ms: int = 10000
    coverage_load_timeout_ms: int = 45000
    proposal_navigation_timeout_ms: int = 60000
    site_message_watch_ms: int = 1200

    @classmethod
    def from_env(cls) -> PortalConfig:
        """Load PortalConfig with optional JSON file and environment overrides."""
        overrides: dict[str, Any] = {}
        config_file = os.getenv("PORTAL_CONFIG_FILE", "").strip()
        if config_file:
            path = Path(config_file)
            if not path.is_absolute():
                path = PROJECT_ROOT / path
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    overrides.update(raw)

        def _csv(env_name: str) -> tuple[str, ...] | None:
            raw = os.getenv(env_name, "").strip()
            if not raw:
                return None
            return tuple(part.strip() for part in raw.split(",") if part.strip())

        def _int_env(env_name: str) -> int | None:
            raw = os.getenv(env_name, "").strip()
            if not raw:
                return None
            val = int(raw)
            if val <= 0:
                raise ValueError(f"{env_name} must be a positive integer.")
            return val

        def _str_env(env_name: str) -> str | None:
            raw = os.getenv(env_name, "").strip()
            return raw or None

        field_overrides: dict[str, Any] = {}
        dc_fields = cls.__dataclass_fields__
        for key, value in overrides.items():
            dc_field = dc_fields.get(key)
            if dc_field is None:
                continue
            if isinstance(dc_field.default, tuple) and isinstance(value, list):
                field_overrides[key] = tuple(value)
            elif "tuple[" in str(dc_field.type) and isinstance(value, dict):
                field_overrides[key] = {
                    k: tuple(v) if isinstance(v, list) else v for k, v in value.items()
                }
            else:
                field_overrides[key] = value

        if v := _str_env("PORTAL_LOGIN_PATH_MARKER"):
            field_overrides["login_path_marker"] = v
        if v := _csv("PORTAL_FALLBACK_TW_PATHS"):
            field_overrides["fallback_tw_paths"] = v
        if v := _csv("PORTAL_NEW_SUBPRODUCT_KEYWORDS"):
            field_overrides["new_vehicle_subproduct_keywords"] = v
        if v := _int_env("PORTAL_MIN_VALID_IDV"):
            field_overrides["min_valid_idv_threshold"] = v
        if v := _int_env("PORTAL_CAPTCHA_LENGTH"):
            field_overrides["captcha_expected_length"] = v
        if v := _int_env("PORTAL_AJAX_WAIT_MS"):
            field_overrides["ajax_wait_ms"] = v
        if v := _int_env("PORTAL_COVERAGE_LOAD_TIMEOUT_MS"):
            field_overrides["coverage_load_timeout_ms"] = v
        if v := _int_env("PORTAL_PROPOSAL_NAV_TIMEOUT_MS"):
            field_overrides["proposal_navigation_timeout_ms"] = v
        if v := _int_env("PORTAL_SITE_MESSAGE_WATCH_MS"):
            field_overrides["site_message_watch_ms"] = v

        return cls(**field_overrides)

    @classmethod
    def from_db_and_env(
        cls, db_portal_config: Mapping[str, Any] | None = None
    ) -> PortalConfig:
        """Load PortalConfig from env/JSON first, then apply dynamic DB overrides."""
        base = cls.from_env()
        if not db_portal_config:
            return base

        dc_fields = {f.name: f for f in fields(cls)}
        updates: dict[str, Any] = {}
        for key, value in db_portal_config.items():
            dc_field = dc_fields.get(key)
            if dc_field is None or value is None:
                continue
            current_default = getattr(base, key)
            if isinstance(current_default, tuple) and isinstance(value, list):
                updates[key] = tuple(value)
            elif "tuple[" in str(dc_field.type) and isinstance(value, dict):
                updates[key] = {
                    k: tuple(v) if isinstance(v, list) else v for k, v in value.items()
                }
            else:
                updates[key] = value
        if not updates:
            return base
        merged = {f.name: getattr(base, f.name) for f in fields(cls)}
        merged.update(updates)
        return cls(**merged)
