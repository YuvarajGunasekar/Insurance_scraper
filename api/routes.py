"""API routes for health, scrape submission, login orchestration, and quote inputs."""

from __future__ import annotations

import logging
from functools import partial
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status

from api.login_tasks import LoginTaskError, LoginTaskManager, LoginTaskStatus
from api.schemas import (
    AutomationConfigCreate,
    AutomationConfigResponse,
    HealthResponse,
    LoginAccepted,
    LoginContinueResponse,
    LoginRequest,
    LoginStatusResponse,
    ScrapeAccepted,
    ScrapeInputCreate,
    ScrapeInputResponse,
    ScrapeRequest,
    ScrapeSessionCreate,
    ScrapeStatusResponse,
)
from api.service import (
    ScraperConfigurationError,
    ScraperNotConfiguredError,
    TargetNotAllowedError,
    _config_value,
    allowed_hosts_are_configured,
    credential_fingerprint,
    get_api_logger,
    get_env_username,
    get_scrape_website_url,
    load_scraper_callable,
    mask_pii_fields,
    parse_allowed_hosts,
    run_scraper,
    scraper_is_configured,
    validate_target_url,
    verify_api_auth,
)
from api.task_manager import TaskManager
from db.automation_config_client import (
    activate_automation_config as activate_automation_config_row,
    get_active_automation_config,
    get_automation_config_by_id,
    list_automation_configs,
    sanitize_automation_config,
    save_automation_config,
)
from db.connection import OperationalError
from db.postgres_client import ensure_table
from db.scrape_input_client import (
    activate_scrape_input as activate_scrape_input_row,
    get_insurance_quote_complete as fetch_insurance_quote_complete,
    get_insurance_quote_sections as fetch_insurance_quote_sections,
    get_latest_scrape_input,
    get_scrape_input_by_id,
    list_insurance_quotes as fetch_insurance_quotes,
    list_scrape_inputs,
    save_scrape_input,
)

router = APIRouter(prefix="/api")

# Logger is initialised once at import time — no need to call get_api_logger()
# inside every route function.
_logger: logging.Logger = get_api_logger()


# ---------------------------------------------------------------------------
# Private helpers shared by start_scrape and start_login
# ---------------------------------------------------------------------------

def _db_str(db_config: dict | None, key: str) -> str:
    """Return a stripped string from db_config, or '' when absent."""
    return str((db_config or {}).get(key) or "").strip()


def _load_db_config(
    config_id: int | None,
    quote_id: int | None,
) -> tuple[dict | None, int | None]:
    """Load the active automation_config from DB.

    Returns (db_config, resolved_config_id).
    Raises HTTPException on DB errors or missing rows.
    """
    try:
        ensure_table()
        resolved_cfg_id = config_id
        if quote_id is not None and resolved_cfg_id is None:
            quote_row = get_scrape_input_by_id(quote_id)
            if quote_row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"scrape_input id={quote_id} not found in DB.",
                )
            if quote_row.get("automation_config_id") is not None:
                resolved_cfg_id = int(quote_row["automation_config_id"])
        db_config = get_active_automation_config(config_id=resolved_cfg_id)
    except HTTPException:
        raise
    except Exception as exc:
        _logger.error("Failed to load automation_config from DB | error=%s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database error while loading automation_config: {exc}",
        ) from exc

    if config_id is not None and db_config is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"automation_config id={config_id} not found in DB.",
        )
    resolved_config_id = int(db_config["id"]) if db_config is not None else None
    return db_config, resolved_config_id


def _resolve_credentials(
    req_username: str | None,
    req_password: str | None,
    db_config: dict | None,
) -> tuple[str, str]:
    """Return (username, password) from request → DB → .env fallback chain."""
    username = req_username or _db_str(db_config, "username") or get_env_username()
    password = (
        req_password
        if req_password is not None
        else (
            str(db_config["password"])
            if db_config and db_config.get("password")
            else _config_value("PASSWORD")
        )
    )
    return username, password


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Report API availability and whether integration settings exist."""
    return HealthResponse(
        scraper_configured=scraper_is_configured(),
        allowed_hosts_configured=allowed_hosts_are_configured(),
    )


# ---------------------------------------------------------------------------
# Scrape
# ---------------------------------------------------------------------------

@router.post(
    "/scrape",
    response_model=ScrapeAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_api_auth)],
)
def start_scrape(
    request: Request,
    payload: ScrapeRequest | None = Body(default=None),
) -> ScrapeAccepted:
    """Queue a scraper run using DB-backed quote and automation config."""
    quote_id = payload.quote_id if payload else None
    config_id = payload.config_id if payload else None
    scrape_type = payload.scrape_type if payload else "full"
    req_username = payload.username if payload else None
    req_password = (
        payload.password.get_secret_value()
        if payload and payload.password is not None
        else None
    )

    requires_db = (
        req_username is None
        or req_password is None
        or quote_id is not None
        or config_id is not None
    )

    db_config: dict | None = None
    resolved_quote_id: int | None = quote_id
    resolved_config_id: int | None = config_id

    if requires_db:
        # Load the quote row to resolve the config id.
        try:
            ensure_table()
            quote_row = (
                get_scrape_input_by_id(quote_id)
                if quote_id is not None
                else get_latest_scrape_input()
            )
        except Exception as exc:
            _logger.error("Failed to load scrape quote from DB | error=%s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Database error while loading scrape inputs: {exc}",
            ) from exc

        if quote_row is None:
            detail = (
                f"scrape_input id={quote_id} not found in DB."
                if quote_id is not None
                else "No active scrape_input row found. POST to /api/scrape-input to create one."
            )
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)

        resolved_quote_id = int(quote_row["quote_id"])
        lookup_cfg_id = config_id if config_id is not None else quote_row.get("automation_config_id")

        try:
            db_config = get_active_automation_config(
                config_id=int(lookup_cfg_id) if lookup_cfg_id is not None else None
            )
        except Exception as exc:
            _logger.error("Failed to load automation_config from DB | error=%s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Database error while loading automation_config: {exc}",
            ) from exc

        if lookup_cfg_id is not None and db_config is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"automation_config id={lookup_cfg_id} not found in DB.",
            )
        if db_config is not None:
            resolved_config_id = int(db_config["id"])
    else:
        try:
            db_config = get_active_automation_config()
            if db_config is not None:
                resolved_config_id = int(db_config["id"])
        except (OperationalError, RuntimeError):
            db_config = None
        except Exception:
            db_config = None

    website_url = ""
    try:
        website_url = get_scrape_website_url(db_config)
        validate_target_url(
            website_url,
            extra_allowed_hosts=parse_allowed_hosts(_db_str(db_config, "allowed_hosts")),
        )
        scraper = load_scraper_callable(_db_str(db_config, "scraper_callable") or None)
    except ScraperNotConfiguredError as exc:
        _logger.error("Scrape rejected | url=%s | error=%s", website_url, exc)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except ScraperConfigurationError as exc:
        _logger.exception("Scraper config error | url=%s", website_url)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except TargetNotAllowedError as exc:
        _logger.warning("Scrape target rejected | url=%s | error=%s", website_url, exc)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    username, password = _resolve_credentials(req_username, req_password, db_config)
    if not username or not password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Portal username and password are required. "
                "Configure them in DB (POST /api/automation-config) or .env."
            ),
        )

    scraper_kwargs: dict = {}
    if resolved_quote_id is not None:
        scraper_kwargs["quote_id"] = resolved_quote_id
    if resolved_config_id is not None:
        scraper_kwargs["config_id"] = resolved_config_id

    manager: TaskManager = request.app.state.task_manager
    work = partial(run_scraper, scraper, website_url, username, password, scrape_type, **scraper_kwargs)
    submission = manager.submit(
        website_url,
        scrape_type,
        work,
        dedupe_token=credential_fingerprint(username, password),
    )
    if submission.deduplicated:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "A scrape task is already running or in cooldown. Please wait.",
                "task_id": str(submission.task.task_id),
                "current_status": submission.task.status.value,
            },
        )
    return ScrapeAccepted(
        task_id=submission.task.task_id,
        status=submission.task.status.value,
        deduplicated=False,
    )


@router.get(
    "/scrape/status/{task_id}",
    response_model=ScrapeStatusResponse,
    dependencies=[Depends(verify_api_auth)],
)
def scrape_status(task_id: UUID, request: Request) -> ScrapeStatusResponse:
    """Return the in-memory state for a previously accepted scrape task."""
    manager: TaskManager = request.app.state.task_manager
    task = manager.get(task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Scrape task not found. Tasks are kept in memory per API process.",
        )
    return ScrapeStatusResponse(
        task_id=task.task_id,
        website_url=task.website_url,
        scrape_type=task.scrape_type,
        status=task.status.value,
        created_at=task.created_at,
        updated_at=task.updated_at,
        result_summary=task.result_summary,
        error=task.error,
    )


# ---------------------------------------------------------------------------
# Login + full automation
# ---------------------------------------------------------------------------

@router.post(
    "/login",
    response_model=LoginAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_api_auth)],
)
def start_login(
    request: Request,
    payload: LoginRequest | None = Body(default=None),
) -> LoginAccepted:
    """Log in (auto-solving CAPTCHA) and run the full DB-driven vehicle automation."""
    quote_id = payload.quote_id if payload else None
    config_id = payload.config_id if payload else None
    run_full_automation = payload.run_full_automation if payload else True
    req_url = str(payload.website_url) if (payload and payload.website_url) else None
    req_username = payload.username if payload else None
    req_password = (
        payload.password.get_secret_value()
        if payload and payload.password is not None
        else None
    )

    requires_db = (
        req_url is None
        or req_username is None
        or req_password is None
        or quote_id is not None
        or config_id is not None
    )

    if requires_db:
        db_config, _ = _load_db_config(config_id, quote_id)
    else:
        try:
            db_config = get_active_automation_config()
        except (OperationalError, RuntimeError):
            db_config = None
        except Exception:
            db_config = None

    website_url = req_url or _db_str(db_config, "website_url") or _config_value("BASE_URL")
    username, password = _resolve_credentials(req_username, req_password, db_config)

    if not website_url or not username or not password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "website_url, username, and password are required. "
                "Configure them in DB (POST /api/automation-config), .env, or the request."
            ),
        )

    try:
        validate_target_url(
            website_url,
            extra_allowed_hosts=parse_allowed_hosts(_db_str(db_config, "allowed_hosts")),
        )
        manager: LoginTaskManager = request.app.state.login_task_manager
        submission = manager.start_login(
            website_url,
            username,
            password,
            db_config=db_config,
            quote_id=quote_id,
            run_full_automation=run_full_automation,
        )
    except TargetNotAllowedError as exc:
        _logger.warning("Login target rejected | url=%s | error=%s", website_url, exc)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (ScraperNotConfiguredError, LoginTaskError) as exc:
        _logger.error("Login request rejected | url=%s | error=%s", website_url, exc)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    if submission.deduplicated:
        _logger.info("Dedup hit | task_id=%s", submission.task.task_id)

    return LoginAccepted(
        task_id=submission.task.task_id,
        status=submission.task.status.value,
        deduplicated=submission.deduplicated,
    )


@router.post(
    "/login/continue/{task_id}",
    response_model=LoginContinueResponse,
    dependencies=[Depends(verify_api_auth)],
)
def continue_login(task_id: UUID, request: Request) -> LoginContinueResponse:
    """Signal the browser to continue after manual CAPTCHA entry."""
    manager: LoginTaskManager = request.app.state.login_task_manager
    try:
        task = manager.continue_login(task_id)
    except LoginTaskError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Login task not found.")
    return LoginContinueResponse(
        task_id=task.task_id,
        status=LoginTaskStatus.AWAITING_CAPTCHA.value,
        message="Continue signal sent. Check /api/login/status for the result.",
    )


@router.get(
    "/login/status/{task_id}",
    response_model=LoginStatusResponse,
    dependencies=[Depends(verify_api_auth)],
)
def login_status(task_id: UUID, request: Request) -> LoginStatusResponse:
    """Return login-task state (credentials never included)."""
    manager: LoginTaskManager = request.app.state.login_task_manager
    task = manager.get(task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Login task not found.")
    return LoginStatusResponse(
        task_id=task.task_id,
        website_url=task.website_url,
        status=task.status.value,
        created_at=task.created_at,
        updated_at=task.updated_at,
        message=task.message,
        login_succeeded=task.login_succeeded,
        result_summary=task.result_summary,
        error=task.error,
    )


# ---------------------------------------------------------------------------
# scrape-input CRUD
# ---------------------------------------------------------------------------

@router.post(
    "/scrape-input",
    response_model=ScrapeInputResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_api_auth)],
)
def create_scrape_input(payload: ScrapeInputCreate) -> ScrapeInputResponse:
    """Create a new scrape_input row."""
    try:
        new_id = save_scrape_input(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    row = get_scrape_input_by_id(new_id)
    if row is None:
        raise HTTPException(status_code=500, detail="Failed to retrieve created row.")
    return ScrapeInputResponse(**row)


@router.get(
    "/scrape-input/latest",
    response_model=ScrapeInputResponse,
    dependencies=[Depends(verify_api_auth)],
)
def get_latest_scrape_input_route() -> ScrapeInputResponse:
    """Return the most-recently-created active scrape_input row."""
    row = get_latest_scrape_input()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active scrape_input row found. POST to /api/scrape-input to create one.",
        )
    return ScrapeInputResponse(**row)


@router.get(
    "/scrape-input/{input_id}",
    response_model=ScrapeInputResponse,
    dependencies=[Depends(verify_api_auth)],
)
def get_scrape_input_by_id_route(input_id: int) -> ScrapeInputResponse:
    """Return a specific scrape_input row by id."""
    row = get_scrape_input_by_id(input_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"scrape_input id={input_id} not found.",
        )
    return ScrapeInputResponse(**row)


@router.get(
    "/scrape-input",
    response_model=list[ScrapeInputResponse],
    dependencies=[Depends(verify_api_auth)],
)
def list_scrape_inputs_route(
    limit: int = Query(default=20, ge=1, le=200),
) -> list[ScrapeInputResponse]:
    """List recent scrape_input rows (newest first)."""
    return [ScrapeInputResponse(**r) for r in list_scrape_inputs(limit=limit)]


@router.patch(
    "/scrape-input/{input_id}/activate",
    response_model=ScrapeInputResponse,
    dependencies=[Depends(verify_api_auth)],
)
def activate_scrape_input(input_id: int) -> ScrapeInputResponse:
    """Set is_active=TRUE for a scrape_input row."""
    row = activate_scrape_input_row(input_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Quote id={input_id} not found.")
    return ScrapeInputResponse(**row)


@router.post(
    "/scrape-session",
    response_model=ScrapeInputResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_api_auth)],
)
def create_scrape_session(payload: ScrapeSessionCreate) -> ScrapeInputResponse:
    """Create a scrape session using the structured (nested) format."""
    try:
        new_id = save_scrape_input(payload.to_flat())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    row = get_scrape_input_by_id(new_id)
    if row is None:
        raise HTTPException(status_code=500, detail="Failed to retrieve created session.")
    return ScrapeInputResponse(**row)


# ---------------------------------------------------------------------------
# Relational quotes read API
# ---------------------------------------------------------------------------

@router.get("/quotes", dependencies=[Depends(verify_api_auth)])
def list_insurance_quotes(limit: int = Query(default=20, ge=1, le=200)) -> list[dict]:
    """List scraped insurance quotes from the relational master table."""
    return fetch_insurance_quotes(limit=limit)


@router.get("/quotes/{quote_id}", dependencies=[Depends(verify_api_auth)])
def get_insurance_quote_complete(quote_id: int) -> dict:
    """Get the full policy quote joined across all 7 relational tables."""
    row = fetch_insurance_quote_complete(quote_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Insurance quote id={quote_id} not found.")
    return mask_pii_fields(row)


@router.get("/quotes/{quote_id}/sections", dependencies=[Depends(verify_api_auth)])
def get_insurance_quote_sections(quote_id: int) -> dict:
    """Get the policy quote broken down into its individual form sections."""
    sections = fetch_insurance_quote_sections(quote_id)
    if not sections:
        raise HTTPException(status_code=404, detail=f"Quote id={quote_id} not found.")
    return mask_pii_fields(sections)


# ---------------------------------------------------------------------------
# automation-config CRUD
# ---------------------------------------------------------------------------

@router.post(
    "/automation-config",
    response_model=AutomationConfigResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_api_auth)],
)
def create_or_update_automation_config(payload: AutomationConfigCreate) -> AutomationConfigResponse:
    """Save portal URL, credentials, selectors, and runtime settings in DB."""
    ensure_table()
    data = payload.model_dump()
    data["website_url"] = str(payload.website_url)
    data["password"] = payload.password.get_secret_value()
    try:
        new_id = save_automation_config(data)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    row = get_automation_config_by_id(new_id)
    if row is None:
        raise HTTPException(status_code=500, detail="Failed to retrieve saved automation config.")
    return AutomationConfigResponse(**sanitize_automation_config(row))


@router.get(
    "/automation-config/active",
    response_model=AutomationConfigResponse,
    dependencies=[Depends(verify_api_auth)],
)
def get_active_automation_config_route() -> AutomationConfigResponse:
    """Return the active automation_config row (password omitted)."""
    ensure_table()
    row = get_active_automation_config()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active automation_config found. POST to /api/automation-config to create one.",
        )
    return AutomationConfigResponse(**sanitize_automation_config(row))


@router.get(
    "/automation-config/{config_id}",
    response_model=AutomationConfigResponse,
    dependencies=[Depends(verify_api_auth)],
)
def get_automation_config_by_id_route(config_id: int) -> AutomationConfigResponse:
    """Return a specific automation_config row by ID (password omitted)."""
    ensure_table()
    row = get_automation_config_by_id(config_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"automation_config id={config_id} not found.",
        )
    return AutomationConfigResponse(**sanitize_automation_config(row))


@router.get(
    "/automation-config",
    response_model=list[AutomationConfigResponse],
    dependencies=[Depends(verify_api_auth)],
)
def list_automation_configs_route(
    limit: int = Query(default=20, ge=1, le=200),
) -> list[AutomationConfigResponse]:
    """List automation_config profiles (newest first, passwords omitted)."""
    ensure_table()
    return [
        AutomationConfigResponse(**sanitize_automation_config(r))
        for r in list_automation_configs(limit=limit)
    ]


@router.patch(
    "/automation-config/{config_id}/activate",
    response_model=AutomationConfigResponse,
    dependencies=[Depends(verify_api_auth)],
)
def activate_automation_config_route(config_id: int) -> AutomationConfigResponse:
    """Set is_active=TRUE on an automation_config row."""
    ensure_table()
    row = activate_automation_config_row(config_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"automation_config id={config_id} not found.",
        )
    return AutomationConfigResponse(**sanitize_automation_config(row))
