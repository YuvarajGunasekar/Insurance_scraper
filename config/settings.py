"""Load and validate runtime settings from the local environment."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from dotenv import dotenv_values, load_dotenv

# Re-export helpers from config.helpers so existing imports like
# `from config.settings import _get_int` continue to work unchanged.
from config.helpers import (  # noqa: F401  (re-exported for back-compat)
    ConfigurationError,
    get_bool as _get_bool,
    get_float as _get_float,
    get_int as _get_int,
    get_env_str,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / ".env"
ENV_FILE_VALUES = dotenv_values(ENV_FILE)
load_dotenv(ENV_FILE)

_logger = logging.getLogger(__name__)


def load_project_env(*, override: bool = False) -> dict[str, str | None]:
    """Load the project .env file once or on demand and return its mapping."""
    load_dotenv(ENV_FILE, override=override)
    return dotenv_values(ENV_FILE)


def get_env_str(
    name: str,
    default: str = "",
    *,
    env_file_values: dict[str, str | None] | None = None,
) -> str:
    """Read an environment setting with optional fallback to the project .env map."""
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        return raw.strip()
    if env_file_values is not None:
        file_val = env_file_values.get(name)
        if file_val is not None and file_val.strip():
            return file_val.strip()
    elif name in ENV_FILE_VALUES and ENV_FILE_VALUES[name]:
        return str(ENV_FILE_VALUES[name]).strip()
    return default


def _get_bool(
    name: str,
    default: bool,
    *,
    env_file_values: dict[str, str | None] | None = None,
) -> bool:
    value = os.getenv(name)
    if value is None and env_file_values is not None:
        value = env_file_values.get(name)
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true or false, not {value!r}.")


def _get_int(
    name: str,
    default: int,
    *,
    min_value: int | None = 1,
    max_value: int | None = None,
    env_file_values: dict[str, str | None] | None = None,
) -> int:
    raw = get_env_str(name, str(default), env_file_values=env_file_values)
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer, not {raw!r}.") from exc
    if min_value is not None and parsed < min_value:
        raise ConfigurationError(f"{name} must be >= {min_value}.")
    if max_value is not None and parsed > max_value:
        raise ConfigurationError(f"{name} must be <= {max_value}.")
    return parsed


def _get_float(
    name: str,
    default: float,
    *,
    min_value: float = 0.0,
    max_value: float = 30.0,
    env_file_values: dict[str, str | None] | None = None,
) -> float:
    raw = get_env_str(name, str(default), env_file_values=env_file_values)
    try:
        parsed = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number, not {raw!r}.") from exc
    if not isfinite(parsed) or parsed < min_value or parsed > max_value:
        raise ConfigurationError(
            f"{name} must be between {min_value} and {max_value}."
        )
    return parsed


def resolve_project_path(
    name: str,
    default_relative: str,
    *,
    env_file_values: dict[str, str | None] | None = None,
) -> Path:
    """Resolve an environment-configured path relative to PROJECT_ROOT."""
    raw = get_env_str(name, default_relative, env_file_values=env_file_values)
    path = Path(raw)
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def _required(name: str) -> str:
    # Windows defines USERNAME for the current OS account. Prefer the project
    # .env value so it cannot silently replace the website login username.
    if name == "USERNAME" and name in ENV_FILE_VALUES:
        value = (ENV_FILE_VALUES[name] or "").strip()
    else:
        value = os.getenv(name, "").strip()
    if not value:
        raise ConfigurationError(
            f"{name} is required. Copy .env.example to .env and configure it."
        )
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable configuration for automation and API login runs."""

    base_url: str
    username: str
    password: str = field(repr=False)
    username_selector: str
    password_selector: str
    login_button_selector: str
    success_selector: str
    failure_selector: str | None
    captcha_selector: str | None
    browser: str
    headless: bool
    timeout_ms: int
    navigation_timeout_ms: int
    download_timeout_ms: int
    max_attempts: int
    retry_backoff_seconds: float
    expected_login_success: bool
    # CAPTCHA, timing, paths, and debug behavior
    max_captcha_attempts: int = 10
    allow_manual_captcha_fallback: bool = True
    login_max_attempts: int = 5
    captcha_wait_timeout_ms: int = 300000
    login_keep_open_ms: int = 0
    keep_browser_open_seconds: int = 0
    poll_interval_ms: int = 400
    ui_settle_ms: int = 200
    vehicle_details_url: str = ""
    session_check_url: str = ""
    login_path_marker: str = "IMDLogin"
    debug_discover_inputs: bool = False
    debug_dump_proposal_fields: bool = False
    debug_save_captcha_image: bool = False
    session_dir: Path = PROJECT_ROOT / ".auth"
    screenshots_dir: Path = PROJECT_ROOT / "screenshots"
    logs_dir: Path = PROJECT_ROOT / "logs"

    @classmethod
    def from_env(
        cls,
        *,
        username: str | None = None,
        password: str | None = None,
        base_url: str | None = None,
    ) -> Settings:
        """Read configuration from environment variables and the project .env."""
        file_values = dotenv_values(ENV_FILE)
        resolved_base_url = base_url.strip() if base_url else _required("BASE_URL")
        parsed_url = urlparse(resolved_base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ConfigurationError(
                "BASE_URL must be an absolute http:// or https:// URL."
            )

        resolved_username = _required("USERNAME") if username is None else username.strip()
        resolved_password = _required("PASSWORD") if password is None else password
        if not resolved_username or not resolved_password:
            raise ConfigurationError("USERNAME and PASSWORD are required.")
        if (
            resolved_username.lower().startswith("your-")
            or resolved_password.lower().startswith("replace-")
        ):
            raise ConfigurationError(
                "Replace the sample USERNAME and PASSWORD values in .env with an authorized test account."
            )

        browser = get_env_str("BROWSER", "chromium", env_file_values=file_values).lower()
        if browser not in {"chromium", "firefox", "webkit"}:
            raise ConfigurationError("BROWSER must be chromium, firefox, or webkit.")

        timeout_ms = _get_int("TIMEOUT_MS", 10000, min_value=1, env_file_values=file_values)
        navigation_timeout_ms = _get_int(
            "NAVIGATION_TIMEOUT_MS", 60000, min_value=1, env_file_values=file_values
        )
        download_timeout_ms = _get_int(
            "DOWNLOAD_TIMEOUT_MS", 60000, min_value=1, env_file_values=file_values
        )
        max_attempts = _get_int(
            "MAX_ATTEMPTS", 1, min_value=1, max_value=3, env_file_values=file_values
        )
        retry_backoff_seconds = _get_float(
            "RETRY_BACKOFF_SECONDS",
            1.0,
            min_value=0.0,
            max_value=30.0,
            env_file_values=file_values,
        )
        max_captcha_attempts = _get_int(
            "MAX_CAPTCHA_ATTEMPTS",
            10,
            min_value=1,
            max_value=20,
            env_file_values=file_values,
        )
        login_max_attempts = _get_int(
            "LOGIN_MAX_ATTEMPTS",
            max(max_attempts, 5),
            min_value=1,
            max_value=10,
            env_file_values=file_values,
        )
        captcha_wait_timeout_ms = _get_int(
            "LOGIN_CAPTCHA_TIMEOUT_MS",
            300000,
            min_value=1000,
            env_file_values=file_values,
        )
        login_keep_open_ms = _get_int(
            "LOGIN_KEEP_OPEN_MS",
            0,
            min_value=0,
            env_file_values=file_values,
        )
        keep_browser_open_seconds = _get_int(
            "KEEP_BROWSER_OPEN_SECONDS",
            0,
            min_value=0,
            env_file_values=file_values,
        )
        poll_interval_ms = _get_int(
            "POLL_INTERVAL_MS",
            400,
            min_value=50,
            max_value=5000,
            env_file_values=file_values,
        )
        ui_settle_ms = _get_int(
            "UI_SETTLE_MS",
            200,
            min_value=0,
            max_value=5000,
            env_file_values=file_values,
        )

        headless = _get_bool("HEADLESS", False, env_file_values=file_values)
        captcha_selector = (
            get_env_str("CAPTCHA_SELECTOR", "", env_file_values=file_values) or None
        )
        allow_manual = _get_bool(
            "ALLOW_MANUAL_CAPTCHA_FALLBACK", True, env_file_values=file_values
        )
        if captcha_selector and headless and allow_manual:
            _logger.info(
                "CAPTCHA_SELECTOR is set with HEADLESS=true. "
                "OCR will solve the CAPTCHA automatically; manual fallback "
                "is enabled but will not work without a visible browser."
            )

        return cls(
            base_url=resolved_base_url,
            username=resolved_username,
            password=resolved_password,
            username_selector=get_env_str(
                "USERNAME_SELECTOR",
                'input[name="username"]',
                env_file_values=file_values,
            ),
            password_selector=get_env_str(
                "PASSWORD_SELECTOR",
                'input[name="password"]',
                env_file_values=file_values,
            ),
            login_button_selector=get_env_str(
                "LOGIN_BUTTON_SELECTOR",
                'button[type="submit"]',
                env_file_values=file_values,
            ),
            success_selector=get_env_str(
                "SUCCESS_SELECTOR",
                '[data-testid="login-success"]',
                env_file_values=file_values,
            ),
            failure_selector=get_env_str(
                "FAILURE_SELECTOR",
                '[data-testid="login-error"]',
                env_file_values=file_values,
            )
            or None,
            captcha_selector=captcha_selector,
            browser=browser,
            headless=headless,
            timeout_ms=timeout_ms,
            navigation_timeout_ms=navigation_timeout_ms,
            download_timeout_ms=download_timeout_ms,
            max_attempts=max_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
            expected_login_success=_get_bool(
                "EXPECTED_LOGIN_SUCCESS", True, env_file_values=file_values
            ),
            max_captcha_attempts=max_captcha_attempts,
            allow_manual_captcha_fallback=allow_manual,
            login_max_attempts=login_max_attempts,
            captcha_wait_timeout_ms=captcha_wait_timeout_ms,
            login_keep_open_ms=login_keep_open_ms,
            keep_browser_open_seconds=keep_browser_open_seconds,
            poll_interval_ms=poll_interval_ms,
            ui_settle_ms=ui_settle_ms,
            vehicle_details_url=get_env_str(
                "VEHICLE_DETAILS_URL", "", env_file_values=file_values
            ),
            session_check_url=get_env_str(
                "SESSION_CHECK_URL", "", env_file_values=file_values
            ),
            login_path_marker=get_env_str(
                "PORTAL_LOGIN_PATH_MARKER", "IMDLogin", env_file_values=file_values
            ),
            debug_discover_inputs=_get_bool(
                "DEBUG_DISCOVER_INPUTS", False, env_file_values=file_values
            ),
            debug_dump_proposal_fields=_get_bool(
                "DEBUG_DUMP_PROPOSAL_FIELDS", False, env_file_values=file_values
            ),
            debug_save_captcha_image=_get_bool(
                "DEBUG_SAVE_CAPTCHA_IMAGE", False, env_file_values=file_values
            ),
            session_dir=resolve_project_path(
                "SESSION_DIR", ".auth", env_file_values=file_values
            ),
            screenshots_dir=resolve_project_path(
                "SCREENSHOTS_DIR", "screenshots", env_file_values=file_values
            ),
            logs_dir=resolve_project_path(
                "LOGS_DIR", "logs", env_file_values=file_values
            ),
        )

    @classmethod
    def nonsecret_from_env(cls, *, base_url: str, username: str, password: str) -> Settings:
        """Build Settings for an explicit login target without requiring .env credentials."""
        return cls.from_env(base_url=base_url, username=username, password=password)

    @classmethod
    def resolve(
        cls,
        *,
        db_config: Mapping[str, Any] | None = None,
        username: str | None = None,
        password: str | None = None,
        base_url: str | None = None,
    ) -> Settings:
        """Build Settings dynamically from active DB config, explicit args, and .env fallbacks."""
        file_values = dotenv_values(ENV_FILE)
        db = dict(db_config or {})

        def _db_str(key: str) -> str | None:
            val = db.get(key)
            if val is None:
                return None
            text = str(val).strip()
            return text or None

        def _db_bool(key: str, env_name: str, default: bool) -> bool:
            val = db.get(key)
            if isinstance(val, bool):
                return val
            return _get_bool(env_name, default, env_file_values=file_values)

        def _db_int(
            key: str,
            env_name: str,
            default: int,
            *,
            min_value: int | None = 1,
            max_value: int | None = None,
        ) -> int:
            val = db.get(key)
            if val is not None and val != "":
                parsed = int(val)
                if min_value is not None and parsed < min_value:
                    raise ConfigurationError(f"{key} must be >= {min_value}.")
                if max_value is not None and parsed > max_value:
                    raise ConfigurationError(f"{key} must be <= {max_value}.")
                return parsed
            return _get_int(
                env_name,
                default,
                min_value=min_value,
                max_value=max_value,
                env_file_values=file_values,
            )

        def _db_float(
            key: str,
            env_name: str,
            default: float,
            *,
            min_value: float = 0.0,
            max_value: float = 30.0,
        ) -> float:
            val = db.get(key)
            if val is not None and val != "":
                parsed = float(val)
                if not isfinite(parsed) or parsed < min_value or parsed > max_value:
                    raise ConfigurationError(
                        f"{key} must be between {min_value} and {max_value}."
                    )
                return parsed
            return _get_float(
                env_name,
                default,
                min_value=min_value,
                max_value=max_value,
                env_file_values=file_values,
            )

        resolved_base_url = (
            (base_url.strip() if base_url else None)
            or _db_str("website_url")
            or get_env_str("BASE_URL", "", env_file_values=file_values)
        )
        if not resolved_base_url:
            raise ConfigurationError(
                "website_url is required in DB (automation_config) or BASE_URL in .env."
            )
        parsed_url = urlparse(resolved_base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ConfigurationError(
                "website_url / BASE_URL must be an absolute http:// or https:// URL."
            )

        env_username = (file_values.get("USERNAME") or "").strip()
        if not env_username:
            env_username = os.getenv("PORTAL_USERNAME", "").strip()
        resolved_username = (
            (username.strip() if username is not None else None)
            or _db_str("username")
            or env_username
        )
        resolved_password = (
            password
            if password is not None
            else (
                str(db.get("password"))
                if db.get("password") is not None and str(db.get("password")) != ""
                else get_env_str("PASSWORD", "", env_file_values=file_values)
            )
        )
        if not resolved_username or not resolved_password:
            raise ConfigurationError(
                "username and password are required in DB (automation_config) or .env."
            )
        if (
            resolved_username.lower().startswith("your-")
            or resolved_password.lower().startswith("replace-")
        ):
            raise ConfigurationError(
                "Replace sample username/password values with an authorized account."
            )

        browser = (
            _db_str("browser")
            or get_env_str("BROWSER", "chromium", env_file_values=file_values)
        ).lower()
        if browser not in {"chromium", "firefox", "webkit"}:
            raise ConfigurationError("BROWSER must be chromium, firefox, or webkit.")

        max_attempts = _db_int("max_attempts", "MAX_ATTEMPTS", 1, min_value=1, max_value=3)
        captcha_selector = (
            _db_str("captcha_selector")
            or get_env_str("CAPTCHA_SELECTOR", "", env_file_values=file_values)
            or None
        )
        failure_selector = (
            _db_str("failure_selector")
            or get_env_str(
                "FAILURE_SELECTOR",
                '[data-testid="login-error"]',
                env_file_values=file_values,
            )
            or None
        )

        return cls(
            base_url=resolved_base_url,
            username=resolved_username,
            password=resolved_password,
            username_selector=(
                _db_str("username_selector")
                or get_env_str(
                    "USERNAME_SELECTOR",
                    'input[name="username"]',
                    env_file_values=file_values,
                )
            ),
            password_selector=(
                _db_str("password_selector")
                or get_env_str(
                    "PASSWORD_SELECTOR",
                    'input[name="password"]',
                    env_file_values=file_values,
                )
            ),
            login_button_selector=(
                _db_str("login_button_selector")
                or get_env_str(
                    "LOGIN_BUTTON_SELECTOR",
                    'button[type="submit"]',
                    env_file_values=file_values,
                )
            ),
            success_selector=(
                _db_str("success_selector")
                or get_env_str(
                    "SUCCESS_SELECTOR",
                    '[data-testid="login-success"]',
                    env_file_values=file_values,
                )
            ),
            failure_selector=failure_selector,
            captcha_selector=captcha_selector,
            browser=browser,
            headless=_db_bool("headless", "HEADLESS", False),
            timeout_ms=_db_int("timeout_ms", "TIMEOUT_MS", 10000, min_value=1),
            navigation_timeout_ms=_db_int(
                "navigation_timeout_ms", "NAVIGATION_TIMEOUT_MS", 60000, min_value=1
            ),
            download_timeout_ms=_db_int(
                "download_timeout_ms", "DOWNLOAD_TIMEOUT_MS", 60000, min_value=1
            ),
            max_attempts=max_attempts,
            retry_backoff_seconds=_db_float(
                "retry_backoff_seconds",
                "RETRY_BACKOFF_SECONDS",
                1.0,
                min_value=0.0,
                max_value=30.0,
            ),
            expected_login_success=_db_bool(
                "expected_login_success", "EXPECTED_LOGIN_SUCCESS", True
            ),
            max_captcha_attempts=_db_int(
                "max_captcha_attempts",
                "MAX_CAPTCHA_ATTEMPTS",
                10,
                min_value=1,
                max_value=20,
            ),
            allow_manual_captcha_fallback=_db_bool(
                "allow_manual_captcha_fallback",
                "ALLOW_MANUAL_CAPTCHA_FALLBACK",
                True,
            ),
            login_max_attempts=_db_int(
                "login_max_attempts",
                "LOGIN_MAX_ATTEMPTS",
                max(max_attempts, 5),
                min_value=1,
                max_value=10,
            ),
            captcha_wait_timeout_ms=_db_int(
                "captcha_wait_timeout_ms",
                "LOGIN_CAPTCHA_TIMEOUT_MS",
                300000,
                min_value=1000,
            ),
            login_keep_open_ms=_db_int(
                "login_keep_open_ms", "LOGIN_KEEP_OPEN_MS", 0, min_value=0
            ),
            keep_browser_open_seconds=_db_int(
                "keep_browser_open_seconds", "KEEP_BROWSER_OPEN_SECONDS", 0, min_value=0
            ),
            poll_interval_ms=_db_int(
                "poll_interval_ms",
                "POLL_INTERVAL_MS",
                400,
                min_value=50,
                max_value=5000,
            ),
            ui_settle_ms=_db_int(
                "ui_settle_ms", "UI_SETTLE_MS", 200, min_value=0, max_value=5000
            ),
            vehicle_details_url=(
                _db_str("vehicle_details_url")
                or get_env_str("VEHICLE_DETAILS_URL", "", env_file_values=file_values)
            ),
            session_check_url=(
                _db_str("session_check_url")
                or get_env_str("SESSION_CHECK_URL", "", env_file_values=file_values)
            ),
            login_path_marker=(
                _db_str("login_path_marker")
                or get_env_str(
                    "PORTAL_LOGIN_PATH_MARKER", "IMDLogin", env_file_values=file_values
                )
            ),
            debug_discover_inputs=_db_bool(
                "debug_discover_inputs", "DEBUG_DISCOVER_INPUTS", False
            ),
            debug_dump_proposal_fields=_db_bool(
                "debug_dump_proposal_fields", "DEBUG_DUMP_PROPOSAL_FIELDS", False
            ),
            debug_save_captcha_image=_db_bool(
                "debug_save_captcha_image", "DEBUG_SAVE_CAPTCHA_IMAGE", False
            ),
            session_dir=resolve_project_path(
                "SESSION_DIR", ".auth", env_file_values=file_values
            ),
            screenshots_dir=resolve_project_path(
                "SCREENSHOTS_DIR", "screenshots", env_file_values=file_values
            ),
            logs_dir=resolve_project_path(
                "LOGS_DIR", "logs", env_file_values=file_values
            ),
        )
