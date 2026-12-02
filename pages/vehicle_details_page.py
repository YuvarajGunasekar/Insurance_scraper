"""Page Object and data models for the Vehicle Details and Cover Details workflow."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from config.portal_config import PortalConfig
from config.settings import Settings
from db.cover_registry import COVER_SPECS
from pages.base_page import BasePage
from pages.kendo_helpers import (
    check_visible_radio,
    click_kendo_dropdown,
    escape_selector_value,
    expand_section,
    fill_field,
    get_field_value,
    kendo_pick,
    kendo_pick_autocomplete,
    log_site_messages,
    money_or_none,
    safe_set_kendo_dropdown,
    wait_for_network_quiet,
)


class SiteRejectedQuote(RuntimeError):
    """Raised when the insurer site rejects a quote due to business rules."""


# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------


@dataclass
class VehicleFormInput:
    """All fields needed to fill the Vehicle Details form."""

    registration_number: str
    rto_location: str
    manufacturing_year: str
    manufacturing_month: str
    purchase_registration_date: str
    policy_start_date: str
    make_model_variant: str
    idv: str
    fuel_type: str
    business_type: str
    customer_type: str
    ncb_eligibility: str
    data_discount_percent: int
    is_new_vehicle: bool
    seating_capacity: str = ""
    vehicle_segment: str = ""
    engine_number: str = ""
    chassis_number: str = ""


@dataclass
class CoverDetailsInput:
    """Options for the Cover Details section (OD Package, Liability, AddOns)."""

    basic_od: bool
    non_electrical_accessories: bool
    electrical_accessories: bool
    geo_extension: bool
    driving_tuition: bool
    fibre_glass_tank: bool
    voluntary_deductible: bool
    anti_theft_device: bool
    specially_designed: bool
    automobile_association: bool
    tppd: bool
    tppd_limit: str
    basic_liability: bool
    pa_to_owner_driver: bool
    cpa_tenure: str
    pa_to_named_passenger: bool
    pa_to_unnamed_passenger: bool
    pa_to_paid_driver: bool
    liability_to_paid_driver: bool
    liability_to_employees: bool
    nil_depreciation_first_time: bool | None
    nil_depreciation: bool
    electric_motor_protect: bool
    ev_battery_protection: bool
    ev_charger_cover: bool
    hospi_cash_30: bool
    hospi_cash_15: bool
    emergency_medical: bool
    assistance_cover_tw_shield: bool
    assistance_cover_tw: bool
    assistance_cover_24x7: bool
    key_protect: bool
    daily_allowance_7days: bool
    emi_protection: bool
    is_side_car: bool
    helmet_cover: bool = False


@dataclass
class CustomerInput:
    """All fields needed to fill Customer Details on the Proposal form."""

    customer_type: str
    first_name: str
    middle_name: str
    last_name: str
    dob: str
    pan: str
    gender: str
    occupation: str
    marital_status: str
    mobile: str
    email: str
    aadhar: str
    nationality: str
    registered_under_gst: str
    related_party: str
    nominee_name: str
    nominee_dob: str
    nominee_relation: str
    nominee_age: str


@dataclass
class AddressInput:
    """Communication (and optionally Permanent) address fields."""

    flat: str
    building: str
    street: str
    landmark: str
    pincode: str
    state: str
    city: str
    mobile: str
    email: str
    same_as_comm: bool
    perm_flat: str = ""
    perm_building: str = ""
    perm_street: str = ""
    perm_landmark: str = ""
    perm_pincode: str = ""
    perm_state: str = ""
    perm_city: str = ""


@dataclass
class CoverageDetails:
    """Coverage + premium details scraped after the quote/proposal flow."""

    registration_number: str = ""
    rto_location: str = ""
    manufacturing_year: str = ""
    manufacturing_month: str = ""
    policy_start_date: str = ""
    fuel_type: str = ""
    make_model_variant: str = ""
    idv: Optional[str] = None
    ex_showroom_price: Optional[str] = None
    base_od_premium: Optional[str] = None
    tp_premium: Optional[str] = None
    net_premium: Optional[str] = None
    gst: Optional[str] = None
    total_premium: Optional[str] = None
    own_damage_premium: Optional[str] = None
    third_party_premium: Optional[str] = None
    proposal_number: Optional[str] = None
    trace_id: Optional[str] = None
    cover_type: Optional[str] = None
    vehicle_make_model: Optional[str] = None
    cc_watt: Optional[str] = None
    vehicle_segment: Optional[str] = None
    zone: Optional[str] = None
    seating_capacity: Optional[str] = None
    lcc: Optional[str] = None
    od_covers: Optional[str] = None
    liability_covers: Optional[str] = None
    addon_covers: Optional[str] = None
    raw_coverage_text: Optional[str] = None
    extra_fields: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Search term & scoring helpers
# ---------------------------------------------------------------------------


def clean_model_string(raw: str | None) -> str:
    """Normalize a model string, stripping quotes and invalid sentinel text."""
    if not raw or any(bad in str(raw).lower() for bad in ("no record", "no data")):
        return ""
    return str(raw).replace('"', "").replace("'", "").strip()


def get_model_search_terms(model: str) -> list[str]:
    """Extract clean autocomplete search terms from a model string."""
    clean = clean_model_string(model)
    if not clean:
        return []
    parts = [p.strip() for p in clean.split("|") if p.strip()]
    terms: list[str] = []
    if len(parts) >= 2:
        make, model_name = parts[0], parts[1]
        terms.extend([model_name, f"{make} {model_name}".strip(), make])
    else:
        words = clean.split()
        if len(words) >= 2:
            terms.extend([words[1], " ".join(words[:2]), words[0], clean])
        else:
            terms.append(clean)

    seen: set[str] = set()
    res: list[str] = []
    for term in terms:
        t_clean = re.sub(r"[^a-zA-Z0-9 ]+", " ", term).strip()
        if t_clean and t_clean.lower() not in seen and len(t_clean) >= 2:
            seen.add(t_clean.lower())
            res.append(t_clean)
    return res


def score_model_option(
    option_text: str, target: str, invalid_words: tuple[str, ...]
) -> int:
    """Score how well a dropdown suggestion matches the requested model/variant."""
    opt = option_text.lower().strip()
    tgt = clean_model_string(target).lower().strip()
    if not opt or any(bad in opt for bad in invalid_words):
        return -1
    if opt == tgt:
        return 10000
    score = 2000 if (tgt in opt or opt in tgt) else 0
    parts = [p.strip() for p in tgt.split("|") if p.strip()]
    variant_tokens: list[str] = []
    if len(parts) >= 3:
        for p in parts[2:]:
            p_sub = re.sub(r"cc/watt\s*\d+", "", p, flags=re.I).strip()
            variant_tokens.extend(w for w in re.split(r"[^a-zA-Z0-9]+", p_sub) if w)
    else:
        words = tgt.split()
        if len(words) > 2:
            variant_tokens = words[2:]

    opt_words = set(re.findall(r"[a-zA-Z0-9]+", opt))
    for tok in variant_tokens:
        if tok.lower() in opt_words:
            score += 200
    base_words = set(re.findall(r"[a-zA-Z0-9]+", tgt)) - {
        tok.lower() for tok in variant_tokens
    }
    for bw in base_words:
        if bw in opt_words:
            score += 20
    return score


def get_rto_search_terms(rto: str) -> list[str]:
    """Extract optimal autocomplete search terms from an RTO string."""
    clean = str(rto).replace('"', "").replace("'", "").strip()
    terms: list[str] = []

    code_match = re.search(r"\b([A-Za-z]{2})[-\s]?(\d{1,2})\b", clean)
    if code_match:
        state_prefix = code_match.group(1).upper()
        num_suffix = code_match.group(2).zfill(2)
        terms.extend([f"{state_prefix}-{num_suffix}", f"{state_prefix}{num_suffix}"])

    if "|" in clean:
        parts = [p.strip() for p in clean.split("|") if p.strip()]
        for p in reversed(parts):
            if re.match(r"^[A-Za-z]{2}[-\s]?\d{1,2}$", p):
                continue
            p_sub = re.sub(r"\(.*?\)", "", p).strip()
            if p_sub and len(p_sub) >= 3 and p_sub not in terms:
                terms.append(p_sub)
            for w in re.split(r"[^a-zA-Z0-9]+", p):
                if len(w) >= 4 and w not in terms:
                    terms.append(w)
    else:
        for w in re.split(r"[^a-zA-Z0-9]+", clean):
            if len(w) >= 3 and w not in terms:
                terms.append(w)
        if clean not in terms:
            terms.append(clean)

    seen: set[str] = set()
    res: list[str] = []
    for term in terms:
        t_clean = term.strip()
        if t_clean and t_clean.lower() not in seen and len(t_clean) >= 2:
            seen.add(t_clean.lower())
            res.append(t_clean)
    return res


def score_rto_option(
    option_text: str, target: str, invalid_words: tuple[str, ...]
) -> int:
    """Score how well a dropdown suggestion matches the requested RTO location."""
    opt = option_text.lower().strip()
    tgt = str(target).lower().strip()
    if not opt or any(bad in opt for bad in invalid_words):
        return -1
    if opt == tgt:
        return 10000
    score = 0
    for code in re.findall(r"\b[a-z]{2}[-\s]?\d{1,2}\b", tgt):
        c_norm = code.replace("-", "").replace(" ", "")
        opt_norm = opt.replace("-", "").replace(" ", "")
        if code in opt or c_norm in opt_norm:
            score += 3000
    for part in (p.strip() for p in tgt.split("|") if p.strip()):
        if part in opt:
            score += 500
    for word in (w for w in re.split(r"[^a-z0-9]+", tgt) if len(w) >= 3):
        if word in opt:
            score += 100
    return score


def site_error_lines(page: Page) -> list[str]:
    """Return deduplicated business-rule error lines printed by the portal."""
    try:
        lines = page.evaluate(
            """() => {
                const band = document.getElementById('containerMain');
                const text = (document.body.innerText || '') + '\\n' +
                    (band && boxVisible(band) ? band.innerText || '' : '');
                function boxVisible(b) { return b.getClientRects().length > 0; }
                return text.split('\\n').map(l => l.trim())
                    .filter(l => /ErrorCode|Contact Corporate|Underwriter|policy\\s*start\\s*date.*(?:cannot|past|invalid)/i.test(l));
            }"""
        )
    except Exception:
        return []
    unique: list[str] = []
    for line in lines:
        key = re.split(r"ErrorCode", line, flags=re.IGNORECASE)[0].strip()
        if all(
            re.split(r"ErrorCode", seen, flags=re.IGNORECASE)[0].strip() != key
            for seen in unique
        ):
            unique.append(line)
    return unique[:5]


def select_customer_type_radio(page: Page, customer_type: str) -> bool:
    """Select the customer-type radio matching the DB value."""
    return bool(
        page.evaluate(
            """(requestedType) => {
                const normalize = value => String(value || '').toLowerCase()
                    .replace(/[^a-z0-9]+/g, ' ').trim();
                const requested = normalize(requestedType);
                const radios = Array.from(document.querySelectorAll('input[type="radio"]'))
                    .filter(r => /customer.?type|client.?type/i.test((r.id || '') + ' ' + (r.name || '')));
                for (const radio of radios) {
                    const label = radio.id ? document.querySelector(`label[for="${radio.id}"]`) : null;
                    const ownLabel = radio.closest('label');
                    const details = normalize([
                        radio.id, radio.name, radio.value,
                        label && label.innerText, ownLabel && ownLabel.innerText,
                    ].filter(Boolean).join(' '));
                    if (!requested || !details.includes(requested)) continue;
                    radio.checked = true;
                    radio.dispatchEvent(new Event('change', {bubbles: true}));
                    radio.dispatchEvent(new Event('click', {bubbles: true}));
                    if (window.jQuery) window.jQuery(radio).trigger('change').trigger('click');
                    return true;
                }
                return false;
            }""",
            customer_type,
        )
    )


def configure_cover_checkboxes(
    page: Page, logger: logging.Logger, cover_input: CoverDetailsInput
) -> list[dict]:
    """Set recognized cover checkboxes to the values loaded from the DB."""
    preferences = [
        {
            "field": spec.field_name,
            "value": getattr(cover_input, spec.field_name),
            "terms": list(spec.checkbox_terms),
            "exclude": list(spec.exclude_if_contains),
        }
        for spec in COVER_SPECS
    ]
    result = page.evaluate(
        """(preferences) => {
            const changes = [];
            const found = new Set();
            const normalize = value => String(value || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
            for (const cb of document.querySelectorAll('input[type="checkbox"]')) {
                const id = (cb.id || '').toLowerCase();
                const name = (cb.name || '').toLowerCase();
                if (id.includes('newvehicle') || id.includes('bhvehicle') || id.includes('isbh') ||
                    id.includes('permanent') || id.includes('pan') || name.includes('newvehicle')) continue;

                const labelElement = cb.id ? document.querySelector(`label[for="${cb.id}"]`) : null;
                const parent = cb.closest('td') || cb.closest('label') || cb.parentElement;
                const label = (labelElement && labelElement.innerText.trim()) ||
                    (parent && parent.innerText.trim()) || '';
                const normalizedLabel = normalize(label);
                const matches = preferences.filter(pref =>
                    pref.terms.some(term => normalizedLabel.includes(normalize(term))) &&
                    !(pref.exclude || []).some(ex => normalizedLabel.includes(normalize(ex)))
                );
                const bestScore = Math.max(0, ...matches.map(pref =>
                    Math.max(...pref.terms.map(term =>
                        normalizedLabel.includes(normalize(term)) ? normalize(term).length : 0
                    ))
                ));
                const bestMatches = matches.filter(pref =>
                    Math.max(...pref.terms.map(term =>
                        normalizedLabel.includes(normalize(term)) ? normalize(term).length : 0
                    )) === bestScore
                );
                if (bestMatches.length !== 1 || bestScore === 0) continue;

                const preference = bestMatches[0];
                found.add(preference.terms[0]);
                if (cb.checked !== preference.value) {
                    cb.click();
                    if (cb.checked !== preference.value) {
                        cb.checked = preference.value;
                        cb.dispatchEvent(new Event('input', { bubbles: true }));
                        cb.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    if (window.jQuery) window.jQuery(cb).prop('checked', preference.value).trigger('change');
                }
                changes.push({label, checked: cb.checked});
            }
            return {
                changes,
                missing: preferences.filter(pref => !found.has(pref.terms[0])).map(pref => pref.terms[0])
            };
        }""",
        preferences,
    )
    logger.info("DB cover checkbox values applied: %d", len(result.get("changes", [])))
    if result.get("missing"):
        logger.warning("DB cover values not found on page: %s", result["missing"])
    return result.get("changes", [])


def select_tppd_limit(
    page: Page, logger: logging.Logger, limit_value: str, portal: PortalConfig
) -> bool:
    """Select the TPPD Limit from the active DB row."""
    needle = str(limit_value).strip()
    logger.info("Setting TPPD Limit dropdown to '%s'...", needle)
    res = page.evaluate(
        """(val) => {
            const el = document.getElementById('ddlTPPDLimit') || document.querySelector('[id*="TPPDLimit"]');
            if (el && window.jQuery) {
                const kw = window.jQuery(el).data('kendoDropDownList');
                if (kw) {
                    const data = kw.dataSource ? kw.dataSource.data() : [];
                    for (let i = 0; i < data.length; i++) {
                        const item = data[i];
                        const text = String(item.text || item.Text || item || '').trim();
                        const value = String(item.value || item.Value || item || '').trim();
                        if (text === val || text.includes(val) || value === val || value.includes(val)) {
                            kw.select(i);
                            kw.trigger('change');
                            kw.trigger('select');
                            return { ok: true, method: 'kendo-api' };
                        }
                    }
                    kw.value(val);
                    kw.trigger('change');
                    return { ok: true, method: 'kendo-value' };
                }
            }
            if (el && el.tagName === 'SELECT') {
                const opt = Array.from(el.options).find(o =>
                    o.text.trim() === val || o.text.includes(val) || o.value.trim() === val || o.value.includes(val)
                );
                if (opt) {
                    el.value = opt.value;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    if (window.jQuery) window.jQuery(el).trigger('change');
                    return { ok: true, method: 'native-select' };
                }
            }
            return { ok: false };
        }""",
        needle,
    )
    if res.get("ok"):
        return True

    if kendo_pick(
        page,
        logger,
        "TPPD Limit",
        needle,
        "kendoDropDownList",
        ("ddltppdlimit", "tppdlimit", "tppd"),
        portal=portal,
        wait_ms=2500,
    ):
        return True

    if click_kendo_dropdown(
        page, logger, "TPPD Limit", needle, "ddltppdlimit", "tppdlimit", "tppd", portal=portal
    ):
        return True

    logger.warning("Cover Details: Could not select TPPD Limit '%s'.", needle)
    return False


def select_cpa_tenure(page: Page, logger: logging.Logger, tenure_value: str) -> bool:
    """Select CPA Tenure from the active DB row."""
    needle = str(tenure_value).strip()
    logger.info("Setting CPA Tenure dropdown to '%s'...", needle)
    res = page.evaluate(
        """(val) => {
            const el = document.getElementById('ddlCPATenure') || document.querySelector('[id*="CPATenure"], [id*="cpaTenure"]');
            if (el && window.jQuery) {
                const kw = window.jQuery(el).data('kendoDropDownList');
                if (kw) {
                    kw.value(val);
                    kw.trigger('change');
                    return { ok: true };
                }
            }
            if (el && el.tagName === 'SELECT') {
                const opt = Array.from(el.options).find(o => o.text.trim() === val || o.value.trim() === val);
                if (opt) {
                    el.value = opt.value;
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return { ok: true };
                }
            }
            return { ok: false };
        }""",
        needle,
    )
    return bool(res.get("ok"))


# ---------------------------------------------------------------------------
# Page Object
# ---------------------------------------------------------------------------


class VehicleDetailsPage(BasePage):
    """Page Object encapsulating Vehicle Details, Cover Details, and Quote Summary."""

    def __init__(
        self,
        page: Page,
        settings: Settings,
        logger: logging.Logger,
        portal_config: PortalConfig | None = None,
    ) -> None:
        super().__init__(page, settings, logger)
        self.portal = portal_config or PortalConfig.from_env()
        self.poll_interval_ms = int(getattr(settings, "poll_interval_ms", 400))
        self.ui_settle_ms = int(getattr(settings, "ui_settle_ms", 200))

    def is_form_page(self) -> bool:
        """Return True when the Vehicle Details form is loaded without error markers."""
        try:
            has_error = self.page.evaluate(
                """(errMarkers) => {
                    const text = (document.body ? document.body.innerText : '').slice(0, 500);
                    return errMarkers.some(m => text.includes(m));
                }""",
                list(self.portal.form_error_markers),
            )
            if has_error:
                return False
            return (
                self.page.locator(", ".join(self.portal.form_page_markers)).first.count() > 0
            )
        except Exception:
            return False

    def navigate_to_two_wheeler_form(self) -> bool:
        """Navigate to the Two-Wheeler Vehicle Details form via configured shortcut or menu."""
        if self.is_form_page():
            self.logger.info("Already on Vehicle Details form page.")
            return True
        base = self.settings.base_url.rstrip("/")
        shortcut = (getattr(self.settings, "vehicle_details_url", "") or "").strip()
        if shortcut:
            self.logger.info("Using VEHICLE_DETAILS_URL shortcut.")
            try:
                self.page.goto(
                    shortcut,
                    wait_until="domcontentloaded",
                    timeout=self.settings.navigation_timeout_ms,
                )
                self._wait_for_form_markers(timeout_ms=min(self.settings.timeout_ms, 3000))
                if self.is_form_page():
                    self.logger.info("Shortcut URL loaded the form page.")
                    return True
                self.logger.warning("Shortcut URL loaded but form not detected; continuing.")
            except Exception as exc:
                self.logger.debug("Shortcut URL failed: %s", exc)

        self.logger.info("Trying Motor navbar icon → Two Wheeler dropdown.")
        try:
            motor_link = self.page.locator(
                "a:has-text('Motor'), li:has-text('Motor') > a, "
                ".navbar a:has-text('Motor'), td:has-text('Motor') a, "
                "[title='Motor'], img[alt*='Motor']"
            ).first
            if motor_link.count() and motor_link.is_visible():
                motor_link.hover()
                tw = self.page.locator(
                    "a:has-text('Two Wheeler'), li:has-text('Two Wheeler') > a, "
                    ".dropdown-menu a:has-text('Two Wheeler'), ul a:has-text('Two Wheeler')"
                ).first
                tw.wait_for(state="visible", timeout=min(self.settings.timeout_ms, 2000))
                self.logger.info("Clicking 'Two Wheeler' from Motor dropdown.")
                tw.click()
                self.page.wait_for_load_state(
                    "domcontentloaded", timeout=self.settings.navigation_timeout_ms
                )
                self._wait_for_form_markers(timeout_ms=min(self.settings.timeout_ms, 4000))
                self.capture_screenshot("after-motor-menu-click")
                if self.is_form_page():
                    self.logger.info("Motor → Two Wheeler navigation succeeded. URL: %s", self.page.url)
                    self.logger.info(
                        "TIP: Set VEHICLE_DETAILS_URL=%s in .env to skip menu scanning.",
                        self.page.url,
                    )
                    return True
        except Exception as exc:
            self.logger.debug("Motor dropdown navigation failed: %s", exc)

        self.logger.info("Scanning dashboard for Two-Wheeler link.")
        try:
            links = self.page.evaluate(
                """() => Array.from(document.querySelectorAll('a'))
                    .map(a => ({text: a.innerText.trim(), href: a.href}))
                    .filter(a => a.href && (
                        a.text.toLowerCase().includes('two') ||
                        a.text.toLowerCase() === 'tw' ||
                        a.href.toLowerCase().includes('partialquote') ||
                        a.href.toLowerCase().includes('twpolicy')
                    ))"""
            )
            prioritized = sorted(
                links,
                key=lambda item: (
                    0
                    if ("two" in item.get("text", "").lower() or "tw" in item.get("text", "").lower())
                    else 1
                ),
            )
            for link in prioritized:
                href = link.get("href", "")
                if not href:
                    continue
                try:
                    self.page.goto(
                        href,
                        wait_until="domcontentloaded",
                        timeout=self.settings.navigation_timeout_ms,
                    )
                    self._wait_for_form_markers(timeout_ms=min(self.settings.timeout_ms, 2500))
                    if self.is_form_page():
                        self.logger.info("Dashboard scan found working TW link: %s", href)
                        return True
                except Exception:
                    continue
        except Exception as exc:
            self.logger.warning("Dashboard link scan failed: %s", exc)

        for rel_path in self.portal.fallback_tw_paths:
            url = rel_path if rel_path.startswith("http") else f"{base}{rel_path}"
            try:
                self.logger.info("Trying fallback TW URL: %s", url)
                self.page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.navigation_timeout_ms,
                )
                self._wait_for_form_markers(timeout_ms=min(self.settings.timeout_ms, 2500))
                if self.is_form_page():
                    return True
            except Exception:
                continue

        self.capture_screenshot("navigation-failed")
        self.logger.error("Could not reach the Vehicle Details form via any strategy.")
        return False

    def _wait_for_form_markers(self, timeout_ms: int) -> None:
        try:
            self.page.locator(", ".join(self.portal.form_page_markers)).first.wait_for(
                state="attached", timeout=timeout_ms
            )
        except PlaywrightTimeoutError:
            pass

    def _discover_inputs_if_enabled(self) -> None:
        if not getattr(self.settings, "debug_discover_inputs", False):
            return
        try:
            elements = self.page.evaluate(
                """() => Array.from(document.querySelectorAll('input, select, textarea, button')).map(el => ({
                    tag: el.tagName, id: el.id || '', name: el.name || '', type: el.type || '',
                    visible: el.offsetParent !== null
                }))"""
            )
            self.logger.info("Debug form elements discovered: %d total", len(elements))
        except Exception:
            pass

    def _model_details_loaded(self) -> bool:
        try:
            return bool(
                self.page.evaluate(
                    """({modelId, detailIds}) => {
                        const mm = (document.getElementById(modelId) || {}).value || '';
                        if (!mm.trim() || /no record|no data/i.test(mm)) return false;
                        return detailIds.some(id =>
                            Array.from(document.querySelectorAll('[id="' + id + '"]')).some(el => {
                                const v = (el.value || '').trim();
                                return v !== '' && v !== '0';
                            })
                        );
                    }""",
                    {
                        "modelId": self.portal.model_input_id,
                        "detailIds": list(self.portal.model_detail_ids),
                    },
                )
            )
        except Exception:
            return False

    def _zone_loaded(self) -> bool:
        try:
            return bool(
                self.page.evaluate(
                    """(zoneId) => {
                        const z = document.getElementById(zoneId) || document.querySelector('input[name*="Zone"]');
                        if (z && (z.value || '').trim()) return true;
                        return /Ex\\s*showroom/i.test(document.body.innerText || '');
                    }""",
                    self.portal.zone_input_id,
                )
            )
        except Exception:
            return False

    def _ensure_new_vehicle_subproduct(self) -> bool:
        self.logger.info("Checking Sub Product dropdown ...")
        keywords = list(self.portal.new_vehicle_subproduct_keywords)
        try:
            current_text = self.page.evaluate(
                """() => {
                    const kd = Array.from(document.querySelectorAll('.k-dropdown, select')).find(el =>
                        (el.innerText || el.value || '').toLowerCase().includes('two wheeler')
                    );
                    return kd ? (kd.innerText || kd.value || '').trim() : '';
                }"""
            )
            if any(k in current_text.lower() for k in keywords):
                self.logger.info("New-vehicle subproduct already active.")
                return True

            switched = False
            try:
                kd_widget = self.page.locator(
                    ".k-dropdown:has-text('Two Wheeler'), .k-dropdown:near(:text('Select Sub Product'))"
                ).first
                if kd_widget.count() and kd_widget.is_visible():
                    kd_widget.click()
                    opt_selectors = ", ".join(
                        f"ul[role='listbox'] li:has-text('{escape_selector_value(k)}'), "
                        f".k-animation-container li:has-text('{escape_selector_value(k)}'), "
                        f"li.k-item:has-text('{escape_selector_value(k)}')"
                        for k in keywords
                    )
                    opt_locator = self.page.locator(opt_selectors).first
                    opt_locator.wait_for(state="visible", timeout=2000)
                    opt_locator.click()
                    switched = True
            except Exception:
                pass

            if not switched:
                switched = self.page.evaluate(
                    """(keywords) => {
                        for (const s of document.querySelectorAll('select')) {
                            for (let i = 0; i < s.options.length; i++) {
                                const t = s.options[i].text.toLowerCase();
                                if (keywords.some(k => t.includes(k)) || (t.includes('new') && t.includes('package'))) {
                                    s.selectedIndex = i;
                                    s.dispatchEvent(new Event('change', { bubbles: true }));
                                    if (window.$) {
                                        $(s).trigger('change');
                                        const kw = $(s).data('kendoDropDownList');
                                        if (kw) { kw.select(i); kw.trigger('change'); }
                                    }
                                    return true;
                                }
                            }
                        }
                        return false;
                    }""",
                    keywords,
                )

            if switched:
                wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 10000))
                self._wait_for_form_markers(timeout_ms=min(self.settings.timeout_ms, 5000))
                self.capture_screenshot("after-subproduct-switch")
                return True
        except Exception as exc:
            self.logger.warning("Error ensuring new vehicle subproduct: %s", exc)
        return False

    def _select_business_type(self, business_type: str) -> bool:
        if not business_type:
            return False
        needle = business_type.strip().lower()
        mapped_value = self.portal.business_type_values.get(needle, "")
        try:
            if mapped_value:
                radio = self.page.locator(
                    f"input[name='objPolicy.BusinessTypeId'][value='{escape_selector_value(mapped_value)}']"
                ).first
                if radio.count():
                    radio.check(force=True)
                    self.logger.info("Selected business type '%s' via radio value.", business_type)
                    return True
            selected = self.page.evaluate(
                """(needle) => {
                    for (const radio of document.querySelectorAll("input[type='radio']")) {
                        const text = (
                            (radio.closest('label')?.innerText || '') + ' ' +
                            (radio.parentElement?.innerText || '') + ' ' +
                            (radio.labels ? Array.from(radio.labels).map(l => l.innerText).join(' ') : '')
                        ).toLowerCase();
                        if (text.includes(needle)) {
                            radio.checked = true;
                            radio.dispatchEvent(new Event('change', {bubbles: true}));
                            radio.dispatchEvent(new Event('click', {bubbles: true}));
                            if (window.jQuery) window.jQuery(radio).trigger('change').trigger('click');
                            return true;
                        }
                    }
                    return false;
                }""",
                needle,
            )
            if selected:
                self.logger.info("Selected business type '%s' via visible radio text.", business_type)
                return True
        except Exception as exc:
            self.logger.debug("Business type selection failed: %s", exc)
        return False

    def _pick_model(self, model: str) -> str | None:
        clean_target = clean_model_string(model)
        search_terms = get_model_search_terms(model)
        invalid = self.portal.invalid_option_words
        return kendo_pick_autocomplete(
            self.page,
            self.logger,
            label="model",
            target=clean_target,
            search_terms=search_terms,
            scorer=lambda opt, tgt: score_model_option(opt, tgt, invalid),
            input_id=self.portal.model_input_id,
            hidden_id=self.portal.model_hidden_id,
            fallback_input_selector="input[id*='MakeModel'], input[name*='Make_Model']",
            listbox_fallback_selector=".k-animation-container ul.k-list, [id*='MakeModel'] ul, .k-list-container ul",
            verify_fn_name="checkMakeModel",
            portal=self.portal,
            post_select_check=self._model_details_loaded,
            wait_ms=self.portal.ajax_wait_ms,
            poll_interval_ms=self.poll_interval_ms,
        )

    def _pick_rto(self, rto: str) -> str | None:
        search_terms = get_rto_search_terms(rto)
        invalid = self.portal.invalid_option_words
        return kendo_pick_autocomplete(
            self.page,
            self.logger,
            label="RTO",
            target=rto,
            search_terms=search_terms,
            scorer=lambda opt, tgt: score_rto_option(opt, tgt, invalid),
            input_id=self.portal.rto_input_id,
            hidden_id=self.portal.rto_hidden_id,
            fallback_input_selector="input[id*='RTOCity'], input[name*='Rto_State_City']",
            listbox_fallback_selector=".k-animation-container ul.k-list, [id*='RTOCity'] ul, .k-list-container ul, ul#RTOCityLocation_listbox",
            verify_fn_name="checkRTO",
            portal=self.portal,
            post_select_check=self._zone_loaded,
            wait_ms=self.portal.ajax_wait_ms,
            poll_interval_ms=self.poll_interval_ms,
        )

    def _select_vehicle_dropdown(self, label: str, value: str) -> bool:
        if not value:
            return False
        id_hints = self.portal.vehicle_dropdown_id_hints.get(label, (label,))
        row_hints = self.portal.vehicle_dropdown_row_hints.get(label, (label,))
        return safe_set_kendo_dropdown(
            self.page,
            self.logger,
            label,
            value,
            id_hints,
            row_hints,
            placeholders=self.portal.dropdown_placeholder_texts,
        )

    def _auto_idv(self, percent: float) -> str:
        try:
            text = self.page.evaluate(
                """() => {
                    const m = (document.body.innerText || '').match(/Ex\\s*showroom price[^\\n]*?([\\d,]+(?:\\.\\d+)?)\\s*$/im);
                    return m ? m[1] : '';
                }"""
            )
            price = float(text.replace(",", "")) if text else 0.0
        except Exception:
            price = 0.0
        if price <= 0:
            self.logger.warning("IDV auto: ex-showroom price not shown; leaving IDV blank.")
            return ""
        idv = str(int(round(price * percent / 100.0)))
        self.logger.info("IDV auto: %s%% of ex-showroom price = %s", percent, idv)
        return idv

    def verify_mandatory_fields(self, vehicle: VehicleFormInput) -> None:
        """Verify critical vehicle dropdowns and inputs before form submission."""

        def _retry_if_blank(field_label: str, listbox_hint: str, value: str, upper: bool = False) -> None:
            current = self.page.evaluate(
                """(hint) => {
                    const sp = document.querySelector('[aria-owns="' + hint + '"]');
                    if (!sp) return '';
                    const inp = sp.querySelector('.k-input, span.k-input');
                    return inp ? (inp.innerText || inp.textContent || '').trim() : '';
                }""",
                f"{listbox_hint}_listbox",
            )
            needle = value.strip().lower()
            if (
                current
                and current.lower() not in self.portal.dropdown_placeholder_texts
                and needle in current.lower()
            ):
                return
            v = value.upper() if upper else value
            self.logger.info("Re-selecting '%s' = '%s' (currently '%s')", field_label, v, current)
            if upper:
                try:
                    self.page.wait_for_function(
                        "(lid) => { const ul = document.getElementById(lid); return ul && ul.querySelectorAll('li.k-item').length > 1; }",
                        arg=f"{listbox_hint}_listbox",
                        timeout=min(self.settings.timeout_ms, 5000),
                    )
                except PlaywrightTimeoutError:
                    pass
            click_kendo_dropdown(
                self.page,
                self.logger,
                field_label,
                v,
                listbox_hint.lower(),
                portal=self.portal,
                poll_interval_ms=self.poll_interval_ms,
            )

        _retry_if_blank("manufacturing_year", "Manufacturing_YearVehicle", vehicle.manufacturing_year)
        _retry_if_blank(
            "manufacturing_month", "Manufacturing_MonthVehicle", vehicle.manufacturing_month, upper=True
        )
        _retry_if_blank("fuel_type", "TypeOfFuelVehicle", vehicle.fuel_type)

        checks = {
            "make_model_variant": (f"#{self.portal.model_input_id}", "input[name*='Make_Model']"),
            "rto_location": (f"#{self.portal.rto_input_id}", "input[name*='Rto_State_City']"),
            "policy_start_date": ("#PolicyStart_Date",),
            "purchase_date": ("#Date_PurchaseVehicle",),
        }
        missing: list[str] = []
        for field_name, selectors in checks.items():
            value = get_field_value(self.page, *selectors)
            expected = getattr(
                vehicle,
                field_name if field_name != "purchase_date" else "purchase_registration_date",
                "",
            )
            if expected and (not value or any(bad in value.lower() for bad in ("no record", "no data"))):
                missing.append(field_name)
        if missing:
            self.logger.warning("Vehicle fields still empty after fill attempt: %s", ", ".join(missing))
        else:
            self.logger.info("Mandatory vehicle fields verification completed.")

    def fill_vehicle_details(
        self, vehicle: VehicleFormInput, click_get_coverage_details: bool
    ) -> None:
        """Fill the Vehicle Details form and optionally trigger Get Coverage Details."""
        self.capture_screenshot("form-before-fill")
        self._discover_inputs_if_enabled()

        if vehicle.is_new_vehicle or vehicle.business_type.lower() == "new":
            if self._ensure_new_vehicle_subproduct():
                self._discover_inputs_if_enabled()

        self.logger.info("Setting business type to '%s'.", vehicle.business_type)
        if not self._select_business_type(vehicle.business_type):
            safe_val = escape_selector_value(vehicle.business_type)
            fill_field(
                self.page,
                self.logger,
                "business_type",
                vehicle.business_type,
                "input[name='objPolicy.BusinessTypeId'][value='2']",
                f"input[value='{safe_val}'][type='radio']",
                f"label:has-text('{safe_val}') input[type='radio']",
            )

        model_picked = None
        if vehicle.make_model_variant:
            model_picked = self._pick_model(vehicle.make_model_variant)
            if not model_picked:
                self.logger.warning("Make/Model not picked on first pass — retrying.")
                model_picked = self._pick_model(vehicle.make_model_variant)
            if not model_picked:
                raise RuntimeError("Could not select the make/model variant from the active DB row.")
            vehicle.make_model_variant = model_picked

        # Wait for Year listbox injected via AJAX after Make/Model selection
        try:
            self.page.wait_for_function(
                "(lid) => { const ul = document.getElementById(lid); return ul && ul.querySelectorAll('li.k-item').length > 1; }",
                arg=self.portal.year_listbox_id,
                timeout=self.portal.ajax_wait_ms,
            )
        except PlaywrightTimeoutError:
            self.logger.warning("Year listbox did not populate within timeout — continuing.")

        if vehicle.is_new_vehicle:
            try:
                nv_chk = self.page.locator("#IsNewVehicle, input[id*='IsNew'], input[id*='NewVehicle']").first
                if nv_chk.count() and nv_chk.is_visible():
                    nv_chk.check()
                    self.logger.info("Checked 'New Vehicle' checkbox.")
            except Exception as exc:
                self.logger.debug("Could not check New Vehicle: %s", exc)

        if not click_kendo_dropdown(
            self.page,
            self.logger,
            "fuel_type",
            vehicle.fuel_type,
            "typeoffuelvehicle",
            portal=self.portal,
            poll_interval_ms=self.poll_interval_ms,
        ):
            self._select_vehicle_dropdown("fuel_type", vehicle.fuel_type)

        # Registration Number
        reg = vehicle.registration_number.upper().replace("-", "").replace(" ", "")
        reg_boxes = self.page.locator(
            "input[id^='Registration_Number'], input[name*='FastlaneRegistration']"
        ).all()
        if len(reg_boxes) >= 2:
            m = re.match(r"^([A-Z]{2})(\d{1,2})([A-Z]{1,3})(\d{1,4})$", reg)
            if m:
                parts = list(m.groups())
            elif vehicle.is_new_vehicle:
                m2 = re.match(r"^([A-Z]{2})(\d{1,2})$", reg)
                parts = list(m2.groups()) + ["", ""] if m2 else [reg, "", "", ""]
            else:
                parts = [reg, "", "", ""]
            for box, part in zip(reg_boxes, parts):
                if part:
                    try:
                        box.fill(part)
                    except Exception:
                        pass
        elif reg:
            fill_field(
                self.page,
                self.logger,
                "registration_number",
                vehicle.registration_number,
                "input[id^='Registration_Number']",
                "input[id*='RegNo']",
                "input[name*='RegNo']",
                "input[placeholder*='Reg']",
            )

        # RTO Location
        rto_picked = self._pick_rto(vehicle.rto_location)
        if not rto_picked:
            self.logger.warning("RTO not picked on first pass — retrying.")
            rto_picked = self._pick_rto(vehicle.rto_location)
        if not rto_picked:
            raise RuntimeError("Could not select the RTO location from the active DB row.")
        vehicle.rto_location = rto_picked

        # Manufacturing Year -> AJAX Month reload
        year_selected = click_kendo_dropdown(
            self.page,
            self.logger,
            "manufacturing_year",
            vehicle.manufacturing_year,
            "manufacturing_yearvehicle",
            portal=self.portal,
            poll_interval_ms=self.poll_interval_ms,
        )
        if not year_selected:
            year_selected = self._select_vehicle_dropdown(
                "manufacturing_year", vehicle.manufacturing_year
            )

        if year_selected:
            try:
                self.page.wait_for_function(
                    """(lid) => {
                        const ul = document.getElementById(lid);
                        if (!ul) return false;
                        return Array.from(ul.querySelectorAll('li.k-item')).some(li => {
                            const t = (li.innerText || '').trim().toUpperCase();
                            return t && t !== 'SELECT MONTH';
                        });
                    }""",
                    arg=self.portal.month_listbox_id,
                    timeout=min(self.portal.ajax_wait_ms, 8000),
                )
            except PlaywrightTimeoutError:
                self.logger.warning("Month listbox options did not appear after year selection.")

        if not click_kendo_dropdown(
            self.page,
            self.logger,
            "manufacturing_month",
            vehicle.manufacturing_month.upper(),
            "manufacturing_monthvehicle",
            portal=self.portal,
            poll_interval_ms=self.poll_interval_ms,
        ):
            self._select_vehicle_dropdown("manufacturing_month", vehicle.manufacturing_month)

        fill_field(
            self.page,
            self.logger,
            "purchase_date",
            vehicle.purchase_registration_date,
            "#Date_PurchaseVehicle",
            "input[name*='PurchaseDate']",
            "input[id*='PurchaseDate']",
            "input[placeholder*='Purchase']",
        )
        fill_field(
            self.page,
            self.logger,
            "registration_date",
            vehicle.purchase_registration_date,
            "#Date_RegistrationVehicleQuote",
            "input[name*='RegistrationDate']",
            "input[id*='RegistrationDate']",
            "input[id*='RegDate']",
            "input[placeholder*='Registration']",
        )

        if not select_customer_type_radio(self.page, vehicle.customer_type):
            raise RuntimeError(f"Could not select DB customer_type '{vehicle.customer_type}'.")

        # IDV
        idv_range = None
        min_threshold = self.portal.min_valid_idv_threshold
        try:
            self.page.wait_for_function(
                """({selectors, threshold}) => {
                    for (const sel of selectors) {
                        const lbl = document.querySelector(sel);
                        const txt = lbl ? (lbl.innerText || lbl.textContent || '').trim() : '';
                        const m = txt.match(/\\(?\\s*(\\d+)\\s*-\\s*(\\d+)\\s*\\)?/);
                        if (m && parseInt(m[2], 10) > threshold) return true;
                    }
                    return false;
                }""",
                arg={"selectors": list(self.portal.idv_label_selectors), "threshold": min_threshold},
                timeout=min(self.settings.timeout_ms, 3500),
            )
        except PlaywrightTimeoutError:
            pass

        idv_range = self.page.evaluate(
            """(selectors) => {
                for (const sel of selectors) {
                    const lbl = document.querySelector(sel);
                    const txt = lbl ? (lbl.innerText || lbl.textContent || '').trim() : '';
                    const m = txt.match(/\\(?\\s*(\\d+)\\s*-\\s*(\\d+)\\s*\\)?/);
                    if (m) return { min: parseInt(m[1], 10), max: parseInt(m[2], 10), raw: txt };
                }
                return null;
            }""",
            list(self.portal.idv_label_selectors),
        )

        idv_value = vehicle.idv.strip()
        if idv_value.lower().startswith("auto:"):
            idv_value = self._auto_idv(float(idv_value.split(":", 1)[1]))
        if not idv_value:
            raise RuntimeError("The active DB row did not produce an IDV value.")

        if idv_range and idv_range.get("max", 0) > min_threshold:
            min_allowed, max_allowed = idv_range["min"], idv_range["max"]
            try:
                cur_idv = int(float(str(idv_value).replace(",", "")))
                if cur_idv < min_allowed:
                    self.logger.warning("Configured IDV %d below min %d; clamping.", cur_idv, min_allowed)
                    idv_value = str(min_allowed)
                elif cur_idv > max_allowed:
                    self.logger.warning("Configured IDV %d above max %d; clamping.", cur_idv, max_allowed)
                    idv_value = str(max_allowed)
            except (TypeError, ValueError) as exc:
                raise ValueError("The active DB row contains an invalid IDV value.") from exc

        fill_field(self.page, self.logger, "idv", idv_value, *self.portal.idv_input_selectors)
        log_site_messages(
            self.page,
            self.logger,
            "after filling IDV",
            watch_ms=min(self.portal.site_message_watch_ms, 900),
            poll_interval_ms=self.poll_interval_ms,
        )

        fill_field(
            self.page,
            self.logger,
            "policy_start_date",
            vehicle.policy_start_date,
            "#PolicyStart_Date",
            "input[id*='PolicyStart']",
            "input[name*='PolicyStart']",
            "input[placeholder*='Policy']",
        )

        if vehicle.data_discount_percent:
            fill_field(
                self.page,
                self.logger,
                "discount",
                str(vehicle.data_discount_percent),
                "#Detariff_Discount_Rate",
                "input[id*='Discount']",
                "input[name*='Discount']",
            )

        if not check_visible_radio(self.page, self.logger, "ncb", "NCBEligibility", vehicle.ncb_eligibility):
            safe_ncb = escape_selector_value(vehicle.ncb_eligibility)
            fill_field(
                self.page,
                self.logger,
                "ncb",
                vehicle.ncb_eligibility,
                f"input[name*='NCBEligibility'][value='{self.portal.ncb_default_radio_value}']",
                f"input[value='{safe_ncb}'][type='radio']",
                f"label:has-text('{safe_ncb}') input[type='radio']",
                "select[id*='NCB']",
            )

        if vehicle.is_new_vehicle or vehicle.business_type.lower() == "new":
            for locator_sel, msg in (
                (self.portal.prev_insurance_no_selectors, "Selected Previous Insurance = 'No'."),
                (self.portal.ownership_transfer_no_selectors, "Selected Vehicle Ownership Transfer = 'No'."),
            ):
                try:
                    el = self.page.locator(locator_sel).first
                    if el.count() and el.is_visible():
                        el.check(force=True)
                        self.logger.info(msg)
                except Exception:
                    pass

        self.capture_screenshot("form-after-fill")
        self.verify_mandatory_fields(vehicle)

        if vehicle.make_model_variant:
            for attempt in (1, 2):
                if self._model_details_loaded():
                    break
                self.logger.warning("Model details cleared — re-picking model (attempt %d).", attempt)
                picked_again = self._pick_model(vehicle.make_model_variant)
                if picked_again:
                    vehicle.make_model_variant = picked_again
                self.verify_mandatory_fields(vehicle)

        if not click_get_coverage_details:
            self.logger.info("Skipping Get Coverage Details per the active DB row.")
            return

        self._click_get_coverage_and_wait()

    def _click_get_coverage_and_wait(self) -> None:
        self.logger.info("Clicking 'Get Coverage Details' button.")
        excluded_id = self.portal.excluded_action_button_id
        btn_clicked = False

        for sel in self.portal.get_coverage_selectors:
            try:
                loc = self.page.locator(sel)
                for idx in range(loc.count()):
                    btn = loc.nth(idx)
                    if (btn.get_attribute("id") or "") == excluded_id:
                        continue
                    if btn.is_visible():
                        btn.scroll_into_view_if_needed()
                        btn.click(timeout=min(self.settings.timeout_ms, 5000))
                        btn_clicked = True
                        self.logger.info("Clicked coverage button via '%s'.", sel)
                        break
                if btn_clicked:
                    break
            except Exception:
                continue

        if not btn_clicked:
            js_res = self.page.evaluate(
                """(excludedId) => {
                    const candidates = Array.from(document.querySelectorAll(
                        'input[type="button"], input[type="submit"], input[value], button, a, div[role="button"]'
                    ));
                    for (const el of candidates) {
                        if (el.id === excludedId) continue;
                        const val = (el.value || el.innerText || el.textContent || '').trim();
                        if (/get\\s+coverage\\s+details/i.test(val) || (/coverage\\s+details/i.test(val) && !/edit\\s+covers/i.test(val))) {
                            el.scrollIntoView({ behavior: 'instant', block: 'center' });
                            if (typeof FetchIDV === 'function') {
                                try { FetchIDV(el, 'EditMode '); } catch(e) { el.click(); }
                            } else if (typeof el.onclick === 'function') {
                                try { el.onclick(); } catch(e) { el.click(); }
                            } else {
                                el.click();
                            }
                            return { ok: true };
                        }
                    }
                    const fetchBtn = document.getElementById('btnFetchIDV');
                    if (fetchBtn) {
                        fetchBtn.scrollIntoView({ behavior: 'instant', block: 'center' });
                        if (typeof FetchIDV === 'function') {
                            try { FetchIDV(fetchBtn, 'EditMode '); } catch(e) { fetchBtn.click(); }
                        } else {
                            fetchBtn.click();
                        }
                        return { ok: true };
                    }
                    return { ok: false };
                }""",
                excluded_id,
            )
            btn_clicked = bool(js_res and js_res.get("ok"))

        if not btn_clicked:
            self.logger.error("Could not find 'Get Coverage Details' button!")
            return

        log_site_messages(
            self.page,
            self.logger,
            "after Get Coverage Details",
            watch_ms=self.portal.site_message_watch_ms,
            poll_interval_ms=self.poll_interval_ms,
        )

        calc_button = self.page.locator(
            "input[value*='Calculate Premium'], button:has-text('Calculate Premium')"
        )
        total_steps = max(1, self.portal.coverage_load_timeout_ms // max(100, self.poll_interval_ms))
        retry_step = max(1, 6000 // max(100, self.poll_interval_ms))
        cover_ready = False

        for step_i in range(total_steps):
            if step_i % 4 == 0:
                errors = site_error_lines(self.page)
                if errors:
                    raise SiteRejectedQuote(
                        "The insurer rejected the vehicle details: " + " | ".join(errors)
                    )
            try:
                if any(calc_button.nth(i).is_visible() for i in range(calc_button.count())):
                    cover_ready = True
                    break
            except Exception:
                pass
            if step_i == retry_step and not cover_ready:
                self.logger.info("Cover Details still loading; re-triggering 'Get Coverage Details' once.")
                try:
                    self.page.evaluate(
                        """(excludedId) => {
                            const el = document.getElementById('btnFetchIDV') ||
                                Array.from(document.querySelectorAll('input, button, a')).find(b =>
                                    b.id !== excludedId && (b.value || b.innerText || '').toLowerCase().includes('coverage details')
                                );
                            if (el) {
                                if (typeof FetchIDV === 'function') {
                                    try { FetchIDV(el, 'EditMode '); } catch(e) { el.click(); }
                                } else {
                                    el.click();
                                }
                            }
                        }""",
                        excluded_id,
                    )
                except Exception:
                    pass
            self.page.wait_for_timeout(self.poll_interval_ms)

        if not cover_ready:
            errors = site_error_lines(self.page)
            if errors:
                raise SiteRejectedQuote(
                    "The insurer rejected the vehicle details: " + " | ".join(errors)
                )
            raise RuntimeError("Cover Details did not load: Calculate Premium unavailable.")

        self.logger.info("Cover Details section loaded.")
        for line in site_error_lines(self.page):
            self.logger.warning("Site reported in Cover Details: %s", line)
        self.capture_screenshot("after-get-coverage-details")

    def scrape_and_fill_cover_details(
        self,
        cover_input: CoverDetailsInput,
        *,
        get_coverage_details: bool,
        calculate_premium: bool,
    ) -> dict:
        """Scrape available cover checkboxes, apply DB choices, and calculate premium."""
        self.logger.info("--- Scraping & Filling Cover Details ---")
        expand_section(self.page, "Cover Details", self.logger)
        self.capture_screenshot("cover-details-section")

        scraped: dict = {
            "od_covers": [],
            "liability_covers": [],
            "addon_covers": [],
            "premium_values": {},
        }
        if not get_coverage_details:
            self.logger.info("Skipping cover scraping per the active DB row.")
            return scraped

        # Categorize all checkboxes in a single browser evaluation using COVER_SPECS
        category_rules = [
            {"category": spec.category, "keywords": list(spec.scrape_keywords)}
            for spec in COVER_SPECS
        ]
        try:
            od_section = self.page.locator("text=OD Package").first
            if od_section.count():
                checkboxes = self.page.evaluate(
                    """() => Array.from(document.querySelectorAll('input[type="checkbox"]')).map(cb => {
                        const parent = cb.closest('td') || cb.parentElement;
                        return {
                            id: cb.id || '',
                            label: parent ? parent.innerText.trim() : '',
                            checked: cb.checked
                        };
                    }).filter(item => item.id && item.label)"""
                )
                for item in checkboxes:
                    label_lower = item["label"].lower()
                    for rule in category_rules:
                        if any(kw in label_lower for kw in rule["keywords"]):
                            key = f"{rule['category']}_covers"
                            scraped[key].append(
                                {"name": item["label"], "id": item["id"], "checked": item["checked"]}
                            )
                            break
        except Exception as exc:
            self.logger.warning("Could not scrape cover options: %s", exc)

        configure_cover_checkboxes(self.page, self.logger, cover_input)

        if cover_input.tppd and not select_tppd_limit(
            self.page, self.logger, cover_input.tppd_limit, self.portal
        ):
            raise RuntimeError(
                f"Could not select DB-configured TPPD limit '{cover_input.tppd_limit}'."
            )
        if cover_input.pa_to_owner_driver and not select_cpa_tenure(
            self.page, self.logger, cover_input.cpa_tenure
        ):
            raise RuntimeError(
                f"Could not select DB-configured CPA tenure '{cover_input.cpa_tenure}'."
            )

        self.capture_screenshot("cover-details-configured")

        # Wait for the page to settle after checkbox changes — some checkboxes
        # on this portal trigger AJAX that briefly hides the Calculate Premium button.
        wait_for_network_quiet(
            self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 8000)
        )
        try:
            self.page.wait_for_function(
                """() => {
                    const candidates = Array.from(document.querySelectorAll(
                        'input[type="button"], input[type="submit"], input[value], button'
                    ));
                    return candidates.some(el => {
                        const val = (el.value || el.innerText || el.textContent || '').trim();
                        return /calculate\\s*(premium)?/i.test(val) && el.offsetParent !== null;
                    });
                }""",
                timeout=min(self.settings.timeout_ms, 6000),
            )
        except PlaywrightTimeoutError:
            self.logger.warning(
                "Calculate Premium button not visible after settle wait; will attempt click anyway."
            )

        # Scrape inline cover rates/values in one JS call
        inline_vals = self.page.evaluate(
            """() => {
                const out = {};
                const pick = (sel) => {
                    const el = document.querySelector(sel);
                    return el && el.offsetParent !== null ? (el.value || '').trim() : '';
                };
                const nilRate = pick("input[id*='NilDepreciationRate'], input[id*='nilDepRate'], input[name*='NilDepreciation']");
                if (nilRate) out.nil_depreciation_rate = nilRate;
                const tppd = pick("select[id*='TPPD'], select[id*='tppd'], select[name*='TPPD']");
                if (tppd) out.tppd_limit = tppd;
                const cpa = pick("select[id*='CPA'], select[id*='cpaTenure'], select[name*='CPATenure']");
                if (cpa) out.cpa_tenure = cpa;
                return out;
            }"""
        )
        scraped["premium_values"].update(inline_vals)

        if not calculate_premium:
            self.logger.info("Skipping Calculate Premium per the active DB row.")
            return scraped

        # Ensure Cover Details section wasn't collapsed by prior UI interactions
        try:
            calc_visible = self.page.evaluate(
                """() => Array.from(document.querySelectorAll(
                    'input[type="button"], input[type="submit"], input[value], button'
                )).some(el => /calculate\\s*(premium)?/i.test((el.value || el.innerText || '').trim()) && el.offsetParent !== null)"""
            )
            if not calc_visible:
                expand_section(self.page, "Cover Details", self.logger)
                self.page.wait_for_timeout(min(max(self.ui_settle_ms, 300), 1000))
        except Exception:
            pass

        calc_clicked = False
        for sel in self.portal.calculate_premium_selectors:
            try:
                btn = self.page.locator(sel).first
                if btn.count() and btn.is_visible():
                    btn.scroll_into_view_if_needed()
                    btn.click()
                    calc_clicked = True
                    self.logger.info("Clicked Calculate Premium via: %s", sel)
                    break
            except Exception:
                continue

        if not calc_clicked:
            # JS fallback — scroll and click any visible Calculate Premium button
            js_res = self.page.evaluate(
                """() => {
                    const candidates = Array.from(document.querySelectorAll(
                        'input[type="button"], input[type="submit"], input[value], button'
                    ));
                    for (const el of candidates) {
                        const val = (el.value || el.innerText || el.textContent || '').trim();
                        if (/calculate\\s*(premium)?/i.test(val) && el.offsetParent !== null) {
                            el.scrollIntoView({ behavior: 'instant', block: 'center' });
                            el.click();
                            return { ok: true, label: val };
                        }
                    }
                    return { ok: false };
                }"""
            )
            if js_res and js_res.get("ok"):
                calc_clicked = True
                self.logger.info(
                    "Clicked Calculate Premium via JS fallback (label=%s).",
                    js_res.get("label", ""),
                )

        if not calc_clicked:
            errors = site_error_lines(self.page)
            if errors:
                raise SiteRejectedQuote(
                    "The insurer rejected the cover configuration: " + " | ".join(errors)
                )
            raise RuntimeError(
                "The active DB row requires premium calculation, but Calculate Premium was unavailable."
            )

        wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000))
        try:
            self.page.wait_for_function(
                """() => {
                    const txt = document.body ? document.body.innerText : '';
                    return /Your Premium for the vehicle|Net Premium|Total Premium/i.test(txt);
                }""",
                timeout=min(self.settings.timeout_ms, 5000),
            )
        except PlaywrightTimeoutError:
            pass
        self.capture_screenshot("after-calculate-premium")

        premium_data = self.page.evaluate(
            """() => {
                const data = {};
                document.querySelectorAll('table tr').forEach(row => {
                    const cells = row.querySelectorAll('td');
                    if (cells.length >= 2) {
                        const label = cells[0].innerText.trim().replace(/:$/, '').trim();
                        const value = cells[cells.length - 1].innerText.trim();
                        if (label && value) data[label] = value;
                    }
                });
                document.querySelectorAll('span[id], label[id], input[id]').forEach(el => {
                    const id = el.id.toLowerCase();
                    const val = (el.innerText || el.value || '').trim();
                    if (val && ['premium', 'idv', 'od', 'tp', 'gst', 'total', 'net'].some(k => id.includes(k))) {
                        data[el.id] = val;
                    }
                });
                return data;
            }"""
        )
        scraped["premium_values"].update(premium_data)
        self.logger.info("Premium values scraped: %d entries", len(premium_data))

        try:
            view_btn = self.page.locator(
                "input[value*='View Premium Summary'], button:has-text('View Premium Summary'), #btnViewPremiumSummary"
            ).first
            if view_btn.count() and view_btn.is_visible():
                view_btn.click()
                modal = self.page.locator(".modal-body, .popup, [id*='Summary']").first
                try:
                    modal.wait_for(state="visible", timeout=min(self.settings.timeout_ms, 3000))
                except PlaywrightTimeoutError:
                    pass
                self.capture_screenshot("premium-summary-popup")
                summary_data = self.page.evaluate(
                    """() => {
                        const data = {};
                        const container = document.querySelector('.modal-body, .popup, [id*="Summary"]') || document;
                        container.querySelectorAll('table tr').forEach(row => {
                            const cells = row.querySelectorAll('td');
                            if (cells.length >= 2) {
                                const label = cells[0].innerText.trim().replace(/:$/, '').trim();
                                const value = cells[cells.length - 1].innerText.trim();
                                if (label && value) data[label] = value;
                            }
                        });
                        return data;
                    }"""
                )
                scraped["premium_values"].update(summary_data)
                close_btn = self.page.locator(
                    "button.close, .modal-footer button, button:has-text('Close'), button:has-text('OK'), .btn-close"
                ).first
                if close_btn.count() and close_btn.is_visible():
                    close_btn.click()
        except Exception:
            pass

        return scraped

    def scrape_premium_summary(
        self, vehicle: VehicleFormInput, cover_scraped: dict
    ) -> CoverageDetails:
        """Scrape all premium and vehicle summary values in minimal browser round-trips."""
        self.logger.info("--- Scraping Premium Summary ---")
        expand_section(self.page, "Premium Summary", self.logger)
        self.capture_screenshot("premium-summary")

        extra: dict = self.page.evaluate(
            """() => {
                const out = {};
                document.querySelectorAll('table tr').forEach(row => {
                    const cells = row.querySelectorAll('td');
                    if (cells.length >= 2) {
                        const label = cells[0].innerText.trim().replace(/:$/, '').trim();
                        const value = cells[cells.length - 1].innerText.trim();
                        if (label && value) out[label] = value;
                    }
                });
                return out;
            }"""
        )
        if cover_scraped.get("premium_values"):
            extra.update(cover_scraped["premium_values"])

        def lookup(*keys: str) -> str | None:
            for k in keys:
                if k in extra:
                    return extra[k]
                for ek, ev in extra.items():
                    if k.lower() in ek.lower():
                        return ev
            return None

        reg_val = self.page.evaluate(
            """() => {
                const vals = Array.from(document.querySelectorAll(
                    "input[id^='Registration_Number'], input[name*='FastlaneRegistration']"
                )).map(b => (b.value || '').trim()).filter(Boolean);
                return vals.join('-');
            }"""
        ) or vehicle.registration_number

        real_rto = (
            get_field_value(
                self.page,
                f"#{self.portal.rto_input_id}",
                "input[id*='RTO']",
                "input[name*='RTO']",
                "input[placeholder*='RTO']",
            )
            or vehicle.rto_location
        )
        real_model = (
            get_field_value(
                self.page,
                f"#{self.portal.model_input_id}",
                "input[name*='Make_Model']",
                "input[id*='MakeModel']",
            )
            or vehicle.make_model_variant
        )
        if real_model and any(bad in real_model.lower() for bad in self.portal.invalid_option_words):
            real_model = vehicle.make_model_variant

        real_fuel = (
            get_field_value(self.page, "#ddlFuelType", "select[id*='FuelType']", "select[name*='Fuel']")
            or vehicle.fuel_type
        )
        real_mfg_year = (
            get_field_value(self.page, "select[id*='MfgYear']", "select[id*='mfgYear']", "select[name*='MfgYear']")
            or vehicle.manufacturing_year
        )
        real_mfg_month = (
            get_field_value(self.page, "select[id*='MfgMonth']", "select[id*='mfgMonth']", "select[name*='MfgMonth']")
            or vehicle.manufacturing_month
        )
        real_policy_start = (
            get_field_value(
                self.page, "#PolicyStart_Date", "input[id*='PolicyStart']", "input[name*='PolicyStart']"
            )
            or vehicle.policy_start_date
        )

        body_text = self.page.evaluate("() => document.body ? document.body.innerText : ''")

        proposal_no = get_field_value(
            self.page,
            "#lblProposalNumber",
            "span[id*='ProposalNo']",
            "label[id*='ProposalNo']",
            "td:has-text('Proposal') + td",
            "span[id*='Proposal']",
        )
        if not proposal_no:
            m = re.search(r"Proposal\s*(?:Number|No)[\s:]*([A-Za-z0-9/-]+)", body_text, re.IGNORECASE)
            if m:
                proposal_no = m.group(1).strip()

        trace_id = get_field_value(
            self.page, "span[id*='TraceId']", "#lblTraceId", ".trace-id", "td:has-text('TRACE') + td"
        )
        if not trace_id:
            m = re.search(r"TRACE\s*ID\s*:\s*([A-Za-z0-9]+)", body_text)
            if m:
                trace_id = m.group(1).strip()

        ex_showroom = get_field_value(
            self.page,
            "span[id*='ExShowroom']",
            "label[id*='ExShowroom']",
            ".ex-showroom",
            "td:has-text('Ex showroom') + td",
            "a:has-text('Ex showroom')",
        )
        if not ex_showroom:
            m = re.search(r"Ex\s*showroom\s*price[^\d]*₹?\s*([0-9,]+)", body_text)
            if m:
                ex_showroom = m.group(1).replace(",", "").strip()

        scraped_idv = get_field_value(
            self.page, "#IDVVehicle", "input[id*='IDV']", "input[name*='IDV']", "span[id*='IDV']"
        ) or lookup("IDV", "Insured Declared Value", "IDV Value")
        scraped_cc = get_field_value(
            self.page, "#txtCC", "input[id*='CC']", "span[id*='CC']", "td:has-text('CC/Watt') + td", "input[id*='ccWatt']"
        )
        scraped_segment = get_field_value(
            self.page, "#txtVehicleSegment", "input[id*='Segment']", "span[id*='Segment']", "td:has-text('Vehicle Segment') + td"
        )
        scraped_zone = get_field_value(
            self.page, "#txtZone", "input[id*='Zone']", "span[id*='Zone']", "td:has-text('Zone') + td"
        )
        scraped_lcc = get_field_value(
            self.page, "#txtLCC", "input[id*='LCC']", "span[id*='LCC']", "td:has-text('LCC') + td"
        )
        scraped_seating = get_field_value(
            self.page, "#txtSeatingCapacity", "input[id*='SeatingCapacity']", "span[id*='Seating']", "td:has-text('Seating') + td"
        )

        result = CoverageDetails(
            registration_number=reg_val,
            rto_location=real_rto or vehicle.rto_location,
            manufacturing_year=real_mfg_year or vehicle.manufacturing_year,
            manufacturing_month=real_mfg_month or vehicle.manufacturing_month,
            policy_start_date=real_policy_start or vehicle.policy_start_date,
            fuel_type=real_fuel or vehicle.fuel_type,
            make_model_variant=real_model or vehicle.make_model_variant,
            vehicle_make_model=real_model or vehicle.make_model_variant,
            idv=scraped_idv,
            ex_showroom_price=ex_showroom,
            base_od_premium=lookup("Basic OD", "Own Damage", "OD Premium", "Basic OD Premium"),
            tp_premium=lookup("TP Premium", "Third Party", "TPRD", "TP"),
            net_premium=lookup("Net Premium", "Net OD", "Net"),
            gst=lookup("GST", "Service Tax", "Tax"),
            total_premium=lookup("Total Premium", "Total", "Grand Total", "Gross Premium"),
            own_damage_premium=lookup("Own Damage", "OD Premium"),
            third_party_premium=lookup("Third Party", "TP Premium"),
            proposal_number=proposal_no,
            trace_id=trace_id,
            cc_watt=scraped_cc,
            vehicle_segment=scraped_segment,
            zone=scraped_zone,
            seating_capacity=scraped_seating,
            lcc=scraped_lcc,
            od_covers=json.dumps(cover_scraped.get("od_covers", [])),
            liability_covers=json.dumps(cover_scraped.get("liability_covers", [])),
            addon_covers=json.dumps(cover_scraped.get("addon_covers", [])),
            raw_coverage_text="\n".join(f"{k}: {v}" for k, v in extra.items()),
            extra_fields=extra,
        )

        m_total = re.search(
            r"Your Premium for the vehicle is\s*:?\s*(?:₹|Rs\.?)?\s*([\d,]+(?:\.\d+)?)",
            body_text,
            re.IGNORECASE,
        )

        def exact(*keys: str) -> str | None:
            wanted = {k.lower() for k in keys}
            for ek, ev in extra.items():
                if ek.strip().lower() in wanted:
                    return ev
            return None

        if m_total:
            result.total_premium = m_total.group(1)
        else:
            result.total_premium = exact("Total Premium", "Gross Premium", "Final Premium")

        basic_liability = exact("Basic Liability", "Basic TP", "Basic Third Party")
        if basic_liability:
            result.tp_premium = basic_liability
            result.third_party_premium = basic_liability
        basic_od = exact("Basic OD")
        if basic_od:
            result.base_od_premium = basic_od
            result.own_damage_premium = basic_od
        tax = exact("IGST", "GST")
        if tax:
            result.gst = tax

        for premium_field in (
            "base_od_premium",
            "tp_premium",
            "net_premium",
            "gst",
            "total_premium",
            "own_damage_premium",
            "third_party_premium",
        ):
            cleaned = money_or_none(getattr(result, premium_field))
            setattr(result, premium_field, cleaned)

        self.logger.info(
            "Premium scraped | IDV=%s | OD=%s | TP=%s | Net=%s | GST=%s | Total=%s | Proposal=%s",
            result.idv,
            result.base_od_premium,
            result.tp_premium,
            result.net_premium,
            result.gst,
            result.total_premium,
            result.proposal_number,
        )
        return result
