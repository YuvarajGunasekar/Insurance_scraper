"""Regression tests for dynamic config, security hardening, and task management."""

from __future__ import annotations

import logging
from dataclasses import fields
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.main as api_main
import api.routes as api_routes
import api.service as api_service
import db.init_db as init_db
from api.task_manager import TaskManager, TaskStatus
from config.portal_config import PortalConfig
from config.settings import ConfigurationError, Settings
from db.cover_registry import (
    COVER_SPECS,
    cover_boolean_fields,
    cover_map_for_category,
    resolve_upload_document_path,
)
from pages.vehicle_details_page import CoverDetailsInput
from utils.artifacts import mask_sensitive, redact_secrets


def test_settings_validates_dynamic_env_overrides(monkeypatch) -> None:
    monkeypatch.setenv("BASE_URL", "https://example.com/login")
    monkeypatch.setenv("MAX_CAPTCHA_ATTEMPTS", "not-an-int")
    with pytest.raises(ConfigurationError, match="MAX_CAPTCHA_ATTEMPTS"):
        Settings.from_env(username="api-user", password="api-password")

    monkeypatch.setenv("MAX_CAPTCHA_ATTEMPTS", "7")
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "4")
    monkeypatch.setenv("POLL_INTERVAL_MS", "250")
    monkeypatch.setenv("KEEP_BROWSER_OPEN_SECONDS", "15")
    settings = Settings.from_env(username="api-user", password="api-password")
    assert settings.max_captcha_attempts == 7
    assert settings.login_max_attempts == 4
    assert settings.poll_interval_ms == 250
    assert settings.keep_browser_open_seconds == 15


def test_portal_config_supports_env_and_json_overrides(
    tmp_path: Path, monkeypatch
) -> None:
    cfg_file = tmp_path / "portal.json"
    cfg_file.write_text(
        '{"min_valid_idv_threshold": 9000, "fallback_tw_paths": ["/custom/tw"]}',
        encoding="utf-8",
    )
    monkeypatch.setenv("PORTAL_CONFIG_FILE", str(cfg_file))
    monkeypatch.setenv("PORTAL_LOGIN_PATH_MARKER", "CustomLogin")

    cfg = PortalConfig.from_env()
    assert cfg.min_valid_idv_threshold == 9000
    assert cfg.fallback_tw_paths == ("/custom/tw",)
    assert cfg.login_path_marker == "CustomLogin"


def test_resolve_upload_document_path_blocks_traversal(
    tmp_path: Path, monkeypatch
) -> None:
    allowed = tmp_path / "allowed_docs"
    allowed.mkdir()
    good_file = allowed / "sample.pdf"
    good_file.write_bytes(b"%PDF-1.4")

    outside_file = tmp_path / "secret.txt"
    outside_file.write_text("top-secret", encoding="utf-8")

    monkeypatch.setenv("ALLOWED_UPLOAD_DIR", str(allowed))
    resolved = resolve_upload_document_path("sample.pdf")
    assert resolved == good_file.resolve()

    with pytest.raises(ValueError, match="ALLOWED_UPLOAD_DIR"):
        resolve_upload_document_path(str(outside_file))

    with pytest.raises(ValueError, match="ALLOWED_UPLOAD_DIR"):
        resolve_upload_document_path("../secret.txt")


def test_api_auth_token_and_pii_masking(monkeypatch) -> None:
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret-token")
    monkeypatch.setenv("MASK_API_PII", "true")
    monkeypatch.setattr(api_service, "dotenv_values", lambda _: {})

    sample_quote = {
        "quote_id": 1,
        "cust_pan": "ABCDE1234F",
        "cust_aadhar": "123456789012",
        "cust_mobile": "9876543210",
        "cust_email": "alice@example.com",
        "customer_details": {"pan": "ABCDE1234F", "email": "alice@example.com"},
    }
    monkeypatch.setattr(api_routes, "fetch_insurance_quote_complete", lambda _: sample_quote)

    with TestClient(api_main.app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/quotes/1").status_code == 401
        assert (
            client.get(
                "/api/quotes/1", headers={"Authorization": "Bearer wrong"}
            ).status_code
            == 401
        )
        ok_resp = client.get(
            "/api/quotes/1", headers={"Authorization": "Bearer test-secret-token"}
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["cust_pan"] == "********4F"
        assert body["cust_aadhar"] == "********9012"
        assert body["cust_mobile"] == "********10"
        assert body["cust_email"] == "****e@example.com"
        assert body["customer_details"]["pan"] == "********4F"


def test_task_manager_prunes_history_and_handles_system_exit(monkeypatch) -> None:
    monkeypatch.setenv("TASK_MAX_HISTORY", "10")
    monkeypatch.setenv("SCRAPE_COOLDOWN_SECONDS", "0")
    manager = TaskManager(logging.getLogger("test_task_manager"))
    try:
        for i in range(15):
            sub = manager.submit(
                "https://example.com",
                "full",
                lambda idx=i: f"ok-{idx}",
                dedupe_token=f"tok-{i}",
            )
            # Wait for completion of single worker
            manager._executor.submit(lambda: None).result(timeout=2)
            assert sub.deduplicated is False

        assert len(manager._tasks) <= 11

        # Verify SystemExit inside a task does not permanently wedge _running_task_id
        def _boom():
            raise SystemExit(1)

        bad_sub = manager.submit(
            "https://example.com", "full", _boom, dedupe_token="tok-boom"
        )
        manager._executor.submit(lambda: None).result(timeout=2)
        task_state = manager.get(bad_sub.task.task_id)
        assert task_state is not None
        assert task_state.status == TaskStatus.FAILED
        assert manager._running_task_id is None
    finally:
        manager.shutdown()


def test_init_db_raises_runtime_error_instead_of_sys_exit(monkeypatch) -> None:
    def _fail_connect(_dbname=None):
        raise init_db.OperationalError("connection refused")

    monkeypatch.setattr(init_db, "connect_direct", _fail_connect)
    with pytest.raises(RuntimeError, match="Cannot connect to PostgreSQL"):
        init_db.create_database()


def test_cover_registry_matches_cover_details_input() -> None:
    registry_fields = set(cover_boolean_fields())
    dataclass_fields = {f.name for f in fields(CoverDetailsInput)} - {
        "tppd_limit",
        "cpa_tenure",
        "nil_depreciation_first_time",
    }
    assert registry_fields == dataclass_fields
    assert len(COVER_SPECS) == len(registry_fields)
    assert "basic_od" in cover_map_for_category("od").values()
    assert "tppd" in cover_map_for_category("liability").values()
    assert "nil_depreciation" in cover_map_for_category("addon").values()


def test_masking_and_redaction_helpers() -> None:
    assert mask_sensitive("ABCDE1234F", visible_tail=2) == "********4F"
    assert mask_sensitive("", visible_tail=2) == ""
    assert redact_secrets("failed for user1 with pass1", "user1", "pass1") == (
        "failed for [REDACTED] with [REDACTED]"
    )
