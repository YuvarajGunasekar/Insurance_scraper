"""Tests verifying full DB-driven automation without requiring request body inputs."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.requests import Request

import api.main as api_main
import api.routes as api_routes
import api.schemas as api_schemas
import api.service as api_service
from api.task_manager import ScrapeTask, TaskManager, TaskStatus, TaskSubmission
from config.portal_config import PortalConfig
from config.settings import Settings
from db.automation_config_client import sanitize_automation_config, save_automation_config
from scrapers.vehicle_scraper import _build_address_input


def _make_dummy_request(app_state: SimpleNamespace) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/scrape",
        "headers": [],
        "app": SimpleNamespace(state=app_state),
    }
    return Request(scope)


def test_settings_resolve_prefers_db_config_over_env(monkeypatch) -> None:
    monkeypatch.setenv("BASE_URL", "https://env-only.example/login")
    monkeypatch.setenv("HEADLESS", "false")
    monkeypatch.setenv("TIMEOUT_MS", "5000")

    db_cfg = {
        "website_url": "https://db-portal.example/login",
        "username": "db-user",
        "password": "db-secret-password",
        "username_selector": "#dbUser",
        "password_selector": "#dbPass",
        "login_button_selector": "#dbSubmit",
        "success_selector": "#dbHome",
        "captcha_selector": "#dbCaptcha",
        "browser": "firefox",
        "headless": True,
        "timeout_ms": 15000,
        "vehicle_details_url": "https://db-portal.example/tw",
    }

    settings = Settings.resolve(db_config=db_cfg)
    assert settings.base_url == "https://db-portal.example/login"
    assert settings.username == "db-user"
    assert settings.password == "db-secret-password"
    assert settings.username_selector == "#dbUser"
    assert settings.password_selector == "#dbPass"
    assert settings.login_button_selector == "#dbSubmit"
    assert settings.success_selector == "#dbHome"
    assert settings.captcha_selector == "#dbCaptcha"
    assert settings.browser == "firefox"
    assert settings.headless is True
    assert settings.timeout_ms == 15000
    assert settings.vehicle_details_url == "https://db-portal.example/tw"


def test_portal_config_from_db_and_env_applies_dynamic_overrides(monkeypatch) -> None:
    monkeypatch.setenv("PORTAL_MIN_VALID_IDV", "7500")
    cfg = PortalConfig.from_db_and_env(
        {
            "min_valid_idv_threshold": 12000,
            "fallback_tw_paths": ["/db/tw/entry"],
            "business_type_values": {"new": "9"},
        }
    )
    assert cfg.min_valid_idv_threshold == 12000
    assert cfg.fallback_tw_paths == ("/db/tw/entry",)
    assert cfg.business_type_values == {"new": "9"}


def test_build_address_input_includes_permanent_address_fields() -> None:
    addr = _build_address_input(
        {
            "addr_flat": "12A",
            "addr_building": "Palm",
            "addr_street": "MG Road",
            "addr_landmark": "Park",
            "addr_pincode": "560001",
            "addr_state": "Karnataka",
            "addr_city": "Bengaluru",
            "cust_mobile": "9999999999",
            "cust_email": "user@example.com",
            "addr_perm_same_as_comm": False,
            "perm_flat": "99B",
            "perm_building": "Cedar",
            "perm_street": "2nd Cross",
            "perm_landmark": "Lake",
            "perm_pincode": "600001",
            "perm_state": "Tamil Nadu",
            "perm_city": "Chennai",
        }
    )
    assert addr.same_as_comm is False
    assert addr.perm_flat == "99B"
    assert addr.perm_building == "Cedar"
    assert addr.perm_street == "2nd Cross"
    assert addr.perm_landmark == "Lake"
    assert addr.perm_pincode == "600001"
    assert addr.perm_state == "Tamil Nadu"
    assert addr.perm_city == "Chennai"


def test_sanitize_automation_config_removes_plaintext_password() -> None:
    sanitized = sanitize_automation_config(
        {
            "id": 1,
            "profile_name": "default",
            "website_url": "https://portal.example/",
            "username": "agent1",
            "password": "super-secret-password",
            "is_active": True,
        }
    )
    assert "password" not in sanitized
    assert sanitized["has_password"] is True


def test_save_automation_config_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="website_url"):
        save_automation_config({"website_url": "not-a-url", "username": "u", "password": "p"})
    with pytest.raises(ValueError, match="username and password"):
        save_automation_config({"website_url": "https://portal.example", "username": "", "password": "p"})


def test_start_scrape_without_request_body_reads_everything_from_db(monkeypatch) -> None:
    monkeypatch.setattr(api_routes, "ensure_table", lambda: None)
    monkeypatch.setattr(
        api_routes,
        "get_latest_scrape_input",
        lambda: {"id": 42, "quote_id": 42, "automation_config_id": 7},
    )
    monkeypatch.setattr(
        api_routes,
        "get_active_automation_config",
        lambda config_id=None: {
            "id": 7,
            "website_url": "https://portal.example/login",
            "username": "db-agent",
            "password": "db-password",
            "allowed_hosts": "portal.example",
            "scraper_callable": "scrapers.vehicle_scraper:scrape_vehicle_coverage",
        },
    )
    monkeypatch.setattr(api_service, "dotenv_values", lambda _: {})
    monkeypatch.delenv("API_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("SCRAPER_CALLABLE", raising=False)
    monkeypatch.delenv("BASE_URL", raising=False)
    monkeypatch.setattr(api_routes, "load_scraper_callable", lambda _override=None: object())

    captured = {}

    def fake_run_scraper(scraper, website_url, username, password, scrape_type, **kwargs):
        captured.update(
            website_url=website_url,
            username=username,
            password=password,
            scrape_type=scrape_type,
            kwargs=kwargs,
        )
        return "ok"

    class DummyTaskManager:
        def submit(self, website_url, scrape_type, work, *, dedupe_token):
            work()
            now = datetime.now(timezone.utc)
            task = ScrapeTask(
                task_id=uuid4(),
                website_url=website_url,
                scrape_type=scrape_type,
                status=TaskStatus.PENDING,
                created_at=now,
                updated_at=now,
            )
            return TaskSubmission(task=task, deduplicated=False)

    monkeypatch.setattr(api_routes, "run_scraper", fake_run_scraper)
    req = _make_dummy_request(SimpleNamespace(task_manager=DummyTaskManager()))

    accepted = api_routes.start_scrape(req, payload=None)
    assert accepted.status == "pending"
    assert captured == {
        "website_url": "https://portal.example/login",
        "username": "db-agent",
        "password": "db-password",
        "scrape_type": "full",
        "kwargs": {"quote_id": 42, "config_id": 7},
    }


def test_start_scrape_without_active_db_quote_returns_404(monkeypatch) -> None:
    monkeypatch.setattr(api_routes, "ensure_table", lambda: None)
    monkeypatch.setattr(api_routes, "get_latest_scrape_input", lambda: None)

    req = _make_dummy_request(SimpleNamespace(task_manager=None))
    with pytest.raises(HTTPException) as exc_info:
        api_routes.start_scrape(req, payload=None)
    assert exc_info.value.status_code == 404


def test_start_login_without_request_body_reads_everything_from_db(monkeypatch) -> None:
    monkeypatch.setattr(api_routes, "ensure_table", lambda: None)
    db_cfg = {
        "id": 9,
        "website_url": "https://portal.example/login",
        "username": "db-login-user",
        "password": "db-login-pass",
        "allowed_hosts": "portal.example",
    }
    monkeypatch.setattr(
        api_routes,
        "get_active_automation_config",
        lambda config_id=None: db_cfg,
    )
    monkeypatch.setattr(api_service, "dotenv_values", lambda _: {})
    monkeypatch.delenv("API_ALLOWED_HOSTS", raising=False)

    captured = {}

    class DummyLoginManager:
        def start_login(
            self,
            website_url,
            username,
            password,
            *,
            db_config=None,
            quote_id=None,
            run_full_automation=True,
        ):
            captured.update(
                website_url=website_url,
                username=username,
                password=password,
                db_config=db_config,
                quote_id=quote_id,
                run_full_automation=run_full_automation,
            )
            now = datetime.now(timezone.utc)
            task = SimpleNamespace(
                task_id=uuid4(),
                status=SimpleNamespace(value="pending"),
                created_at=now,
                updated_at=now,
            )
            return SimpleNamespace(task=task, deduplicated=False)

    req = _make_dummy_request(SimpleNamespace(login_task_manager=DummyLoginManager()))
    accepted = api_routes.start_login(req, payload=None)
    assert accepted.status == "pending"
    assert captured["website_url"] == "https://portal.example/login"
    assert captured["username"] == "db-login-user"
    assert captured["password"] == "db-login-pass"
    assert captured["db_config"] == db_cfg
    assert captured["run_full_automation"] is True


def test_start_login_with_only_username_and_password_triggers_full_automation(
    monkeypatch,
) -> None:
    monkeypatch.setattr(api_routes, "ensure_table", lambda: None)
    db_cfg = {
        "id": 11,
        "website_url": "https://portal.example/login",
        "username": "stored-user",
        "password": "stored-password",
        "allowed_hosts": "portal.example",
    }
    monkeypatch.setattr(
        api_routes,
        "get_active_automation_config",
        lambda config_id=None: db_cfg,
    )
    monkeypatch.setattr(api_service, "dotenv_values", lambda _: {})
    monkeypatch.delenv("API_ALLOWED_HOSTS", raising=False)

    captured = {}

    class DummyLoginManager:
        def start_login(
            self,
            website_url,
            username,
            password,
            *,
            db_config=None,
            quote_id=None,
            run_full_automation=True,
        ):
            captured.update(
                website_url=website_url,
                username=username,
                password=password,
                db_config=db_config,
                quote_id=quote_id,
                run_full_automation=run_full_automation,
            )
            now = datetime.now(timezone.utc)
            task = SimpleNamespace(
                task_id=uuid4(),
                status=SimpleNamespace(value="pending"),
                created_at=now,
                updated_at=now,
            )
            return SimpleNamespace(task=task, deduplicated=False)

    payload = api_schemas.LoginRequest.model_validate(
        {"username": "req-user", "password": "req-password"}
    )
    req = _make_dummy_request(SimpleNamespace(login_task_manager=DummyLoginManager()))
    accepted = api_routes.start_login(req, payload=payload)
    assert accepted.status == "pending"
    assert captured["website_url"] == "https://portal.example/login"
    assert captured["username"] == "req-user"
    assert captured["password"] == "req-password"
    assert captured["run_full_automation"] is True


def test_login_task_manager_runs_full_automation_after_login_succeeds(
    monkeypatch, tmp_path
) -> None:
    import api.login_tasks as login_tasks

    monkeypatch.setattr(
        login_tasks,
        "load_automation_inputs",
        lambda quote_id=None: {"id": 55, "automation_config_id": None},
    )

    class DummyPage:
        def set_default_timeout(self, _ms):
            pass

        def set_default_navigation_timeout(self, _ms):
            pass

        def screenshot(self, **_kwargs):
            pass

    class DummyContext:
        def new_page(self):
            return DummyPage()

        def close(self):
            pass

    class DummyBrowser:
        def new_context(self):
            return DummyContext()

        def close(self):
            pass

    class DummyPlaywright:
        chromium = SimpleNamespace(launch=lambda headless=False: DummyBrowser())

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(login_tasks, "sync_playwright", lambda: DummyPlaywright())
    monkeypatch.setattr(login_tasks, "install_page_guards", lambda *args: None)
    monkeypatch.setattr(login_tasks, "capture_screenshot", lambda *args, **kwargs: None)

    class FakeLoginPage:
        def __init__(self, page, settings, logger, captcha_wait=None, portal_config=None):
            self.settings = settings

        def login(self, max_attempts=1):
            return True

    monkeypatch.setattr(login_tasks, "LoginPage", FakeLoginPage)
    monkeypatch.setattr(
        login_tasks,
        "execute_automation_on_page",
        lambda page, settings, portal_config, logger, db_row, **kwargs: (
            f"Coverage scraped and saved | DB row_id={db_row['id']}"
        ),
    )

    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    manager = login_tasks.LoginTaskManager(logger)
    submission = manager.start_login(
        "https://portal.example/login",
        "req-user",
        "req-password",
        db_config={
            "website_url": "https://portal.example/login",
            "username_selector": "#user",
            "password_selector": "#pass",
            "login_button_selector": "#btn",
            "headless": True,
        },
        run_full_automation=True,
    )
    thread = manager._threads[submission.task.task_id]
    thread.join(timeout=5)
    done_task = manager.get(submission.task.task_id)
    assert done_task is not None
    assert done_task.status == login_tasks.LoginTaskStatus.COMPLETED
    assert done_task.login_succeeded is True
    assert done_task.result_summary == "Coverage scraped and saved | DB row_id=55"


def test_login_page_handle_captcha_skips_refresh_loop_when_ocr_missing(monkeypatch) -> None:
    import pages.login_page as login_page_mod

    monkeypatch.setattr(login_page_mod, "_ocr_dependencies_available", lambda: False)
    refreshed = {"count": 0}
    manual_called = {"count": 0}

    class DummyLocator:
        def wait_for(self, **_kwargs):
            pass

    class DummyPage:
        def locator(self, _sel):
            return DummyLocator()

    settings = Settings.resolve(
        db_config={
            "website_url": "https://portal.example/login",
            "username": "u",
            "password": "p",
            "captcha_selector": "#CaptchaInputText",
            "allow_manual_captcha_fallback": True,
        }
    )
    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    lp = login_page_mod.LoginPage(
        DummyPage(),
        settings,
        logger,
        captcha_wait=lambda: manual_called.__setitem__("count", manual_called["count"] + 1),
    )
    lp._refresh_captcha = lambda: refreshed.__setitem__("count", refreshed["count"] + 1)
    lp.handle_captcha()

    assert refreshed["count"] == 0
    assert manual_called["count"] == 1


def test_wait_for_manual_captcha_detects_browser_login_completion(monkeypatch) -> None:
    import api.login_tasks as login_tasks

    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    manager = login_tasks.LoginTaskManager(logger)
    tid = uuid4()
    now = datetime.now(timezone.utc)
    from threading import Event

    manager._tasks[tid] = login_tasks.LoginTask(
        task_id=tid,
        website_url="https://portal.example/login",
        status=login_tasks.LoginTaskStatus.RUNNING,
        created_at=now,
        updated_at=now,
        continue_event=Event(),
        cancel_event=Event(),
    )

    checks = {"n": 0}

    class DummyPage:
        def wait_for_timeout(self, _ms):
            pass

    def fake_completed(_page, _settings, _portal):
        checks["n"] += 1
        return checks["n"] >= 2

    monkeypatch.setattr(manager, "_browser_login_completed", fake_completed)
    settings = Settings.resolve(
        db_config={
            "website_url": "https://portal.example/login",
            "username": "u",
            "password": "p",
        }
    )
    manager._wait_for_manual_captcha(
        tid,
        5.0,
        page=DummyPage(),
        settings=settings,
        portal_config=PortalConfig.from_env(),
    )
    assert checks["n"] == 2
    assert manager.get(tid).status == login_tasks.LoginTaskStatus.RUNNING


def test_load_automation_inputs_validates_policy_start_date_upfront(monkeypatch) -> None:
    import scrapers.vehicle_scraper as vs

    monkeypatch.setattr(vs, "ensure_table", lambda: None)
    row = {
        "id": 4,
        "registration_number": "TN01AB1234",
        "rto_location": "Chennai",
        "make_model_variant": "Honda Activa",
        "manufacturing_year": "2024",
        "manufacturing_month": "JAN",
        "fuel_type": "Petrol",
        "business_type": "Rollover",
        "customer_type": "Individual",
        "is_new_vehicle": False,
        "idv": "50000",
        "ncb_eligibility": "20",
        "discount_percent": 0,
        "purchase_date": "01-01-2024",
        "policy_start_date": "26-11-2026",
        "cover_tppd_limit": "6000",
        "cover_cpa_tenure": "1",
        "addr_perm_same_as_comm": True,
        "continue_to_buy": False,
        "validate_customer": False,
        "upload_document": False,
        "save_proposal": False,
        "proceed_to_payment": False,
        "click_get_coverage_details": True,
        "click_calculate_premium": True,
        "is_active": True,
    }
    from db.cover_registry import cover_boolean_fields

    for field in cover_boolean_fields():
        row[f"cover_{field}"] = False

    monkeypatch.setattr(vs, "_load_db_row", lambda quote_id=None: row)
    with pytest.raises(ValueError, match="is in the past"):
        vs.load_automation_inputs()


def test_expand_section_does_not_click_when_not_collapsed() -> None:
    from pages.kendo_helpers import expand_section

    captured = {}

    class DummyPage:
        def evaluate(self, script, arg):
            captured["script"] = script
            captured["arg"] = arg
            return False

    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    expand_section(DummyPage(), "Cover Details", logger)
    assert captured["arg"] == "Cover Details"
    assert "explicitlyCollapsed" in captured["script"]
    assert "aria === null" not in captured["script"]


def test_cover_builder_defaults_helmet_cover_false_and_supports_nil_dep() -> None:
    from db.cover_registry import cover_boolean_fields
    from scrapers.vehicle_scraper import _build_cover_details_input

    row = {f"cover_{f}": False for f in cover_boolean_fields() if f != "helmet_cover"}
    row["cover_nil_depreciation"] = True
    row["cover_nil_depreciation_first_time"] = False
    row["cover_tppd_limit"] = "6000"
    row["cover_cpa_tenure"] = "1"

    covers = _build_cover_details_input(row)
    assert covers.nil_depreciation is True
    assert covers.helmet_cover is False

    row["cover_helmet_cover"] = True
    covers_with_helmet = _build_cover_details_input(row)
    assert covers_with_helmet.helmet_cover is True


def test_proposal_uploads_before_configuring_covers_and_aborts_on_calc_error(
    monkeypatch,
) -> None:
    from pages.proposal_page import ProposalPage
    from pages.vehicle_details_page import (
        AddressInput,
        CoverDetailsInput,
        CustomerInput,
        VehicleFormInput,
    )
    import pages.proposal_page as proposal_mod

    call_order: list[str] = []

    class DummyLocator:
        def count(self):
            return 1

        def is_visible(self):
            return True

        @property
        def first(self):
            return self

        def wait_for(self, **_kwargs):
            pass

        def scroll_into_view_if_needed(self, **_kwargs):
            pass

        def fill(self, *_args, **_kwargs):
            pass

    class DummyPage:
        def locator(self, _sel):
            return DummyLocator()

        def evaluate(self, *_args, **_kwargs):
            return True

        def wait_for_function(self, *_args, **_kwargs):
            pass

        def wait_for_load_state(self, *_args, **_kwargs):
            pass

        def on(self, *_args, **_kwargs):
            pass

        def remove_listener(self, *_args, **_kwargs):
            pass

        def screenshot(self, **_kwargs):
            pass

    settings = Settings.resolve(
        db_config={"website_url": "https://portal.example/login", "username": "u", "password": "p"}
    )
    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    pp = ProposalPage(DummyPage(), settings, logger)

    monkeypatch.setattr(proposal_mod, "expand_section", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "wait_for_network_quiet", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "wait_for_loading_overlay", lambda *_a, **_k: None)
    monkeypatch.setattr(pp, "capture_screenshot", lambda *_a, **_k: None)
    monkeypatch.setattr(
        pp,
        "_upload_document",
        lambda *_a, **_k: call_order.append("upload") or [],
    )
    monkeypatch.setattr(
        proposal_mod,
        "configure_cover_checkboxes",
        lambda *_a, **_k: call_order.append("covers") or [],
    )
    monkeypatch.setattr(proposal_mod, "select_tppd_limit", lambda *_a, **_k: True)
    monkeypatch.setattr(proposal_mod, "select_cpa_tenure", lambda *_a, **_k: True)
    monkeypatch.setattr(
        pp,
        "_fill_nominee_details",
        lambda *_a, **_k: call_order.append("nominee") or [],
    )
    monkeypatch.setattr(
        pp,
        "_visible_proposal_errors",
        lambda: ["Please Provide Nominee Name in PA to Owner Driver Nominee Details"],
    )

    vehicle = VehicleFormInput(
        registration_number="NEW",
        rto_location="TN-01",
        manufacturing_year="2026",
        manufacturing_month="FEBRUARY",
        purchase_registration_date="24-11-2026",
        policy_start_date="02-12-2026",
        make_model_variant="TVS JUPITER",
        idv="87179",
        fuel_type="Petrol",
        business_type="New",
        customer_type="Individual",
        ncb_eligibility="None",
        data_discount_percent=0,
        is_new_vehicle=True,
        engine_number="ENG1234",
        chassis_number="CHS5678",
    )
    customer = CustomerInput(
        customer_type="Individual",
        first_name="A",
        middle_name="",
        last_name="B",
        dob="01-01-2000",
        pan="ABCDE1234F",
        gender="Female",
        occupation="Others",
        marital_status="Single",
        mobile="9999999999",
        email="a@b.com",
        aadhar="",
        nationality="Indian",
        registered_under_gst="No",
        related_party="No",
        nominee_name="Test Nominee",
        nominee_dob="01-01-1975",
        nominee_relation="Father",
        nominee_age="50",
    )
    address = AddressInput(
        flat="1",
        building="B",
        street="S",
        landmark="",
        pincode="605652",
        state="TN",
        city="VILLUPURAM",
        mobile="9999999999",
        email="a@b.com",
        same_as_comm=True,
    )
    from db.cover_registry import cover_boolean_fields

    cover_input = CoverDetailsInput(
        **{f: False for f in cover_boolean_fields()},
        tppd_limit="6000",
        cpa_tenure="1",
        nil_depreciation_first_time=False,
    )
    db_row = {
        "click_get_coverage_details": True,
        "upload_document": True,
        "upload_doc_type": "Inspection_report",
        "upload_doc_path": "sample_documents/sample_document.pdf",
        "click_calculate_premium": True,
        "save_proposal": True,
        "proceed_to_payment": True,
    }

    with pytest.raises(RuntimeError, match="Please Provide Nominee Name"):
        pp.fill_proposal_vehicle_and_complete(vehicle, customer, address, cover_input, db_row)

    assert call_order == ["upload", "covers", "nominee"]


def test_schemas_and_endpoints_accept_empty_or_omitted_body_and_forbid_extra_fields(
    monkeypatch,
) -> None:
    # Empty JSON payloads validate cleanly for both ScrapeRequest and LoginRequest
    empty_scrape = api_schemas.ScrapeRequest.model_validate({})
    empty_login = api_schemas.LoginRequest.model_validate({})
    assert empty_scrape.username is None
    assert empty_scrape.password is None
    assert empty_login.website_url is None
    assert empty_login.username is None
    assert empty_login.password is None

    with pytest.raises(ValidationError):
        api_schemas.ScrapeRequest.model_validate(
            {"username": "u", "password": "p", "website_url": "https://other.example/"}
        )

    monkeypatch.setattr(api_routes, "ensure_table", lambda: None)
    monkeypatch.setattr(
        api_routes,
        "get_latest_scrape_input",
        lambda: {"id": 12, "quote_id": 12, "automation_config_id": 3},
    )
    monkeypatch.setattr(
        api_routes,
        "get_active_automation_config",
        lambda config_id=None: {
            "id": 3,
            "profile_name": "default",
            "website_url": "https://portal.example/login",
            "username": "db-user",
            "password": "db-password",
            "allowed_hosts": "portal.example",
            "scraper_callable": "scrapers.vehicle_scraper:scrape_vehicle_coverage",
            "is_active": True,
            "portal_config": {},
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        },
    )
    monkeypatch.setattr(api_service, "dotenv_values", lambda _: {})
    monkeypatch.delenv("API_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("SCRAPER_CALLABLE", raising=False)
    monkeypatch.delenv("BASE_URL", raising=False)
    monkeypatch.setattr(api_routes, "load_scraper_callable", lambda _override=None: object())
    monkeypatch.setattr(api_routes, "run_scraper", lambda *args, **kwargs: "ok")

    class DummyTaskManager:
        def submit(self, website_url, scrape_type, work, *, dedupe_token):
            now = datetime.now(timezone.utc)
            task = ScrapeTask(
                task_id=uuid4(),
                website_url=website_url,
                scrape_type=scrape_type,
                status=TaskStatus.PENDING,
                created_at=now,
                updated_at=now,
            )
            return TaskSubmission(task=task, deduplicated=False)

    class DummyLoginManager:
        def start_login(
            self,
            website_url,
            username,
            password,
            *,
            db_config=None,
            quote_id=None,
            run_full_automation=True,
        ):
            now = datetime.now(timezone.utc)
            task = SimpleNamespace(
                task_id=uuid4(),
                status=SimpleNamespace(value="pending"),
                created_at=now,
                updated_at=now,
            )
            return SimpleNamespace(task=task, deduplicated=False)

    req = _make_dummy_request(
        SimpleNamespace(
            task_manager=DummyTaskManager(),
            login_task_manager=DummyLoginManager(),
        )
    )
    assert api_routes.start_scrape(req, payload=None).status == "pending"
    assert api_routes.start_scrape(req, payload=empty_scrape).status == "pending"
    assert api_routes.start_login(req, payload=None).status == "pending"
    assert api_routes.start_login(req, payload=empty_login).status == "pending"


def test_proposal_fill_nominee_details_picks_nominee_relationship(monkeypatch) -> None:
    from pages.proposal_page import ProposalPage
    from pages.vehicle_details_page import CoverDetailsInput, CustomerInput
    from db.cover_registry import cover_boolean_fields

    picked_calls: list[tuple[str, str, str]] = []
    info_logs: list[str] = []

    class DummyLocator:
        def count(self):
            return 1

        def is_visible(self):
            return True

        @property
        def first(self):
            return self

        def wait_for(self, **_kwargs):
            pass

        def fill(self, *_args, **_kwargs):
            pass

    class DummyPage:
        def locator(self, _sel):
            return DummyLocator()

        def evaluate(self, script, *_args, **_kwargs):
            if "readSelected" in script:
                return "Father"
            return True

    settings = Settings.resolve(
        db_config={"website_url": "https://portal.example/login", "username": "u", "password": "p"}
    )
    logger = SimpleNamespace(
        info=lambda msg, *args: info_logs.append(msg % args if args else msg),
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    pp = ProposalPage(DummyPage(), settings, logger)
    monkeypatch.setattr(
        pp,
        "_proposal_pick",
        lambda label, hint, val: picked_calls.append((label, hint, val)) or True,
    )

    customer = CustomerInput(
        customer_type="Individual",
        first_name="A",
        middle_name="",
        last_name="B",
        dob="01-01-2000",
        pan="ABCDE1234F",
        gender="Female",
        occupation="Others",
        marital_status="Single",
        mobile="9999999999",
        email="a@b.com",
        aadhar="",
        nationality="Indian",
        registered_under_gst="No",
        related_party="No",
        nominee_name="Test Nominee",
        nominee_dob="01-01-1975",
        nominee_relation="Father",
        nominee_age="50",
    )
    cover_input = CoverDetailsInput(
        **{f: (f == "pa_to_owner_driver") for f in cover_boolean_fields()},
        tppd_limit="6000",
        cpa_tenure="1",
        nil_depreciation_first_time=False,
    )

    problems = pp._fill_nominee_details(customer, cover_input)
    assert problems == []
    assert picked_calls == [("Nominee Relationship", "nominee_relationshipownerdriver", "Father")]
    assert any("Relation=Father" in line for line in info_logs)


def test_proposal_aborts_when_make_payment_button_hidden_after_save(monkeypatch) -> None:
    from pages.proposal_page import ProposalPage
    from pages.vehicle_details_page import (
        AddressInput,
        CoverDetailsInput,
        CustomerInput,
        VehicleFormInput,
    )
    from db.cover_registry import cover_boolean_fields
    import pages.proposal_page as proposal_mod

    screenshots: list[str] = []

    class DummyLocator:
        def count(self):
            return 1

        def is_visible(self):
            return True

        @property
        def first(self):
            return self

        def wait_for(self, **_kwargs):
            pass

        def scroll_into_view_if_needed(self, **_kwargs):
            pass

    class DummyPage:
        def locator(self, _sel):
            return DummyLocator()

        def evaluate(self, script, *_args, **_kwargs):
            if "BtnmakeLive" in script and "policyId" in script:
                return {"clicked": False, "present": True, "disabled": False, "display": "none", "policyId": "0"}
            if "btnSave" in script:
                return {"clicked": True, "id": "btnSave"}
            return True

        def wait_for_function(self, *_args, **_kwargs):
            pass

        def on(self, *_args, **_kwargs):
            pass

        def remove_listener(self, *_args, **_kwargs):
            pass

    settings = Settings.resolve(
        db_config={"website_url": "https://portal.example/login", "username": "u", "password": "p"}
    )
    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    pp = ProposalPage(DummyPage(), settings, logger)

    monkeypatch.setattr(proposal_mod, "expand_section", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "wait_for_network_quiet", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "wait_for_loading_overlay", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "click_confirmation_modal", lambda *_a, **_k: False)
    monkeypatch.setattr(pp, "capture_screenshot", lambda name: screenshots.append(name))
    monkeypatch.setattr(pp, "_upload_document", lambda *_a, **_k: [])
    monkeypatch.setattr(proposal_mod, "configure_cover_checkboxes", lambda *_a, **_k: [])
    monkeypatch.setattr(proposal_mod, "select_tppd_limit", lambda *_a, **_k: True)
    monkeypatch.setattr(proposal_mod, "select_cpa_tenure", lambda *_a, **_k: True)
    monkeypatch.setattr(pp, "_fill_nominee_details", lambda *_a, **_k: [])
    monkeypatch.setattr(pp, "_visible_proposal_errors", lambda: [])

    vehicle = VehicleFormInput(
        registration_number="NEW",
        rto_location="TN-01",
        manufacturing_year="2026",
        manufacturing_month="FEBRUARY",
        purchase_registration_date="24-11-2026",
        policy_start_date="02-12-2026",
        make_model_variant="TVS JUPITER",
        idv="87179",
        fuel_type="Petrol",
        business_type="New",
        customer_type="Individual",
        ncb_eligibility="None",
        data_discount_percent=0,
        is_new_vehicle=True,
        engine_number="ENG1234",
        chassis_number="CHS5678",
    )
    customer = CustomerInput(
        customer_type="Individual",
        first_name="A",
        middle_name="",
        last_name="B",
        dob="01-01-2000",
        pan="ABCDE1234F",
        gender="Female",
        occupation="Others",
        marital_status="Single",
        mobile="9999999999",
        email="a@b.com",
        aadhar="",
        nationality="Indian",
        registered_under_gst="No",
        related_party="No",
        nominee_name="Test Nominee",
        nominee_dob="01-01-1975",
        nominee_relation="Father",
        nominee_age="50",
    )
    address = AddressInput(
        flat="1",
        building="B",
        street="S",
        landmark="",
        pincode="605652",
        state="TN",
        city="VILLUPURAM",
        mobile="9999999999",
        email="a@b.com",
        same_as_comm=True,
    )
    cover_input = CoverDetailsInput(
        **{f: False for f in cover_boolean_fields()},
        tppd_limit="6000",
        cpa_tenure="1",
        nil_depreciation_first_time=False,
    )
    db_row = {
        "click_get_coverage_details": True,
        "upload_document": True,
        "upload_doc_type": "Inspection_report",
        "upload_doc_path": "sample_documents/sample_document.pdf",
        "click_calculate_premium": True,
        "save_proposal": True,
        "proceed_to_payment": True,
    }

    with pytest.raises(RuntimeError, match="#BtnmakeLive"):
        pp.fill_proposal_vehicle_and_complete(vehicle, customer, address, cover_input, db_row)

    assert "proposal-payment-button-unavailable" in screenshots


def test_proposal_ignores_save_success_banner_and_proceeds_to_payment(monkeypatch) -> None:
    from pages.proposal_page import ProposalPage
    from pages.vehicle_details_page import (
        AddressInput,
        CoverDetailsInput,
        CustomerInput,
        VehicleFormInput,
    )
    from db.cover_registry import cover_boolean_fields
    import pages.proposal_page as proposal_mod

    screenshots: list[str] = []
    info_logs: list[str] = []

    class DummyLocator:
        def count(self):
            return 1

        def is_visible(self):
            return True

        @property
        def first(self):
            return self

        def wait_for(self, **_kwargs):
            pass

        def scroll_into_view_if_needed(self, **_kwargs):
            pass

    class DummyPage:
        def locator(self, _sel):
            return DummyLocator()

        def evaluate(self, script, *_args, **_kwargs):
            if "#containerMain" in script and "some error has occu" in script:
                return [
                    "Proposal Saved Successfully. The Proposal number is:R021226159098 & Quote Number is:1203226Q23750091224"
                ]
            if "BtnmakeLive" in script and "policyId" in script:
                return {"clicked": True, "id": "BtnmakeLive"}
            if "btnSave" in script:
                return {"clicked": True, "id": "btnSave"}
            return True

        def wait_for_function(self, *_args, **_kwargs):
            pass

        def on(self, *_args, **_kwargs):
            pass

        def remove_listener(self, *_args, **_kwargs):
            pass

    settings = Settings.resolve(
        db_config={"website_url": "https://portal.example/login", "username": "u", "password": "p"}
    )
    logger = SimpleNamespace(
        info=lambda msg, *args: info_logs.append(msg % args if args else msg),
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    pp = ProposalPage(DummyPage(), settings, logger)

    monkeypatch.setattr(proposal_mod, "expand_section", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "wait_for_network_quiet", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "wait_for_loading_overlay", lambda *_a, **_k: None)
    monkeypatch.setattr(proposal_mod, "click_confirmation_modal", lambda *_a, **_k: False)
    monkeypatch.setattr(pp, "capture_screenshot", lambda name: screenshots.append(name))
    monkeypatch.setattr(pp, "_upload_document", lambda *_a, **_k: [])
    monkeypatch.setattr(proposal_mod, "configure_cover_checkboxes", lambda *_a, **_k: [])
    monkeypatch.setattr(proposal_mod, "select_tppd_limit", lambda *_a, **_k: True)
    monkeypatch.setattr(proposal_mod, "select_cpa_tenure", lambda *_a, **_k: True)
    monkeypatch.setattr(pp, "_fill_nominee_details", lambda *_a, **_k: [])

    vehicle = VehicleFormInput(
        registration_number="NEW",
        rto_location="TN-01",
        manufacturing_year="2026",
        manufacturing_month="FEBRUARY",
        purchase_registration_date="24-11-2026",
        policy_start_date="02-12-2026",
        make_model_variant="TVS JUPITER",
        idv="87179",
        fuel_type="Petrol",
        business_type="New",
        customer_type="Individual",
        ncb_eligibility="None",
        data_discount_percent=0,
        is_new_vehicle=True,
        engine_number="ENG1234",
        chassis_number="CHS5678",
    )
    customer = CustomerInput(
        customer_type="Individual",
        first_name="A",
        middle_name="",
        last_name="B",
        dob="01-01-2000",
        pan="ABCDE1234F",
        gender="Female",
        occupation="Others",
        marital_status="Single",
        mobile="9999999999",
        email="a@b.com",
        aadhar="",
        nationality="Indian",
        registered_under_gst="No",
        related_party="No",
        nominee_name="Test Nominee",
        nominee_dob="01-01-1975",
        nominee_relation="Father",
        nominee_age="50",
    )
    address = AddressInput(
        flat="1",
        building="B",
        street="S",
        landmark="",
        pincode="605652",
        state="TN",
        city="VILLUPURAM",
        mobile="9999999999",
        email="a@b.com",
        same_as_comm=True,
    )
    cover_input = CoverDetailsInput(
        **{f: False for f in cover_boolean_fields()},
        tppd_limit="6000",
        cpa_tenure="1",
        nil_depreciation_first_time=False,
    )
    db_row = {
        "click_get_coverage_details": True,
        "upload_document": True,
        "upload_doc_type": "Inspection_report",
        "upload_doc_path": "sample_documents/sample_document.pdf",
        "click_calculate_premium": True,
        "save_proposal": True,
        "proceed_to_payment": True,
    }

    problems = pp.fill_proposal_vehicle_and_complete(vehicle, customer, address, cover_input, db_row)
    assert problems == []
    assert "proposal-after-save" in screenshots
    assert "proposal-payment-details-step" in screenshots
    assert any("Proposal Saved Successfully" in log for log in info_logs)
