"""Request and response models for the scraping API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, SecretStr


class ScrapeRequest(BaseModel):
    """Optional job overrides; automation inputs and credentials come from the DB."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {}},
    )

    quote_id: int | None = Field(default=None, ge=1)
    config_id: int | None = Field(default=None, ge=1)
    scrape_type: Literal["full"] = "full"
    username: str | None = Field(default=None, min_length=1, max_length=256)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=512)


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    scraper_configured: bool
    allowed_hosts_configured: bool


class ScrapeAccepted(BaseModel):
    task_id: UUID
    status: Literal["pending", "running"]
    deduplicated: bool = False


class ScrapeStatusResponse(BaseModel):
    task_id: UUID
    website_url: AnyHttpUrl
    scrape_type: Literal["full"]
    status: Literal["pending", "running", "completed", "failed"]
    created_at: datetime
    updated_at: datetime
    result_summary: str | None = None
    error: str | None = Field(default=None, max_length=1000)


class LoginRequest(BaseModel):
    """Credentials for login + full DB-driven automation; other data comes from DB."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "username": "your-authorized-username",
                "password": "your-authorized-password",
            }
        },
    )

    username: str | None = Field(default=None, min_length=1, max_length=256)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=512)
    website_url: AnyHttpUrl | None = None
    quote_id: int | None = Field(default=None, ge=1)
    config_id: int | None = Field(default=None, ge=1)
    run_full_automation: bool = True


class LoginAccepted(BaseModel):
    task_id: UUID
    status: Literal[
        "pending", "awaiting_captcha", "running", "completed", "failed"
    ]
    deduplicated: bool = False
    message: str | None = None


class LoginContinueResponse(BaseModel):
    task_id: UUID
    status: Literal["awaiting_captcha"]
    message: str


class LoginStatusResponse(BaseModel):
    task_id: UUID
    website_url: AnyHttpUrl
    status: Literal[
        "pending", "awaiting_captcha", "running", "completed", "failed"
    ]
    created_at: datetime
    updated_at: datetime
    message: str | None = None
    login_succeeded: bool | None = None
    result_summary: str | None = None
    error: str | None = Field(default=None, max_length=1000)


class ScrapeInputCreate(BaseModel):
    """All fields for creating a new scrape session (flat format).

    Internally the server distributes these fields across 6 normalized tables:
    insurance_quote, vehicle_details, cover_details, customer_details, nominee_details, address_details.
    """

    model_config = ConfigDict(extra="forbid")

    # Vehicle
    automation_config_id: int | None = Field(default=None, ge=1)
    registration_number: str
    rto_location: str
    make_model_variant: str
    manufacturing_year: str
    manufacturing_month: str
    fuel_type: str
    business_type: str
    customer_type: str
    is_new_vehicle: bool
    idv: str
    ncb_eligibility: str
    discount_percent: int
    purchase_date: str
    policy_start_date: str
    engine_number: str | None = None
    chassis_number: str | None = None
    seating_capacity: str | None = None
    vehicle_segment: str | None = None

    # OD covers
    cover_basic_od: bool
    cover_non_electrical_accessories: bool
    cover_electrical_accessories: bool
    cover_geo_extension: bool
    cover_driving_tuition: bool
    cover_fibre_glass_tank: bool
    cover_voluntary_deductible: bool
    cover_anti_theft_device: bool
    cover_specially_designed: bool
    cover_automobile_association: bool

    # Liability covers
    cover_tppd: bool
    cover_tppd_limit: str
    cover_basic_liability: bool
    cover_pa_to_owner_driver: bool
    cover_cpa_tenure: str
    cover_pa_to_named_passenger: bool
    cover_pa_to_unnamed_passenger: bool
    cover_pa_to_paid_driver: bool
    cover_liability_to_paid_driver: bool
    cover_liability_to_employees: bool

    # AddOn covers
    cover_nil_depreciation: bool
    cover_nil_depreciation_first_time: bool | None = None
    cover_electric_motor_protect: bool
    cover_ev_battery_protection: bool
    cover_ev_charger_cover: bool
    cover_hospi_cash_30: bool
    cover_hospi_cash_15: bool
    cover_emergency_medical: bool
    cover_assistance_cover_tw_shield: bool
    cover_assistance_cover_tw: bool
    cover_assistance_cover_24x7: bool
    cover_key_protect: bool
    cover_daily_allowance_7days: bool
    cover_emi_protection: bool
    cover_helmet_cover: bool = False
    cover_is_side_car: bool

    # Customer
    cust_first_name: str | None = None
    cust_middle_name: str | None = None
    cust_last_name: str | None = None
    cust_dob: str | None = None
    cust_pan: str | None = None
    cust_gender: str | None = None
    cust_occupation: str | None = None
    cust_marital_status: str | None = None
    cust_mobile: str | None = None
    cust_email: str | None = None
    cust_aadhar: str | None = None
    cust_nationality: str | None = None
    cust_registered_gst: str | None = None
    cust_related_party: str | None = None

    # Nominee
    nominee_name: str | None = None
    nominee_dob: str | None = None
    nominee_relation: str | None = None
    nominee_age: str | None = None

    # Address
    addr_flat: str | None = None
    addr_building: str | None = None
    addr_street: str | None = None
    addr_landmark: str | None = None
    addr_pincode: str | None = None
    addr_state: str | None = None
    addr_city: str | None = None
    addr_mobile: str | None = None
    addr_email: str | None = None
    addr_perm_same_as_comm: bool
    perm_flat: str | None = None
    perm_building: str | None = None
    perm_street: str | None = None
    perm_landmark: str | None = None
    perm_pincode: str | None = None
    perm_state: str | None = None
    perm_city: str | None = None

    # Flow flags
    continue_to_buy: bool
    validate_customer: bool
    upload_document: bool
    upload_doc_type: str | None = None
    upload_doc_path: str | None = None
    save_proposal: bool
    proceed_to_payment: bool
    click_get_coverage_details: bool
    click_calculate_premium: bool

    # Meta
    is_active: bool
    notes: str | None = None


class ScrapeInputResponse(BaseModel):
    """Summary of a scrape_input row (returned by list/get endpoints)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    registration_number: str
    rto_location: str
    make_model_variant: str
    manufacturing_year: str
    manufacturing_month: str
    fuel_type: str
    policy_start_date: str | None = None
    is_active: bool
    notes: str | None = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Nested (normalized) schemas — one sub-model per DB table
# ---------------------------------------------------------------------------


class VehicleInputCreate(BaseModel):
    """Vehicle Details form section → vehicle_details table."""

    registration_number: str
    rto_location: str
    make_model_variant: str
    manufacturing_year: str
    manufacturing_month: str
    fuel_type: str
    business_type: str
    customer_type: str
    is_new_vehicle: bool
    idv: str
    ncb_eligibility: str
    discount_percent: int
    purchase_date: str
    policy_start_date: str
    engine_number: str | None = None
    chassis_number: str | None = None


class CoverInputCreate(BaseModel):
    """Cover Details form section → cover_details table."""

    # OD Package
    cover_basic_od: bool
    cover_non_electrical_accessories: bool
    cover_electrical_accessories: bool
    cover_geo_extension: bool
    cover_driving_tuition: bool
    cover_fibre_glass_tank: bool
    cover_voluntary_deductible: bool
    cover_anti_theft_device: bool
    cover_specially_designed: bool
    cover_automobile_association: bool
    # Liability
    cover_tppd: bool
    cover_tppd_limit: str
    cover_basic_liability: bool
    cover_pa_to_owner_driver: bool
    cover_cpa_tenure: str
    cover_pa_to_named_passenger: bool
    cover_pa_to_unnamed_passenger: bool
    cover_pa_to_paid_driver: bool
    cover_liability_to_paid_driver: bool
    cover_liability_to_employees: bool
    # AddOn
    cover_nil_depreciation: bool
    cover_nil_depreciation_first_time: bool | None = None
    cover_electric_motor_protect: bool
    cover_ev_battery_protection: bool
    cover_ev_charger_cover: bool
    cover_hospi_cash_30: bool
    cover_hospi_cash_15: bool
    cover_emergency_medical: bool
    cover_assistance_cover_tw_shield: bool
    cover_assistance_cover_tw: bool
    cover_assistance_cover_24x7: bool
    cover_key_protect: bool
    cover_daily_allowance_7days: bool
    cover_emi_protection: bool
    cover_helmet_cover: bool = False
    cover_is_side_car: bool


class NomineeInputCreate(BaseModel):
    """Nominee sub-section → nominee_details table."""

    nominee_name: str | None = None
    nominee_dob: str | None = None
    nominee_relation: str | None = None
    nominee_age: str | None = None


class CustomerInputCreate(BaseModel):
    """Customer Details form section → customer_details table."""

    cust_first_name: str | None = None
    cust_middle_name: str | None = None
    cust_last_name: str | None = None
    cust_dob: str | None = None
    cust_pan: str | None = None
    cust_gender: str | None = None
    cust_occupation: str | None = None
    cust_marital_status: str | None = None
    cust_mobile: str | None = None
    cust_email: str | None = None
    cust_aadhar: str | None = None
    cust_nationality: str | None = None
    cust_registered_gst: str | None = None
    cust_related_party: str | None = None
    nominee: NomineeInputCreate = Field(default_factory=NomineeInputCreate)


class AddressInputCreate(BaseModel):
    """Communication + Permanent Address sections → address_details table."""

    addr_flat: str | None = None
    addr_building: str | None = None
    addr_street: str | None = None
    addr_landmark: str | None = None
    addr_pincode: str | None = None
    addr_state: str | None = None
    addr_city: str | None = None
    addr_mobile: str | None = None
    addr_email: str | None = None
    addr_perm_same_as_comm: bool
    perm_flat: str | None = None
    perm_building: str | None = None
    perm_street: str | None = None
    perm_landmark: str | None = None
    perm_pincode: str | None = None
    perm_state: str | None = None
    perm_city: str | None = None


class SessionFlowCreate(BaseModel):
    """Proposal flow control flags → insurance_quote table."""

    automation_config_id: int | None = Field(default=None, ge=1)
    continue_to_buy: bool
    validate_customer: bool
    upload_document: bool
    upload_doc_type: str | None = None
    upload_doc_path: str | None = None
    save_proposal: bool
    proceed_to_payment: bool
    click_get_coverage_details: bool
    click_calculate_premium: bool
    is_active: bool
    notes: str | None = None


class AutomationConfigCreate(BaseModel):
    """Portal URL, credentials, selectors, and runtime settings stored in DB."""

    model_config = ConfigDict(extra="forbid")

    profile_name: str = Field(default="default", min_length=1, max_length=128)
    website_url: AnyHttpUrl
    username: str = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=1, max_length=512)
    allowed_hosts: str | None = None
    scraper_callable: str | None = None
    vehicle_details_url: str | None = None
    session_check_url: str | None = None
    login_path_marker: str | None = None
    username_selector: str | None = None
    password_selector: str | None = None
    login_button_selector: str | None = None
    success_selector: str | None = None
    failure_selector: str | None = None
    captcha_selector: str | None = None
    browser: Literal["chromium", "firefox", "webkit"] | None = None
    headless: bool | None = None
    timeout_ms: int | None = Field(default=None, ge=1)
    navigation_timeout_ms: int | None = Field(default=None, ge=1)
    download_timeout_ms: int | None = Field(default=None, ge=1)
    max_attempts: int | None = Field(default=None, ge=1, le=3)
    retry_backoff_seconds: float | None = Field(default=None, ge=0.0, le=30.0)
    max_captcha_attempts: int | None = Field(default=None, ge=1, le=20)
    allow_manual_captcha_fallback: bool | None = None
    login_max_attempts: int | None = Field(default=None, ge=1, le=10)
    captcha_wait_timeout_ms: int | None = Field(default=None, ge=1000)
    login_keep_open_ms: int | None = Field(default=None, ge=0)
    keep_browser_open_seconds: int | None = Field(default=None, ge=0)
    poll_interval_ms: int | None = Field(default=None, ge=50, le=5000)
    ui_settle_ms: int | None = Field(default=None, ge=0, le=5000)
    expected_login_success: bool | None = None
    debug_discover_inputs: bool | None = None
    debug_dump_proposal_fields: bool | None = None
    debug_save_captcha_image: bool | None = None
    portal_config: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True
    notes: str | None = None


class AutomationConfigResponse(BaseModel):
    """Sanitized view of an automation_config DB row (password is never returned)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    profile_name: str
    website_url: str
    username: str
    has_password: bool
    allowed_hosts: str | None = None
    scraper_callable: str | None = None
    vehicle_details_url: str | None = None
    session_check_url: str | None = None
    login_path_marker: str | None = None
    username_selector: str | None = None
    password_selector: str | None = None
    login_button_selector: str | None = None
    success_selector: str | None = None
    failure_selector: str | None = None
    captcha_selector: str | None = None
    browser: str | None = None
    headless: bool | None = None
    timeout_ms: int | None = None
    navigation_timeout_ms: int | None = None
    download_timeout_ms: int | None = None
    max_attempts: int | None = None
    retry_backoff_seconds: float | None = None
    max_captcha_attempts: int | None = None
    allow_manual_captcha_fallback: bool | None = None
    login_max_attempts: int | None = None
    captcha_wait_timeout_ms: int | None = None
    login_keep_open_ms: int | None = None
    keep_browser_open_seconds: int | None = None
    poll_interval_ms: int | None = None
    ui_settle_ms: int | None = None
    expected_login_success: bool | None = None
    debug_discover_inputs: bool | None = None
    debug_dump_proposal_fields: bool | None = None
    debug_save_captcha_image: bool | None = None
    portal_config: dict[str, Any] = Field(default_factory=dict)
    is_active: bool
    notes: str | None = None
    created_at: datetime
    updated_at: datetime


class ScrapeSessionCreate(BaseModel):
    """Structured (nested) alternative to ScrapeInputCreate."""

    vehicle: VehicleInputCreate
    covers: CoverInputCreate
    customer: CustomerInputCreate
    address: AddressInputCreate
    flow: SessionFlowCreate

    def to_flat(self) -> dict:
        """Flatten nested structure to the same dict format as ScrapeInputCreate."""
        flat: dict = {}
        flat.update(self.vehicle.model_dump())
        flat.update(self.covers.model_dump())
        cust = self.customer.model_dump(exclude={"nominee"})
        flat.update(cust)
        flat.update(self.customer.nominee.model_dump())
        flat.update(self.address.model_dump())
        flat.update(self.flow.model_dump())
        return flat
