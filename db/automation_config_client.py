"""Database client for portal credentials, selectors, and runtime settings."""

from __future__ import annotations

__all__ = [
    "save_automation_config",
    "get_active_automation_config",
    "get_automation_config_by_id",
    "list_automation_configs",
    "activate_automation_config",
    "sanitize_automation_config",
]

import logging
from typing import Any
from urllib.parse import urlparse

from db.connection import get_connection, get_dict_cursor, json_param

logger = logging.getLogger("scrape_api")

# Columns that are optional in automation_config (all except the 4 required ones).
_OPTIONAL_CONFIG_COLUMNS: tuple[str, ...] = (
    "allowed_hosts",
    "scraper_callable",
    "vehicle_details_url",
    "session_check_url",
    "login_path_marker",
    "username_selector",
    "password_selector",
    "login_button_selector",
    "success_selector",
    "failure_selector",
    "captcha_selector",
    "browser",
    "headless",
    "timeout_ms",
    "navigation_timeout_ms",
    "download_timeout_ms",
    "max_attempts",
    "retry_backoff_seconds",
    "max_captcha_attempts",
    "allow_manual_captcha_fallback",
    "login_max_attempts",
    "captcha_wait_timeout_ms",
    "login_keep_open_ms",
    "keep_browser_open_seconds",
    "poll_interval_ms",
    "ui_settle_ms",
    "expected_login_success",
    "debug_discover_inputs",
    "debug_dump_proposal_fields",
    "debug_save_captcha_image",
    "notes",
)

# Full ordered column list used by save_automation_config — built once.
_ALL_SAVE_COLUMNS: tuple[str, ...] = (
    "profile_name",
    "website_url",
    "username",
    "password",
    *_OPTIONAL_CONFIG_COLUMNS,
    "portal_config",
    "is_active",
)


def _validate_automation_config(data: dict[str, Any]) -> dict[str, Any]:
    row = dict(data)

    profile_name = str(row.get("profile_name") or "default").strip()
    if not profile_name:
        raise ValueError("profile_name must not be blank.")

    website_url = str(row.get("website_url") or "").strip()
    parsed = urlparse(website_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("website_url must be an absolute http:// or https:// URL.")

    username = str(row.get("username") or "").strip()
    password = str(row.get("password") or "")
    if not username or not password:
        raise ValueError("username and password are required in automation_config.")

    is_active = row.get("is_active", True)
    if not isinstance(is_active, bool):
        raise ValueError("is_active must be a boolean.")

    portal_config = row.get("portal_config")
    if portal_config is not None and not isinstance(portal_config, dict):
        raise ValueError("portal_config must be a JSON object.")

    # Default allowed_hosts to the website hostname when not explicitly provided.
    allowed_hosts = str(row.get("allowed_hosts") or "").strip()
    if not allowed_hosts and parsed.hostname:
        allowed_hosts = parsed.hostname.rstrip(".").lower()

    row.update(
        profile_name=profile_name,
        website_url=website_url,
        username=username,
        password=password,
        allowed_hosts=allowed_hosts,
        is_active=is_active,
        portal_config=portal_config or {},
    )
    return row


def save_automation_config(data: dict[str, Any]) -> int:
    """Insert or update an automation_config profile row and return its ID."""
    row = _validate_automation_config(data)

    placeholders = ", ".join(["%s"] * len(_ALL_SAVE_COLUMNS))
    col_list = ", ".join(_ALL_SAVE_COLUMNS)
    update_assignments = ", ".join(
        f"{col} = EXCLUDED.{col}"
        for col in _ALL_SAVE_COLUMNS
        if col != "profile_name"
    )
    sql = f"""
        INSERT INTO automation_config ({col_list}, updated_at)
        VALUES ({placeholders}, NOW())
        ON CONFLICT (profile_name) DO UPDATE SET
            {update_assignments},
            updated_at = NOW()
        RETURNING id;
    """
    # Build params in the same order as _ALL_SAVE_COLUMNS.
    params = [
        json_param(row["portal_config"]) if col == "portal_config" else row.get(col)
        for col in _ALL_SAVE_COLUMNS
    ]
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            config_id = int(cur.fetchone()[0])

    logger.info(
        "[OK] Saved automation_config | id=%d | profile=%s", config_id, row["profile_name"]
    )
    return config_id


def get_active_automation_config(config_id: int | None = None) -> dict[str, Any] | None:
    """Return the requested or latest active automation_config row."""
    if config_id is not None:
        return get_automation_config_by_id(config_id)
    sql = """
        SELECT * FROM automation_config
        WHERE is_active = TRUE
        ORDER BY updated_at DESC, id DESC
        LIMIT 1;
    """
    with get_connection(readonly=True) as conn:
        with get_dict_cursor(conn) as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return dict(row) if row else None


def get_automation_config_by_id(config_id: int) -> dict[str, Any] | None:
    """Return a specific automation_config row by ID."""
    sql = "SELECT * FROM automation_config WHERE id = %s;"
    with get_connection(readonly=True) as conn:
        with get_dict_cursor(conn) as cur:
            cur.execute(sql, (config_id,))
            row = cur.fetchone()
            return dict(row) if row else None


def list_automation_configs(limit: int = 20) -> list[dict[str, Any]]:
    """List automation_config rows newest first."""
    sql = """
        SELECT * FROM automation_config
        ORDER BY updated_at DESC, id DESC
        LIMIT %s;
    """
    with get_connection(readonly=True) as conn:
        with get_dict_cursor(conn) as cur:
            cur.execute(sql, (limit,))
            return [dict(r) for r in cur.fetchall()]


def activate_automation_config(config_id: int) -> dict[str, Any] | None:
    """Set is_active=TRUE on a config row and return the updated row."""
    with get_connection() as conn:
        with get_dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE automation_config SET is_active=TRUE, updated_at=NOW() "
                "WHERE id=%s RETURNING *;",
                (config_id,),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def sanitize_automation_config(row: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of an automation_config row safe for API responses (no password)."""
    cleaned = dict(row)
    password = cleaned.pop("password", None)
    cleaned["has_password"] = bool(password)
    return cleaned
