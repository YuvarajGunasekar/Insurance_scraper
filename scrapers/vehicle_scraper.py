"""
End-to-end vehicle coverage scraper — IndusInd Smartzone.

Orchestrates login, Two-Wheeler vehicle form filling, cover configuration,
premium summary scraping, PostgreSQL persistence, and optional proposal/payment steps
using Page Object classes and DB-driven inputs.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from playwright.sync_api import Page, sync_playwright

from config.portal_config import PortalConfig
from config.settings import Settings, load_project_env
from db.automation_config_client import get_active_automation_config
from db.cover_registry import cover_boolean_fields, validate_workflow_rules
from db.postgres_client import ensure_table, save_coverage
from db.scrape_input_client import get_latest_scrape_input, get_scrape_input_by_id
from pages.login_page import LoginPage
from pages.proposal_page import ProposalPage
from pages.vehicle_details_page import (
    AddressInput,
    CoverageDetails,
    CoverDetailsInput,
    CustomerInput,
    SiteRejectedQuote,
    VehicleDetailsPage,
    VehicleFormInput,
    clean_model_string,
    site_error_lines,
)
from utils.artifacts import capture_screenshot
from utils.logger import configure_logger


def _load_db_row(quote_id: int | None = None) -> dict:
    """Load the requested or latest active scrape row; fail cleanly when absent."""
    row = get_scrape_input_by_id(quote_id) if quote_id is not None else get_latest_scrape_input()
    if row is None:
        if quote_id is not None:
            raise RuntimeError(f"Scrape-input row id={quote_id} does not exist in the database.")
        raise RuntimeError("No active scrape-input row exists in the database.")
    logging.getLogger("scrape_api").info(
        "[DB] Loaded active scrape-input id=%s.", row.get("id")
    )
    return row


def _required_db_value(db: dict, key: str) -> str:
    value = db.get(key)
    if value is None or not str(value).strip():
        raise ValueError(f"Active DB scrape-input is missing required value: {key}")
    return str(value).strip()


def _optional_db_value(db: dict, key: str) -> str:
    value = db.get(key)
    return "" if value is None else str(value).strip()


def _required_db_bool(db: dict, key: str) -> bool:
    value = db.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"Active DB scrape-input is missing boolean value: {key}")
    return value


def _normalize_policy_start_date(value: str, today: date | None = None) -> str:
    """Validate the DB policy date; auto-advance to today if stored date is in the past."""
    _today = today or date.today()
    parsed = None
    for date_format in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(value, date_format).date()
            break
        except ValueError:
            continue
    if parsed is None:
        raise ValueError(
            "Active DB scrape-input policy_start_date must use DD-MM-YYYY or YYYY-MM-DD."
        )
    if parsed < _today:
        logging.getLogger("scrape_api").warning(
            "policy_start_date '%s' is in the past; auto-advancing to today (%s).",
            value,
            _today.strftime("%d-%m-%Y"),
        )
        return _today.strftime("%d-%m-%Y")
    return parsed.strftime("%d-%m-%Y")


def _build_vehicle_input(db: dict) -> VehicleFormInput:
    try:
        discount = int(_required_db_value(db, "discount_percent"))
    except ValueError as exc:
        raise ValueError("Active DB scrape-input discount_percent must be an integer.") from exc

    model = clean_model_string(_required_db_value(db, "make_model_variant"))
    if not model:
        raise ValueError("Active DB scrape-input make_model_variant is invalid.")

    idv = _required_db_value(db, "idv")
    try:
        idv_number = idv.split(":", 1)[1] if idv.lower().startswith("auto:") else idv
        if idv.lower() == "auto" or float(idv_number) <= 0:
            raise ValueError
    except ValueError as exc:
        raise ValueError(
            "Active DB scrape-input idv must be a positive number or auto:<percentage>."
        ) from exc

    policy_start_date = _normalize_policy_start_date(
        _required_db_value(db, "policy_start_date")
    )
    return VehicleFormInput(
        registration_number=_required_db_value(db, "registration_number"),
        rto_location=_required_db_value(db, "rto_location"),
        manufacturing_year=_required_db_value(db, "manufacturing_year"),
        manufacturing_month=_required_db_value(db, "manufacturing_month"),
        purchase_registration_date=_required_db_value(db, "purchase_date"),
        policy_start_date=policy_start_date,
        make_model_variant=model,
        idv=idv,
        fuel_type=_required_db_value(db, "fuel_type"),
        business_type=_required_db_value(db, "business_type"),
        customer_type=_required_db_value(db, "customer_type"),
        ncb_eligibility=_required_db_value(db, "ncb_eligibility"),
        data_discount_percent=discount,
        is_new_vehicle=_required_db_bool(db, "is_new_vehicle"),
        engine_number=_optional_db_value(db, "engine_number"),
        chassis_number=_optional_db_value(db, "chassis_number"),
        seating_capacity=_optional_db_value(db, "seating_capacity"),
        vehicle_segment=_optional_db_value(db, "vehicle_segment"),
    )


def _build_cover_details_input(db: dict) -> CoverDetailsInput:
    values: dict[str, object] = {}
    for field_name in cover_boolean_fields():
        key = f"cover_{field_name}"
        if field_name == "helmet_cover" and db.get(key) is None:
            values[field_name] = False
        else:
            values[field_name] = _required_db_bool(db, key)
    if values["nil_depreciation"]:
        values["nil_depreciation_first_time"] = _required_db_bool(
            db, "cover_nil_depreciation_first_time"
        )
    else:
        values["nil_depreciation_first_time"] = db.get(
            "cover_nil_depreciation_first_time"
        )
    return CoverDetailsInput(
        **values,
        tppd_limit=_required_db_value(db, "cover_tppd_limit"),
        cpa_tenure=_required_db_value(db, "cover_cpa_tenure"),
    )


def _build_customer_input(db: dict) -> CustomerInput:
    return CustomerInput(
        customer_type=_required_db_value(db, "customer_type"),
        first_name=_optional_db_value(db, "cust_first_name"),
        middle_name=_optional_db_value(db, "cust_middle_name"),
        last_name=_optional_db_value(db, "cust_last_name"),
        dob=_optional_db_value(db, "cust_dob"),
        pan=_optional_db_value(db, "cust_pan"),
        gender=_optional_db_value(db, "cust_gender"),
        occupation=_optional_db_value(db, "cust_occupation"),
        marital_status=_optional_db_value(db, "cust_marital_status"),
        mobile=_optional_db_value(db, "cust_mobile"),
        email=_optional_db_value(db, "cust_email"),
        aadhar=_optional_db_value(db, "cust_aadhar"),
        nationality=_optional_db_value(db, "cust_nationality"),
        registered_under_gst=_optional_db_value(db, "cust_registered_gst"),
        related_party=_optional_db_value(db, "cust_related_party"),
        nominee_name=_optional_db_value(db, "nominee_name"),
        nominee_dob=_optional_db_value(db, "nominee_dob"),
        nominee_relation=_optional_db_value(db, "nominee_relation"),
        nominee_age=_optional_db_value(db, "nominee_age"),
    )


def _build_address_input(db: dict) -> AddressInput:
    mobile = _optional_db_value(db, "addr_mobile") or _optional_db_value(db, "cust_mobile")
    email = _optional_db_value(db, "addr_email") or _optional_db_value(db, "cust_email")
    return AddressInput(
        flat=_optional_db_value(db, "addr_flat"),
        building=_optional_db_value(db, "addr_building"),
        street=_optional_db_value(db, "addr_street"),
        landmark=_optional_db_value(db, "addr_landmark"),
        pincode=_optional_db_value(db, "addr_pincode"),
        state=_optional_db_value(db, "addr_state"),
        city=_optional_db_value(db, "addr_city"),
        mobile=mobile,
        email=email,
        same_as_comm=_required_db_bool(db, "addr_perm_same_as_comm"),
        perm_flat=_optional_db_value(db, "perm_flat"),
        perm_building=_optional_db_value(db, "perm_building"),
        perm_street=_optional_db_value(db, "perm_street"),
        perm_landmark=_optional_db_value(db, "perm_landmark"),
        perm_pincode=_optional_db_value(db, "perm_pincode"),
        perm_state=_optional_db_value(db, "perm_state"),
        perm_city=_optional_db_value(db, "perm_city"),
    )


def _wait_for_browser_review(page: Page, logger: logging.Logger, seconds: int) -> None:
    if seconds <= 0:
        return
    logger.info("Keeping the browser open for %d s before closing.", seconds)
    try:
        page.wait_for_timeout(seconds * 1000)
    except KeyboardInterrupt:
        logger.info("Browser review interrupted; closing the browser.")


def install_page_guards(context, page: Page, logger: logging.Logger):
    """Attach dialog logging/dismissal and popup blocker guards to a Playwright page."""
    def _log_dialog(dialog) -> None:
        logger.warning("Site %s box: %s", dialog.type, dialog.message)
        try:
            dialog.dismiss()
        except Exception:
            pass

    page.on("dialog", _log_dialog)
    context.add_init_script(
        """(() => {
            const realOpen = window.open;
            window.open = function (url, ...rest) {
                const u = String(url || '');
                if (u === '' || u === 'about:blank' || /videochat/i.test(u)) {
                    const sink = new Proxy(function () {}, {
                        get: (t, p) => (p === 'closed' ? false : (typeof p === 'symbol' ? undefined : sink)),
                        set: () => true,
                        apply: () => sink,
                    });
                    return sink;
                }
                return realOpen.call(window, url, ...rest);
            };
        })();"""
    )
    return _log_dialog


def load_automation_inputs(quote_id: int | None = None) -> dict:
    """Load and validate the active DB quote row upfront before opening a browser."""
    ensure_table()
    db_row = _load_db_row(quote_id=quote_id)
    validate_workflow_rules(db_row)
    # Validate all required fields now so errors surface before the browser opens.
    # Results are discarded here — execute_automation_on_page builds them again from
    # the same db_row, which is cheap (pure Python dict lookups).
    _build_vehicle_input(db_row)
    _build_cover_details_input(db_row)
    _build_customer_input(db_row)
    _build_address_input(db_row)
    return db_row


def execute_automation_on_page(
    page: Page,
    settings: Settings,
    portal_config: PortalConfig,
    logger: logging.Logger,
    db_row: dict,
    *,
    fallback_dialog_handler=None,
    scrape_type: str = "full",
) -> str:
    """Run the full post-login vehicle, cover, premium, DB save, and proposal workflow."""
    scrape_input_id = int(_required_db_value(db_row, "id"))
    vehicle = _build_vehicle_input(db_row)
    cover_input = _build_cover_details_input(db_row)
    customer = _build_customer_input(db_row)
    address = _build_address_input(db_row)

    logger.info(
        "Vehicle scraper started | type=%s | reg=%s | rto=%s | model=%s | "
        "mfg=%s/%s | policy_start=%s | fuel=%s | business=%s | new=%s",
        scrape_type,
        vehicle.registration_number or "(new)",
        vehicle.rto_location or "(not set)",
        vehicle.make_model_variant or "(not set)",
        vehicle.manufacturing_year,
        vehicle.manufacturing_month,
        vehicle.policy_start_date,
        vehicle.fuel_type,
        vehicle.business_type,
        vehicle.is_new_vehicle,
    )

    capture_screenshot(page, settings.screenshots_dir, "post-login-dashboard", logger)

    vehicle_page = VehicleDetailsPage(page, settings, logger, portal_config=portal_config)
    proposal_page = ProposalPage(page, settings, logger, portal_config=portal_config)

    if not vehicle_page.navigate_to_two_wheeler_form():
        raise RuntimeError("Could not reach Vehicle Details form.")

    click_get_cov = _required_db_bool(db_row, "click_get_coverage_details")
    click_calc_prem = _required_db_bool(db_row, "click_calculate_premium")

    vehicle_page.fill_vehicle_details(vehicle, click_get_cov)
    cover_scraped = vehicle_page.scrape_and_fill_cover_details(
        cover_input,
        get_coverage_details=click_get_cov,
        calculate_premium=click_calc_prem,
    )

    errors = site_error_lines(page)
    if errors:
        for line in errors:
            logger.warning("Site refused the quote: %s", line)
    elif page.locator("#txtFirstName, input[name*='FirstName'], input[id*='FirstName']").count() > 0:
        proposal_page.fill_quote_page_customer_if_present(customer, address)

    coverage: CoverageDetails = vehicle_page.scrape_premium_summary(vehicle, cover_scraped)
    has_premium = any(
        (
            coverage.total_premium,
            coverage.net_premium,
            coverage.base_od_premium,
            coverage.tp_premium,
        )
    )
    # Re-use the error list already fetched above; only re-query if none were found.
    if not errors:
        errors = site_error_lines(page)
    if not has_premium and errors:
        capture_screenshot(page, settings.screenshots_dir, "site-refused-quote", logger)
        raise SiteRejectedQuote(
            f"The insurer's site refused to price this quote "
            f"(model={coverage.make_model_variant}; RTO={coverage.rto_location}; "
            f"IDV={coverage.idv}): " + " | ".join(errors)
        )
    if not has_premium and click_calc_prem:
        raise RuntimeError(
            "The active DB row requested premium calculation, but no premium amount was found."
        )

    row_id = save_coverage(
        coverage,
        scrape_input_id=scrape_input_id,
        vehicle=vehicle,
        customer=customer,
        address=address,
    )
    logger.info("Coverage saved across relational tables | quote_id=%d", row_id)

    if has_premium and _required_db_bool(db_row, "continue_to_buy"):
        try:
            if proposal_page.continue_to_proposal(settings.logs_dir):
                proposal_page.fill_customer_and_address(customer, address)
                if _required_db_bool(db_row, "validate_customer"):
                    reasons = proposal_page.validate_customer(
                        fallback_dialog_handler=fallback_dialog_handler
                    )
                    has_vehicle_section = page.evaluate(
                        "() => !!(document.getElementById('EngineNumberVehicle') || document.getElementById('ChasisNumberVehicle'))"
                    )
                    if not reasons or has_vehicle_section:
                        proposal_page.fill_proposal_vehicle_and_complete(
                            vehicle,
                            customer,
                            address,
                            cover_input,
                            db_row,
                            fallback_dialog_handler=fallback_dialog_handler,
                        )
        except Exception as exc:
            logger.error("Continue to Buy step failed: %s", exc)
            capture_screenshot(page, settings.screenshots_dir, "continue-to-buy-failed", logger)
            raise

    return (
        f"Coverage scraped and saved | "
        f"reg={coverage.registration_number or 'NEW'} | "
        f"model={coverage.make_model_variant} | "
        f"IDV={coverage.idv} | "
        f"OD={coverage.base_od_premium} | "
        f"TP={coverage.tp_premium} | "
        f"Total={coverage.total_premium} | "
        f"Proposal={coverage.proposal_number} | "
        f"TraceID={coverage.trace_id} | "
        f"ExShowroom={coverage.ex_showroom_price} | "
        f"OD_covers={len(cover_scraped.get('od_covers', []))} | "
        f"Liability_covers={len(cover_scraped.get('liability_covers', []))} | "
        f"Addon_covers={len(cover_scraped.get('addon_covers', []))} | "
        f"DB row_id={row_id}"
    )


def scrape_vehicle_coverage(
    website_url: str | None = None,
    username: str | None = None,
    password: str | None = None,
    scrape_type: str = "full",
    quote_id: int | None = None,
    config_id: int | None = None,
) -> str:
    """Login, fill quote, scrape covers/premium, save to Postgres, and complete proposal."""
    load_project_env()
    db_row = load_automation_inputs(quote_id=quote_id)

    raw_cfg_id = config_id if config_id is not None else db_row.get("automation_config_id")
    resolved_cfg_id = int(raw_cfg_id) if raw_cfg_id is not None else None
    db_config = get_active_automation_config(config_id=resolved_cfg_id)
    if resolved_cfg_id is not None and db_config is None:
        raise RuntimeError(f"Automation config id={resolved_cfg_id} does not exist in the database.")

    settings = Settings.resolve(
        db_config=db_config,
        username=username,
        password=password,
        base_url=website_url,
    )
    portal_config = PortalConfig.from_db_and_env(
        db_config.get("portal_config") if isinstance(db_config, dict) else None
    )
    logger = configure_logger(settings.logs_dir)

    with sync_playwright() as playwright:
        browser_type = getattr(playwright, settings.browser)
        browser = browser_type.launch(headless=settings.headless)
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(settings.timeout_ms)
        page.set_default_navigation_timeout(settings.navigation_timeout_ms)

        dialog_handler = install_page_guards(context, page, logger)

        try:
            login_page = LoginPage(page, settings, logger, portal_config=portal_config)
            if not login_page.login(max_attempts=settings.login_max_attempts):
                raise RuntimeError("Login failed — cannot proceed.")
            return execute_automation_on_page(
                page,
                settings,
                portal_config,
                logger,
                db_row,
                fallback_dialog_handler=dialog_handler,
                scrape_type=scrape_type,
            )
        finally:
            if settings.keep_browser_open_seconds > 0 and not settings.headless:
                _wait_for_browser_review(page, logger, settings.keep_browser_open_seconds)
            context.close()
            browser.close()


if __name__ == "__main__":
    print(scrape_vehicle_coverage())
