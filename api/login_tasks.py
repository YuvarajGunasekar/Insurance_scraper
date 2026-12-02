"""Login task manager — CAPTCHA handling and full DB-driven automation."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock, Thread
from uuid import UUID, uuid4

from dotenv import dotenv_values
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from api.service import credential_fingerprint, get_api_logger
from config.portal_config import PortalConfig
from config.settings import (
    ConfigurationError,
    ENV_FILE,
    Settings,
    _get_bool,
    _get_float,
    _get_int,
    get_env_str,
    resolve_project_path,
)
from db.automation_config_client import get_active_automation_config
from pages.login_page import LoginPage
from scrapers.vehicle_scraper import (
    execute_automation_on_page,
    install_page_guards,
    load_automation_inputs,
)
from utils.artifacts import capture_screenshot, redact_secrets


class LoginTaskStatus(StrEnum):
    PENDING = "pending"
    AWAITING_CAPTCHA = "awaiting_captcha"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class LoginTaskError(RuntimeError):
    """Raised when a manual login task cannot safely continue."""


@dataclass(slots=True)
class LoginTask:
    task_id: UUID
    website_url: str
    status: LoginTaskStatus
    created_at: datetime
    updated_at: datetime
    message: str | None = None
    login_succeeded: bool | None = None
    result_summary: str | None = None
    error: str | None = None
    continue_event: Event | None = None
    cancel_event: Event | None = None


@dataclass(frozen=True, slots=True)
class LoginSubmission:
    task: LoginTask
    deduplicated: bool


class LoginTaskManager:
    """Launch login browsers, handle CAPTCHA, and run full DB-driven automation."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._lock = Lock()
        self._tasks: dict[UUID, LoginTask] = {}
        self._task_options: dict[UUID, dict[str, object]] = {}
        self._active_keys: dict[tuple[str, ...], UUID] = {}
        self._threads: dict[UUID, Thread] = {}
        # Read config once at startup; individual tasks re-read only when
        # the DB config overrides specific keys.
        self._config = self._read_nonsecret_config()
        self._max_history = int(self._config["task_max_history"])
        self._retention_seconds = int(self._config["task_retention_seconds"])
        self._max_text_length = int(self._config["max_text_length"])
        self._concurrency = BoundedSemaphore(int(self._config["max_concurrent_tasks"]))

    def start_login(
        self,
        website_url: str,
        username: str,
        password: str,
        *,
        db_config: dict[str, object] | None = None,
        quote_id: int | None = None,
        run_full_automation: bool = True,
    ) -> LoginSubmission:
        """Create a task to log in and run the full DB-driven automation."""
        # DB config takes priority; fall back to cached startup config.
        config = self._config
        username_sel = (
            str((db_config or {}).get("username_selector") or "").strip()
            or str(config["username_selector"])
        )
        password_sel = (
            str((db_config or {}).get("password_selector") or "").strip()
            or str(config["password_selector"])
        )
        login_btn_sel = (
            str((db_config or {}).get("login_button_selector") or "").strip()
            or str(config["login_button_selector"])
        )
        if not username_sel or not password_sel:
            raise LoginTaskError(
                "Set username_selector and password_selector in DB (automation_config) or .env."
            )
        if not login_btn_sel:
            raise LoginTaskError(
                "Set login_button_selector in DB (automation_config) or .env."
            )

        dedupe_key = (
            website_url,
            credential_fingerprint(username, password),
            str(quote_id) if quote_id is not None else "latest",
            "full" if run_full_automation else "login",
        )
        with self._lock:
            now = datetime.now(timezone.utc)
            self._prune_locked(now)

            existing_id = self._active_keys.get(dedupe_key)
            existing = self._tasks.get(existing_id) if existing_id else None
            if existing and existing.status in {
                LoginTaskStatus.PENDING,
                LoginTaskStatus.AWAITING_CAPTCHA,
                LoginTaskStatus.RUNNING,
            }:
                return LoginSubmission(replace(existing), deduplicated=True)

            if not self._concurrency.acquire(blocking=False):
                raise LoginTaskError(
                    "Maximum concurrent login sessions reached. Please retry shortly."
                )

            task = LoginTask(
                task_id=uuid4(),
                website_url=website_url,
                status=LoginTaskStatus.PENDING,
                created_at=now,
                updated_at=now,
                message="Opening the login page.",
                continue_event=Event(),
                cancel_event=Event(),
            )
            self._tasks[task.task_id] = task
            self._task_options[task.task_id] = {
                "db_config": dict(db_config) if db_config else None,
                "quote_id": quote_id,
                "run_full_automation": run_full_automation,
            }
            self._active_keys[dedupe_key] = task.task_id
            thread = Thread(
                target=self._run_task,
                args=(task.task_id, dedupe_key, website_url, username, password),
                name=f"manual-login-{task.task_id}",
                daemon=True,
            )
            self._threads[task.task_id] = thread
            try:
                thread.start()
            except Exception:
                self._concurrency.release()
                self._tasks.pop(task.task_id, None)
                self._task_options.pop(task.task_id, None)
                self._active_keys.pop(dedupe_key, None)
                self._threads.pop(task.task_id, None)
                raise
            return LoginSubmission(replace(task), deduplicated=False)

    def continue_login(self, task_id: UUID) -> LoginTask | None:
        """Signal the browser worker to continue after manual CAPTCHA entry."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if task.status is not LoginTaskStatus.AWAITING_CAPTCHA:
                raise LoginTaskError(
                    f"Task is {task.status.value}; it is not waiting for CAPTCHA entry."
                )
            assert task.continue_event is not None
            task.continue_event.set()
            return replace(task)

    def get(self, task_id: UUID) -> LoginTask | None:
        """Return a task snapshot without its events or credentials."""
        with self._lock:
            task = self._tasks.get(task_id)
            return replace(task) if task else None

    def shutdown(self) -> None:
        """Release workers waiting for user input when the API is stopping."""
        with self._lock:
            tasks = list(self._tasks.values())
        for task in tasks:
            if task.cancel_event is not None:
                task.cancel_event.set()
            if task.continue_event is not None:
                task.continue_event.set()

    def _prune_locked(self, now: datetime) -> None:
        terminal = {LoginTaskStatus.COMPLETED, LoginTaskStatus.FAILED}
        expired = [
            tid
            for tid, task in self._tasks.items()
            if task.status in terminal
            and tid not in self._threads
            and (now - task.updated_at).total_seconds() > self._retention_seconds
        ]
        for tid in expired:
            self._tasks.pop(tid, None)

        if len(self._tasks) > self._max_history:
            removable = sorted(
                (
                    task
                    for tid, task in self._tasks.items()
                    if task.status in terminal and tid not in self._threads
                ),
                key=lambda item: item.updated_at,
            )
            excess = len(self._tasks) - self._max_history
            for task in removable[:excess]:
                self._tasks.pop(task.task_id, None)

    def _run_task(
        self,
        task_id: UUID,
        dedupe_key: tuple[str, ...],
        website_url: str,
        username: str,
        password: str,
    ) -> None:
        try:
            succeeded = self._run_browser_login(
                task_id, website_url, username, password
            )
        except Exception as exc:
            safe_error = redact_secrets(str(exc), username, password)
            self._logger.error(
                "Login/automation task failed | operation=login | task_id=%s | "
                "url=%s | error=%s",
                task_id,
                website_url,
                safe_error,
            )
            self._set_state(
                task_id,
                LoginTaskStatus.FAILED,
                error=safe_error[: self._max_text_length],
                message="Task failed. See the API log for details.",
            )
        else:
            state = LoginTaskStatus.COMPLETED if succeeded else LoginTaskStatus.FAILED
            with self._lock:
                existing_summary = self._tasks[task_id].result_summary
            if succeeded and existing_summary:
                message = "Login and vehicle automation completed successfully."
            elif succeeded:
                message = "Login succeeded."
            else:
                message = "Login was not successful."
            self._set_state(
                task_id,
                state,
                login_succeeded=succeeded,
                message=message,
                error=None if succeeded else "The site did not show a successful login outcome.",
            )
            self._logger.info(
                "Login/automation task finished | operation=login | task_id=%s | "
                "url=%s | login_succeeded=%s",
                task_id,
                website_url,
                succeeded,
            )
        finally:
            with self._lock:
                if self._active_keys.get(dedupe_key) == task_id:
                    del self._active_keys[dedupe_key]
                self._threads.pop(task_id, None)
                self._task_options.pop(task_id, None)
            self._concurrency.release()

    def _run_browser_login(
        self, task_id: UUID, website_url: str, username: str, password: str
    ) -> bool:
        """Log in (with OCR or manual CAPTCHA pause) and run full DB-driven automation."""
        with self._lock:
            opts = dict(self._task_options.get(task_id) or {})
        db_config: dict[str, object] | None = opts.get("db_config")  # type: ignore[assignment]
        quote_id: int | None = opts.get("quote_id")  # type: ignore[assignment]
        run_full_automation = bool(opts.get("run_full_automation", True))

        db_row: dict | None = None
        if run_full_automation:
            db_row = load_automation_inputs(quote_id=quote_id)
            if db_config is None and db_row.get("automation_config_id") is not None:
                db_config = get_active_automation_config(
                    config_id=int(db_row["automation_config_id"])
                )

        settings = Settings.resolve(
            db_config=db_config,
            base_url=website_url,
            username=username,
            password=password,
        )
        portal_config = PortalConfig.from_db_and_env(
            db_config.get("portal_config") if isinstance(db_config, dict) else None  # type: ignore[arg-type]
        )
        page = None
        screenshots_dir: Path = settings.screenshots_dir
        self._logger.info(
            "Login/automation started | operation=open_login_page | task_id=%s | url=%s | full=%s",
            task_id,
            website_url,
            run_full_automation,
        )
        with sync_playwright() as playwright:
            browser_type = getattr(playwright, settings.browser)
            browser = browser_type.launch(headless=settings.headless)
            context = browser.new_context()
            page = context.new_page()
            page.set_default_timeout(settings.timeout_ms)
            page.set_default_navigation_timeout(settings.navigation_timeout_ms)
            dialog_handler = install_page_guards(context, page, self._logger)

            try:
                self._set_state(
                    task_id,
                    LoginTaskStatus.RUNNING,
                    message="Opening the login page and filling credentials.",
                )

                login_page = LoginPage(
                    page,
                    settings,
                    self._logger,
                    captcha_wait=lambda: self._wait_for_manual_captcha(
                        task_id,
                        settings.captcha_wait_timeout_ms / 1000,
                        page=page,
                        settings=settings,
                        portal_config=portal_config,
                    ),
                    portal_config=portal_config,
                )
                succeeded = login_page.login(max_attempts=settings.login_max_attempts)
                label = "api-login-success" if succeeded else "api-login-failure"
                capture_screenshot(page, screenshots_dir, label, self._logger, fallback_viewport=True)

                if succeeded and run_full_automation and db_row is not None:
                    self._set_state(
                        task_id,
                        LoginTaskStatus.RUNNING,
                        login_succeeded=True,
                        message="Login succeeded. Starting vehicle automation (filling form, scraping premium, saving to DB).",
                    )
                    summary = execute_automation_on_page(
                        page,
                        settings,
                        portal_config,
                        self._logger,
                        db_row,
                        fallback_dialog_handler=dialog_handler,
                        scrape_type="full",
                    )
                    self._set_state(
                        task_id,
                        LoginTaskStatus.RUNNING,
                        login_succeeded=True,
                        result_summary=summary[: self._max_text_length],
                        message="Vehicle automation and premium scraping completed.",
                    )

                keep_open_ms = (
                    settings.keep_browser_open_seconds * 1000
                    if settings.keep_browser_open_seconds > 0
                    else settings.login_keep_open_ms
                )
                if not settings.headless and keep_open_ms > 0:
                    self._set_state(
                        task_id,
                        LoginTaskStatus.RUNNING,
                        message="Browser is open. Close or wait for review timer.",
                        login_succeeded=succeeded,
                    )
                    with self._lock:
                        cancel_event = self._tasks[task_id].cancel_event
                    if cancel_event is not None:
                        cancel_event.wait(keep_open_ms / 1000.0)

                return succeeded
            except PlaywrightTimeoutError as exc:
                if page is not None:
                    capture_screenshot(
                        page, screenshots_dir, "api-login-timeout", self._logger, fallback_viewport=True
                    )
                raise LoginTaskError(
                    f"Browser operation timed out for {website_url}: {exc}"
                ) from exc
            except PlaywrightError as exc:
                if page is not None:
                    capture_screenshot(
                        page, screenshots_dir, "api-login-browser-error", self._logger, fallback_viewport=True
                    )
                raise LoginTaskError(
                    f"Browser operation failed for {website_url}: {exc}"
                ) from exc
            finally:
                for closer in (context.close, browser.close):
                    try:
                        closer()
                    except Exception as exc:
                        self._logger.debug(
                            "Browser resource close notice | task_id=%s | error=%s",
                            task_id,
                            exc,
                        )

    @staticmethod
    def _browser_login_completed(
        page, settings: Settings, portal_config: PortalConfig
    ) -> bool:
        """Return True if the user manually submitted login and left the login page."""
        try:
            login_marker = (
                getattr(settings, "login_path_marker", "")
                or portal_config.login_path_marker
            )
            success_sel = (settings.success_selector or "").strip()
            return bool(
                page.evaluate(
                    """args => {
                        const isVisible = sel => {
                            if (!sel) return false;
                            const el = document.querySelector(sel);
                            if (!el) return false;
                            const st = window.getComputedStyle(el);
                            return el.getClientRects().length > 0 &&
                                st.visibility !== 'hidden' && st.display !== 'none';
                        };
                        if (isVisible(args.successSelector)) return true;
                        const url = window.location.href || '';
                        if (args.loginMarker && !url.includes(args.loginMarker)) return true;
                        return false;
                    }""",
                    {
                        "successSelector": success_sel,
                        "loginMarker": login_marker,
                    },
                )
            )
        except Exception:
            return False

    def _wait_for_manual_captcha(
        self,
        task_id: UUID,
        timeout_seconds: float,
        *,
        page=None,
        settings: Settings | None = None,
        portal_config: PortalConfig | None = None,
    ) -> None:
        """Pause in awaiting_captcha until /continue is called OR user logs in via browser."""
        with self._lock:
            task = self._tasks[task_id]
            continue_event, cancel_event = task.continue_event, task.cancel_event
        assert continue_event is not None and cancel_event is not None

        continue_event.clear()
        self._set_state(
            task_id,
            LoginTaskStatus.AWAITING_CAPTCHA,
            message=(
                f"OCR could not solve the CAPTCHA automatically. "
                f"Enter the CAPTCHA in the browser and click Login, "
                f"or call POST /api/login/continue/{task_id} after entering it."
            ),
        )
        self._logger.info(
            "Waiting for manual CAPTCHA entry | task_id=%s | timeout=%.0fs",
            task_id,
            timeout_seconds,
        )

        deadline = time.monotonic() + max(0.5, timeout_seconds)
        while time.monotonic() < deadline:
            if cancel_event.is_set():
                raise LoginTaskError("Login task was cancelled.")
            if continue_event.is_set():
                self._logger.info(
                    "Manual CAPTCHA continue signal received | task_id=%s", task_id
                )
                break
            if (
                page is not None
                and settings is not None
                and portal_config is not None
                and self._browser_login_completed(page, settings, portal_config)
            ):
                self._logger.info(
                    "Detected completed manual login in browser | task_id=%s",
                    task_id,
                )
                break
            if page is not None:
                try:
                    page.wait_for_timeout(300)
                except Exception:
                    continue_event.wait(0.3)
            else:
                continue_event.wait(0.3)
        else:
            raise LoginTaskError("Timed out waiting for the CAPTCHA to be entered.")

        if cancel_event.is_set():
            raise LoginTaskError("Login task was cancelled.")
        self._set_state(
            task_id, LoginTaskStatus.RUNNING, message="Submitting/verifying login."
        )

    def _set_state(self, task_id: UUID, status: LoginTaskStatus, **updates) -> None:
        with self._lock:
            task = self._tasks[task_id]
            task.status = status
            task.updated_at = datetime.now(timezone.utc)
            for name, value in updates.items():
                setattr(task, name, value)

    @staticmethod
    def _read_nonsecret_config() -> dict[str, object]:
        file_values = dotenv_values(ENV_FILE)
        try:
            browser = get_env_str("BROWSER", "chromium", env_file_values=file_values).lower()
            if browser not in {"chromium", "firefox", "webkit"}:
                raise LoginTaskError("BROWSER must be chromium, firefox, or webkit.")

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
            login_max_attempts = _get_int(
                "LOGIN_MAX_ATTEMPTS",
                max(max_attempts, 5),
                min_value=1,
                max_value=10,
                env_file_values=file_values,
            )
            captcha_timeout_ms = _get_int(
                "LOGIN_CAPTCHA_TIMEOUT_MS", 300000, min_value=1000, env_file_values=file_values
            )
            keep_open_ms = _get_int(
                "LOGIN_KEEP_OPEN_MS", 0, min_value=0, env_file_values=file_values
            )
            poll_interval_ms = _get_int(
                "POLL_INTERVAL_MS", 400, min_value=50, max_value=5000, env_file_values=file_values
            )
            ui_settle_ms = _get_int(
                "UI_SETTLE_MS", 200, min_value=0, max_value=5000, env_file_values=file_values
            )
            max_captcha_attempts = _get_int(
                "MAX_CAPTCHA_ATTEMPTS", 10, min_value=1, max_value=20, env_file_values=file_values
            )
            max_concurrent = _get_int(
                "LOGIN_MAX_CONCURRENT_TASKS", 3, min_value=1, max_value=20, env_file_values=file_values
            )
            task_max_history = _get_int(
                "TASK_MAX_HISTORY", 500, min_value=10, env_file_values=file_values
            )
            task_retention_seconds = _get_int(
                "TASK_RETENTION_SECONDS", 3600, min_value=60, env_file_values=file_values
            )
            max_text_length = _get_int(
                "MAX_TASK_TEXT_LENGTH", 1000, min_value=100, env_file_values=file_values
            )

            return {
                "username_selector": get_env_str(
                    "USERNAME_SELECTOR", 'input[name="username"]', env_file_values=file_values
                ),
                "password_selector": get_env_str(
                    "PASSWORD_SELECTOR", 'input[name="password"]', env_file_values=file_values
                ),
                "captcha_selector": get_env_str(
                    "CAPTCHA_SELECTOR", "", env_file_values=file_values
                ),
                "login_button_selector": get_env_str(
                    "LOGIN_BUTTON_SELECTOR", 'button[type="submit"]', env_file_values=file_values
                ),
                "success_selector": get_env_str(
                    "SUCCESS_SELECTOR", "", env_file_values=file_values
                ),
                "failure_selector": get_env_str(
                    "FAILURE_SELECTOR", "", env_file_values=file_values
                ),
                "browser": browser,
                "headless": _get_bool("HEADLESS", False, env_file_values=file_values),
                "timeout_ms": timeout_ms,
                "navigation_timeout_ms": navigation_timeout_ms,
                "download_timeout_ms": download_timeout_ms,
                "max_attempts": max_attempts,
                "retry_backoff_seconds": retry_backoff_seconds,
                "login_max_attempts": login_max_attempts,
                "captcha_timeout_ms": captcha_timeout_ms,
                "keep_open_ms": keep_open_ms,
                "poll_interval_ms": poll_interval_ms,
                "ui_settle_ms": ui_settle_ms,
                "max_captcha_attempts": max_captcha_attempts,
                "allow_manual_captcha_fallback": _get_bool(
                    "ALLOW_MANUAL_CAPTCHA_FALLBACK", True, env_file_values=file_values
                ),
                "vehicle_details_url": get_env_str(
                    "VEHICLE_DETAILS_URL", "", env_file_values=file_values
                ),
                "session_check_url": get_env_str(
                    "SESSION_CHECK_URL", "", env_file_values=file_values
                ),
                "login_path_marker": get_env_str(
                    "PORTAL_LOGIN_PATH_MARKER", "IMDLogin", env_file_values=file_values
                ),
                "session_dir": resolve_project_path(
                    "SESSION_DIR", ".auth", env_file_values=file_values
                ),
                "screenshots_dir": resolve_project_path(
                    "SCREENSHOTS_DIR", "screenshots", env_file_values=file_values
                ),
                "logs_dir": resolve_project_path(
                    "LOGS_DIR", "logs", env_file_values=file_values
                ),
                "max_concurrent_tasks": max_concurrent,
                "task_max_history": task_max_history,
                "task_retention_seconds": task_retention_seconds,
                "max_text_length": max_text_length,
            }
        except ConfigurationError as exc:
            raise LoginTaskError(str(exc)) from exc
