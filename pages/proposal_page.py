"""Page Object for Proposal customer details, KYC validation, documents, and payment."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Callable

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from config.portal_config import PortalConfig
from config.settings import Settings
from db.cover_registry import resolve_upload_document_path
from pages.base_page import BasePage
from pages.kendo_helpers import (
    click_confirmation_modal,
    close_any_modal,
    escape_selector_value,
    expand_section,
    fill_field,
    kendo_pick,
    kendo_state,
    log_site_messages,
    managed_dialog_handler,
    select_kendo_dropdown,
    wait_for_loading_overlay,
    wait_for_network_quiet,
)
from pages.vehicle_details_page import (
    AddressInput,
    CoverDetailsInput,
    CustomerInput,
    VehicleFormInput,
    configure_cover_checkboxes,
    select_cpa_tenure,
    select_customer_type_radio,
    select_tppd_limit,
)
from utils.artifacts import mask_sensitive


class ProposalPage(BasePage):
    """Page Object for the Proposal entry, validation, document upload, and payment flow."""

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

    def _proposal_type(self, label: str, element_id: str, value: str) -> bool:
        """Type into a proposal text input by ID without logging sensitive personal data."""
        if not value:
            return False
        try:
            safe_id = escape_selector_value(element_id)
            boxes = self.page.locator(f"[id='{safe_id}']")
            target = next(
                (boxes.nth(i) for i in range(boxes.count()) if boxes.nth(i).is_visible()),
                None,
            )
            if target is None:
                js_ok = self.page.evaluate(
                    """({id, val}) => {
                        const el = document.getElementById(id) || document.querySelector(`input[name*="${id}"]`);
                        if (!el) return false;
                        el.removeAttribute('readonly');
                        el.removeAttribute('disabled');
                        el.value = val;
                        ['input', 'change', 'blur'].forEach(ev => el.dispatchEvent(new Event(ev, { bubbles: true })));
                        if (window.jQuery) window.jQuery(el).val(val).trigger('input').trigger('change').trigger('blur');
                        return true;
                    }""",
                    {"id": element_id, "val": str(value)},
                )
                if js_ok:
                    self.logger.info("Proposal: filled '%s' via JS fallback.", label)
                    return True
                self.logger.warning("Proposal: '%s' (#%s) not found on page.", label, element_id)
                return False

            try:
                target.fill(str(value), timeout=min(self.settings.timeout_ms, 2000))
                target.blur()
                self.logger.info("Proposal: filled '%s'.", label)
                return True
            except Exception:
                js_filled = self.page.evaluate(
                    """({id, val}) => {
                        const el = document.getElementById(id);
                        if (!el) return false;
                        el.removeAttribute('readonly');
                        el.removeAttribute('disabled');
                        el.value = val;
                        ['input', 'change', 'blur'].forEach(ev => el.dispatchEvent(new Event(ev, { bubbles: true })));
                        if (window.jQuery) window.jQuery(el).val(val).trigger('input').trigger('change').trigger('blur');
                        return true;
                    }""",
                    {"id": element_id, "val": str(value)},
                )
                if js_filled:
                    self.logger.info("Proposal: filled '%s' via unlocked JS fallback.", label)
                    return True
                return False
        except Exception as exc:
            self.logger.warning(
                "Proposal: could not fill '%s': %s", label, str(exc).splitlines()[0]
            )
            return False

    def _proposal_pick(self, label: str, hint: str, value: str) -> bool:
        if not value:
            return False
        state = kendo_state(self.page, hint)
        if str(state.get("text", "")).lower() == value.strip().lower():
            return True
        picked = kendo_pick(
            self.page,
            self.logger,
            label,
            value,
            "kendoDropDownList",
            (hint,),
            portal=self.portal,
            wait_ms=min(self.settings.timeout_ms, 6000),
            poll_interval_ms=self.poll_interval_ms,
            settle_ms=self.ui_settle_ms,
        )
        if picked:
            self.logger.info("Proposal: selected '%s' = '%s'.", label, picked)
            return True
        self.logger.warning(
            "Proposal: could not select '%s' = '%s'. Options: %s",
            label,
            value,
            list(state.get("options", []))[:12],  # type: ignore[arg-type]
        )
        return False

    def continue_to_proposal(self, log_dir: Path) -> bool:
        """Click 'Continue to Buy' and wait for the proposal page URL."""
        quote_url = self.page.url
        marker = self.portal.proposal_url_marker.lower()

        if marker in quote_url.lower():
            self.logger.info("Step 10: Already on proposal page; skipping Continue to Buy click.")
        else:
            button = self.page.locator(self.portal.continue_to_buy_selector)
            target = next(
                (button.nth(i) for i in range(button.count()) if button.nth(i).is_visible()),
                None,
            )
            if target is None:
                self.logger.warning("Step 10: 'Continue to Buy' button not visible. URL=%s", self.page.url)
                return False
            self.logger.info("Step 10: Clicking 'Continue to Buy'.")
            target.click()

            try:
                self.page.wait_for_url(
                    lambda url: url != quote_url and marker in url.lower(),
                    timeout=self.portal.proposal_navigation_timeout_ms,
                )
            except PlaywrightTimeoutError:
                self.logger.warning("Step 10: Proposal page did not open within timeout. URL=%s", self.page.url)
                log_site_messages(
                    self.page,
                    self.logger,
                    "after Continue to Buy",
                    watch_ms=900,
                    poll_interval_ms=self.poll_interval_ms,
                )
                return False

        wait_for_network_quiet(
            self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000)
        )
        self.logger.info("Step 10: Proposal page opened. URL=%s", self.page.url)
        self.capture_screenshot("proposal-page")

        if getattr(self.settings, "debug_dump_proposal_fields", False):
            self._dump_proposal_fields(log_dir)

        return True

    def _dump_proposal_fields(self, log_dir: Path) -> None:
        fields = self.page.evaluate(
            """() => {
                const $ = window.jQuery;
                const clean = t => (t || '').replace(/\\s+/g, ' ').trim().slice(0, 90);
                const shown = e => !!e && e.getClientRects().length > 0;
                const out = [];
                for (const el of document.querySelectorAll('input, select, textarea, button')) {
                    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
                    if (type === 'hidden') continue;
                    const role = el.getAttribute('data-role') || '';
                    let widget = null;
                    if ($ && role) {
                        const data = $(el).data() || {};
                        widget = Object.keys(data).filter(k => /^kendo/.test(k)).map(k => data[k])[0] || null;
                    }
                    const wrapper = widget && widget.wrapper ? widget.wrapper[0] : null;
                    out.push({
                        tag: el.tagName.toLowerCase(), type, id: el.id || '', name: el.getAttribute('name') || '',
                        role, visible: shown(wrapper || el),
                        readonly: el.readOnly || el.disabled || false,
                    });
                }
                return out;
            }"""
        )
        log_dir.mkdir(parents=True, exist_ok=True)
        out_file = log_dir / "proposal_form_fields.json"
        out_file.write_text(json.dumps({"url": self.page.url, "fields": fields}, indent=1), encoding="utf-8")
        self.logger.info("Debug: dumped %d proposal fields to %s", len(fields), out_file.name)

    def fill_customer_and_address(
        self, customer: CustomerInput, address: AddressInput
    ) -> list[str]:
        """Fill Customer Details and Communication/Permanent Address on the proposal page."""
        close_any_modal(self.page, self.logger, self.portal.popup_close_selectors)
        self.logger.info("--- Filling proposal: Customer Details ---")
        problems: list[str] = []
        mobile = address.mobile or customer.mobile
        email = address.email or customer.email

        if not customer.first_name or not customer.last_name:
            message = "Customer first_name and last_name are required in the active DB row."
            self.logger.error("Proposal: %s", message)
            return [message]

        if customer.dob:
            self._proposal_type("Date of Birth", "DPDateOfBirth", customer.dob)

        pan_value = customer.pan.strip().upper()
        if pan_value:
            self.logger.info("Proposal: entering PAN Number '%s'...", mask_sensitive(pan_value, visible_tail=2))
            self._proposal_type("PAN Number", "txtMaskedPanNumber", pan_value)
            self.page.evaluate(
                """() => {
                    const panInp = document.getElementById('txtMaskedPanNumber');
                    if (panInp) {
                        ['input', 'change', 'blur'].forEach(ev => panInp.dispatchEvent(new Event(ev, { bubbles: true })));
                    }
                }"""
            )
            verify_clicked = self.page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('a, button, input[type="button"], span'));
                    const target = els.find(el => ((el.innerText || el.value || '').trim().toLowerCase()).includes('verify pan'));
                    if (target) {
                        target.click();
                        return true;
                    }
                    return false;
                }"""
            )
            if verify_clicked:
                self.logger.info("Proposal: triggered PAN verification.")
                wait_for_network_quiet(self.page, timeout_ms=min(self.settings.timeout_ms, 6000))
                log_site_messages(
                    self.page,
                    self.logger,
                    "after Verify PAN",
                    watch_ms=self.portal.site_message_watch_ms,
                    poll_interval_ms=self.poll_interval_ms,
                )

        # Ensure Form No. 60 checkbox stays unchecked when PAN is used
        self.page.evaluate(
            """() => {
                const chkPan = document.getElementById('ISPANNotAvailable');
                if (chkPan && chkPan.checked) {
                    chkPan.checked = false;
                    chkPan.dispatchEvent(new Event('change', { bubbles: true }));
                }
            }"""
        )

        if mobile:
            self._proposal_type("Emergency Mobile No", "txtEmergencyMobileNumber", mobile)

        gender = (customer.gender or "").strip()
        if gender:
            salutation = (
                "Mrs." if customer.marital_status.strip().lower() == "married" else "Ms."
            ) if gender.lower() == "female" else "Mr."
            self._proposal_pick("Salutation", "ddlsalutation", salutation)

        desired_first = customer.first_name.strip().upper()
        desired_last = customer.last_name.strip().upper()

        self.page.evaluate(
            """({fn, ln}) => {
                for (const [id, val] of [['txtFirstName', fn], ['txtLastName', ln]]) {
                    const el = document.getElementById(id);
                    if (el) {
                        el.removeAttribute('readonly');
                        el.removeAttribute('disabled');
                        el.value = val;
                        ['input', 'change', 'blur'].forEach(ev => el.dispatchEvent(new Event(ev, { bubbles: true })));
                        if (window.jQuery) window.jQuery(el).val(val).trigger('input').trigger('change').trigger('blur');
                    }
                }
            }""",
            {"fn": desired_first, "ln": desired_last},
        )

        self._proposal_type("First Name", "txtFirstName", desired_first)
        self._proposal_type("Middle Name", "txtMiddleName", customer.middle_name)
        self._proposal_type("Last Name", "txtLastName", desired_last)

        if gender:
            self._proposal_pick("Gender", "ddlgender", gender)
        if customer.occupation:
            self._proposal_pick("Occupation", "ddloccupation", customer.occupation)
        if customer.marital_status:
            self._proposal_pick("Marital Status", "ddlmaritalstatus", customer.marital_status)
        if customer.nationality:
            self._proposal_pick("Nationality", "ddlnationality", customer.nationality)

        log_site_messages(
            self.page,
            self.logger,
            "after customer details",
            watch_ms=min(self.portal.site_message_watch_ms, 900),
            poll_interval_ms=self.poll_interval_ms,
        )

        self.logger.info("--- Filling proposal: Communication Address ---")
        self._proposal_type("Flat/Door No", "objAddressAddress1", address.flat)
        self._proposal_type("Premise/Building", "objAddressAddress2", address.building)
        self._proposal_type("Road/Street/Area", "objAddressAddress3", address.street)
        self._proposal_type("Nearest Landmark", "objAddressNearestLandmark", address.landmark)

        if address.pincode:
            picked = kendo_pick(
                self.page,
                self.logger,
                "Pincode Search",
                address.pincode,
                "kendoAutoComplete",
                ("objaddressaddrautocomplete",),
                portal=self.portal,
                first_if_no_match=False,
                wait_ms=min(self.settings.timeout_ms, 8000),
                poll_interval_ms=self.poll_interval_ms,
                settle_ms=self.ui_settle_ms,
            )
            if picked and "no record" not in picked.lower():
                self.logger.info("Proposal: pincode search picked '%s'.", picked)
                wait_for_network_quiet(self.page, timeout_ms=min(self.settings.timeout_ms, 6000))

        state_txt = str(kendo_state(self.page, "objaddressddlstate").get("text", ""))
        if not state_txt.lower().replace("select state", "").strip() and address.state:
            self._proposal_pick("State", "objaddressddlstate", address.state.upper())

        for label, hint, wanted in (
            ("District", "objaddressddldistrict", address.city),
            ("Town/City", "objaddressddlcity", address.city),
            ("Pincode", "objaddressddlarea", address.pincode),
        ):
            state = kendo_state(self.page, hint)
            current = str(state.get("text", ""))
            if current and not current.lower().startswith("select"):
                continue
            real = [
                opt
                for opt in state.get("options", [])  # type: ignore[attr-defined]
                if opt and not str(opt).lower().startswith("select")
            ]
            match = next((o for o in real if wanted and wanted.strip().lower() in o.lower()), None)
            if not match and wanted and len(wanted) >= 3:
                match = next((o for o in real if wanted[:3] in o), None)
            choice = match or (real[0] if real else None)
            if choice:
                self._proposal_pick(label, hint, choice)

        self._proposal_type("Mobile Number", "txtMobileNumber", mobile)
        self._proposal_type("Email", "txtEmailID", email)
        log_site_messages(
            self.page,
            self.logger,
            "after address/contact",
            watch_ms=min(self.portal.site_message_watch_ms, 900),
            poll_interval_ms=self.poll_interval_ms,
        )

        if address.same_as_comm:
            ticked = self.page.evaluate(
                """() => {
                    const chk = document.getElementById('chkIsPermanentAddrSame');
                    if (!chk) return false;
                    if (!chk.checked) chk.click();
                    if (!chk.checked) {
                        const lbl = document.querySelector('label[for="chkIsPermanentAddrSame"]') || chk.closest('label');
                        if (lbl) lbl.click();
                    }
                    if (!chk.checked) {
                        chk.checked = true;
                        chk.dispatchEvent(new Event('input', { bubbles: true }));
                        chk.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    return chk.checked;
                }"""
            )
            if ticked:
                self.logger.info("Proposal: ticked 'Permanent address same as communication'.")

            perm_needs_fill = self.page.evaluate(
                """() => {
                    const f1 = document.getElementById('ObjPermanentAddressAddress1');
                    const f2 = document.getElementById('ObjPermanentAddressAddress2');
                    const v1 = (f1 ? f1.value : '').trim();
                    const v2 = (f2 ? f2.value : '').trim();
                    return !v1 || v1.toLowerCase().includes('enter') || !v2 || v2.toLowerCase().includes('enter');
                }"""
            )
            if perm_needs_fill:
                self._proposal_type("Perm Flat/Door No", "ObjPermanentAddressAddress1", address.flat)
                self._proposal_type("Perm Premise/Building", "ObjPermanentAddressAddress2", address.building)
                if address.street:
                    self._proposal_type("Perm Road/Street/Area", "ObjPermanentAddressAddress3", address.street)
                if address.landmark:
                    self._proposal_type("Perm Nearest Landmark", "ObjPermanentAddressNearestLandmark", address.landmark)

                for p_label, p_hint, src_hint in (
                    ("Perm State", "objpermanentaddressddlstate", "objaddressddlstate"),
                    ("Perm District", "objpermanentaddressddldistrict", "objaddressddldistrict"),
                    ("Perm Town/City", "objpermanentaddressddlcity", "objaddressddlcity"),
                    ("Perm Pincode", "objpermanentaddressddlarea", "objaddressddlarea"),
                ):
                    val = str(kendo_state(self.page, src_hint).get("text", ""))
                    if val and not val.lower().startswith("select"):
                        self._proposal_pick(p_label, p_hint, val)
        else:
            if address.perm_flat:
                self._proposal_type("Perm Flat/Door No", "ObjPermanentAddressAddress1", address.perm_flat)
            if address.perm_building:
                self._proposal_type("Perm Premise/Building", "ObjPermanentAddressAddress2", address.perm_building)
            if address.perm_street:
                self._proposal_type("Perm Road/Street/Area", "ObjPermanentAddressAddress3", address.perm_street)
            if address.perm_landmark:
                self._proposal_type("Perm Nearest Landmark", "ObjPermanentAddressNearestLandmark", address.perm_landmark)
            if address.perm_state:
                self._proposal_pick("Perm State", "objpermanentaddressddlstate", address.perm_state.upper())
            if address.perm_city:
                self._proposal_pick("Perm District", "objpermanentaddressddldistrict", address.perm_city)
                self._proposal_pick("Perm Town/City", "objpermanentaddressddlcity", address.perm_city)
            if address.perm_pincode:
                self._proposal_pick("Perm Pincode", "objpermanentaddressddlarea", address.perm_pincode)

        for label, element_id in (
            ("First Name", "txtFirstName"),
            ("Last Name", "txtLastName"),
            ("Flat/Door No", "objAddressAddress1"),
            ("Premise/Building", "objAddressAddress2"),
            ("Mobile Number", "txtMobileNumber"),
            ("Email", "txtEmailID"),
        ):
            try:
                if not self.page.locator(f"[id='{element_id}']").first.input_value().strip():
                    problems.append(f"{label} is empty")
            except Exception:
                problems.append(f"{label} could not be checked")

        for label, hint in (
            ("Gender", "ddlgender"),
            ("State", "objaddressddlstate"),
            ("District", "objaddressddldistrict"),
            ("Town/City", "objaddressddlcity"),
            ("Pincode", "objaddressddlarea"),
        ):
            text = str(kendo_state(self.page, hint).get("text", ""))
            if not text or text.lower().startswith("select"):
                problems.append(f"{label} is not selected")

        self.capture_screenshot("proposal-customer-filled")
        if problems:
            self.logger.warning("Proposal: still needs attention: %s", "; ".join(problems))
        else:
            self.logger.info("Proposal: customer details and address filled.")
        return problems

    def validate_customer(
        self, *, fallback_dialog_handler: Callable | None = None
    ) -> list[str]:
        """Click 'Validate Customer', monitor network/DOM errors, and verify transition."""
        button = self.page.locator("#BtnSaveClientDetails")
        if not button.count() or not button.first.is_visible():
            self.logger.warning("Proposal: 'Validate Customer' button (#BtnSaveClientDetails) not visible.")
            return ["'Validate Customer' button is not visible on the page."]

        close_any_modal(self.page, self.logger, self.portal.popup_close_selectors)

        dialog_messages: list[str] = []
        network_errors: list[str] = []

        def _handle_dialog(dialog) -> None:
            dialog_messages.append(dialog.message)
            self.logger.warning("Proposal Dialog appeared: '%s'", dialog.message)
            try:
                dialog.accept()
            except Exception:
                pass

        def _handle_response(resp) -> None:
            try:
                url_lower = resp.url.lower()
                if any(k in url_lower for k in ("client", "customer", "save", "validate", "proposal", "kyc")):
                    if resp.status >= 400:
                        network_errors.append(f"Server error {resp.status} from {resp.url}")
                    elif "json" in resp.headers.get("content-type", "").lower():
                        data = resp.json()
                        if isinstance(data, dict) and (
                            data.get("success") is False or data.get("status") in ("error", "fail", False)
                        ):
                            network_errors.append(
                                f"Backend API error: {data.get('message') or data.get('error') or 'rejected'}"
                            )
            except Exception:
                pass

        self.page.on("response", _handle_response)
        try:
            with managed_dialog_handler(
                self.page, _handle_dialog, fallback_handler=fallback_dialog_handler
            ):
                button.first.scroll_into_view_if_needed()
                self.logger.info("Proposal: clicking 'Validate Customer'...")
                try:
                    button.first.click(timeout=min(self.settings.timeout_ms, 5000))
                except Exception:
                    self.page.evaluate("document.getElementById('BtnSaveClientDetails')?.click()")

                site_msgs = log_site_messages(
                    self.page,
                    self.logger,
                    "after Validate Customer",
                    watch_ms=min(self.settings.timeout_ms, 3000),
                    poll_interval_ms=self.poll_interval_ms,
                )
                wait_for_network_quiet(
                    self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 10000)
                )
                self.capture_screenshot("proposal-after-validate-customer")

                dom_errors = self.page.evaluate(
                    """() => {
                        const errs = [];
                        const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
                        const selectors = [
                            '#containerMain', '.validation-summary-errors', '.alert-danger',
                            '.field-validation-error', '[id*="Error"]', '[id*="error"]',
                            '.k-tooltip-validation', 'span[style*="color: red"]', 'span[style*="color:red"]',
                            'label[style*="color: red"]', 'label[style*="color:red"]'
                        ];
                        for (const sel of selectors) {
                            document.querySelectorAll(sel).forEach(el => {
                                if (el.getClientRects().length > 0) {
                                    const t = clean(el.innerText || el.textContent);
                                    if (t && !errs.includes(t) && !t.includes('Last Login Date') && t.length > 2) {
                                        errs.push(t);
                                    }
                                }
                            });
                        }
                        document.querySelectorAll('input.k-invalid, select.k-invalid, .input-validation-error, [aria-invalid="true"]').forEach(el => {
                            const id = el.id || el.name || '';
                            const lbl = document.querySelector('label[for="' + id + '"]')?.innerText || '';
                            const name = clean(lbl) || id;
                            if (name && !errs.some(e => e.includes(name))) {
                                errs.push(`Invalid/Incomplete field: ${name}`);
                            }
                        });
                        return errs;
                    }"""
                )

                reasons: list[str] = []
                for dm in dialog_messages:
                    reasons.append(f"Alert Dialog: {dm}")
                for sm in site_msgs:
                    if sm not in reasons:
                        reasons.append(f"Site Message: {sm}")
                for ne in network_errors:
                    if ne not in reasons:
                        reasons.append(ne)
                for de in dom_errors:
                    if not any(de in r for r in reasons):
                        reasons.append(f"Form Validation: {de}")

                if reasons:
                    for reason in reasons:
                        self.logger.error("Validate Customer issue -> %s", reason)
                    return reasons

                try:
                    self.page.wait_for_function(
                        """() => {
                            const clean = t => (t || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                            const els = Array.from(document.querySelectorAll('h3, h4, .panel-heading, .accordionHeader, legend, .modal-title, .k-window-title'));
                            if (els.some(el => el.getClientRects().length > 0 && clean(el.innerText).includes('kyc details'))) return true;
                            const kycInputs = Array.from(document.querySelectorAll('[id*="txtKYCClient_"]'))
                                .filter(el => el.id !== 'txtEKYCNumber' && el.getClientRects().length > 0);
                            if (kycInputs.length > 0) return true;
                            const btn = document.getElementById('BtnSaveClientDetails');
                            return Boolean(btn && (btn.disabled || !btn.offsetParent));
                        }""",
                        timeout=min(self.settings.navigation_timeout_ms, 15000),
                    )
                    self.capture_screenshot("proposal-kyc-details-step")
                    return []
                except PlaywrightTimeoutError:
                    msg = "Validate Customer clicked, but page did not advance to KYC Details."
                    self.logger.warning(msg)
                    return [msg]
        finally:
            try:
                self.page.remove_listener("response", _handle_response)
            except Exception:
                pass

    def _upload_document(
        self,
        document_type: str,
        document_path: str,
        *,
        fallback_dialog_handler: Callable | None = None,
    ) -> list[str]:
        document_file = resolve_upload_document_path(document_path, require_exists=True)
        self.logger.info("Proposal: uploading configured document (%s).", document_file.name)
        problems: list[str] = []

        expand_section(self.page, "Document Upload", self.logger)

        selected_doc = self.page.evaluate(
            """(pref) => {
                const ddl = document.getElementById('ddlDocType');
                if (!ddl) return null;
                const needle = (pref || '').toLowerCase().replace(/_/g, ' ').trim();
                const targetOpt = Array.from(ddl.options).find(o => {
                    const txt = (o.text || '').toLowerCase().replace(/_/g, ' ').trim();
                    const val = (o.value || '').toLowerCase().replace(/_/g, ' ').trim();
                    return txt === needle || val === needle;
                });
                if (!targetOpt) return null;
                ddl.selectedIndex = targetOpt.index;
                ddl.value = targetOpt.value;
                ddl.dispatchEvent(new Event('change', { bubbles: true }));
                if (window.jQuery && window.jQuery(ddl).data('kendoDropDownList')) {
                    const kw = window.jQuery(ddl).data('kendoDropDownList');
                    kw.select(targetOpt.index);
                    kw.trigger('change');
                }
                return targetOpt.text || targetOpt.value;
            }""",
            document_type,
        )
        if not selected_doc:
            problems.append("Proposal: #ddlDocType dropdown not found or option missing.")

        file_input = self.page.locator("#UploadedFile")
        if file_input.count():
            file_input.first.set_input_files(str(document_file))
            self.page.evaluate(
                "() => { const el = document.getElementById('UploadedFile'); if (el) el.dispatchEvent(new Event('change', { bubbles: true })); }"
            )
        else:
            problems.append("Proposal: #UploadedFile file input element not found.")

        def _upload_dialog(dialog) -> None:
            self.logger.info("Proposal Document Upload Dialog: '%s'", dialog.message)
            try:
                dialog.accept()
            except Exception:
                pass

        with managed_dialog_handler(
            self.page, _upload_dialog, fallback_handler=fallback_dialog_handler
        ):
            self.page.evaluate(
                """() => {
                    const btn = document.querySelector('button[onclick*="UploadSaveDocument"]') ||
                        Array.from(document.querySelectorAll('button, input[type="button"]')).find(
                            b => (b.innerText || b.value || '').trim() === 'Upload'
                        );
                    if (btn) {
                        if (typeof UploadSaveDocument === 'function') {
                            try { UploadSaveDocument(); } catch(e) { btn.click(); }
                        } else {
                            btn.click();
                        }
                    }
                }"""
            )
            wait_for_network_quiet(self.page, timeout_ms=min(self.settings.timeout_ms, 8000))
            wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000))
            self.capture_screenshot("proposal-document-uploaded")

        return problems

    def _visible_proposal_errors(self) -> list[str]:
        """Collect visible proposal validation banners/messages, excluding static form instructions."""
        try:
            raw = self.page.evaluate(
                """() => {
                    const errs = [];
                    const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
                    const selectors = [
                        '#containerMain', '.validation-summary-errors', '.alert-danger',
                        '.field-validation-error', '[id*="Error"]', '[id*="error"]',
                        '.k-tooltip-validation'
                    ];
                    for (const sel of selectors) {
                        document.querySelectorAll(sel).forEach(el => {
                            if (el.getClientRects().length > 0) {
                                if (el.classList && (el.classList.contains('alert-success') || el.classList.contains('k-notification-success'))) {
                                    return;
                                }
                                if (el.querySelector && el.querySelector('.alert-success, .k-notification-success, .fa-check-circle, .glyphicon-ok-sign') && !el.querySelector('.alert-danger, .k-notification-error')) {
                                    // Still verify text doesn't report an error below
                                }
                                const t = clean(el.innerText || el.textContent);
                                const isSuccessBanner =
                                    /proposal\\s+saved\\s+successfully|saved\\s+successfully|quote\\s+number\\s+is\\s*:/i.test(t) &&
                                    !/\\b(error|failed|invalid|exception|unable|cannot|required|please\\s+provide)\\b/i.test(t);
                                if (
                                    t &&
                                    t.length > 2 &&
                                    !t.includes('Last Login Date') &&
                                    !t.includes('All document type shown red') &&
                                    !isSuccessBanner &&
                                    !errs.includes(t)
                                ) {
                                    errs.push(t);
                                }
                            }
                        });
                    }
                    const bodyText = clean(document.body ? document.body.innerText : '');
                    if (/some error has occu?r?red/i.test(bodyText)) {
                        errs.push(bodyText.slice(0, 240));
                    }
                    return errs;
                }"""
            )
            filtered: list[str] = []
            for item in raw or []:
                text = str(item or "").strip()
                if not text:
                    continue
                lower = text.lower()
                if (
                    ("saved successfully" in lower or "quote number is:" in lower)
                    and not re.search(r"\b(error|failed|invalid|exception|unable|cannot|required|please\s+provide)\b", lower)
                ):
                    self.logger.info("Proposal portal notification: %s", text)
                    continue
                filtered.append(text)
            return filtered
        except Exception:
            return []

    def _fill_nominee_details(
        self, customer: CustomerInput, cover_input: CoverDetailsInput
    ) -> list[str]:
        """Open Nominee Details Declared (when PA to Owner Driver is active) and fill all fields."""
        problems: list[str] = []
        nom_name = customer.nominee_name.strip()
        nom_dob = customer.nominee_dob.strip()
        nom_age = customer.nominee_age.strip()
        nom_rel = customer.nominee_relation.strip()
        if not nom_name and not cover_input.pa_to_owner_driver:
            return problems

        # Click the innermost visible 'Nominee Details Declared' toggle if nominee input isn't visible
        self.page.evaluate(
            """() => {
                const inp = document.getElementById('txtPAOwnerCoverNomineeName');
                if (inp && inp.offsetParent !== null) return;
                const matches = Array.from(
                    document.querySelectorAll('a, span, label, h4, h5, button, i, td, th, div')
                ).filter(el => {
                    const t = (el.innerText || '').trim().toLowerCase();
                    return t.includes('nominee details declared') && t.length < 80 && el.getClientRects().length > 0;
                }).sort((a, b) => (a.innerText || '').trim().length - (b.innerText || '').trim().length);
                if (matches.length > 0) {
                    const target = matches[0];
                    try { target.scrollIntoView({ behavior: 'instant', block: 'center' }); } catch (e) {}
                    target.click();
                    const prev = target.previousElementSibling;
                    if (prev && prev.click) { try { prev.click(); } catch (e) {} }
                }
            }"""
        )
        try:
            self.page.locator("#txtPAOwnerCoverNomineeName").first.wait_for(
                state="visible", timeout=2500
            )
        except PlaywrightTimeoutError:
            # Fallback: explicitly unhide #DivCover24 if toggle used CSS/collapse classes
            self.page.evaluate(
                """() => {
                    const div24 = document.getElementById('DivCover24');
                    if (div24) {
                        div24.style.display = 'block';
                        div24.classList.remove('collapse');
                        div24.querySelectorAll('*').forEach(c => {
                            if (c.style && (c.style.display === 'none' || c.classList.contains('collapse'))) {
                                c.style.display = 'block';
                                c.classList.remove('collapse');
                            }
                        });
                    }
                }"""
            )

        for el_id, val in (
            ("txtPAOwnerCoverNomineeName", nom_name),
            ("Nominee_Date_Birth", nom_dob),
            ("txtNomineeAge", nom_age),
        ):
            if not val:
                continue
            loc = self.page.locator(f"#{el_id}").first
            if loc.count() and loc.is_visible():
                try:
                    loc.fill(val, timeout=2000)
                except Exception:
                    pass

        nom_filled = self.page.evaluate(
            """(data) => {
                const setVal = (id, val, fnName, extraArg) => {
                    const el = document.getElementById(id);
                    if (!el) return false;
                    if (val) {
                        el.removeAttribute('readonly');
                        el.removeAttribute('disabled');
                        el.value = val;
                        ['input', 'change', 'blur'].forEach(ev =>
                            el.dispatchEvent(new Event(ev, { bubbles: true }))
                        );
                        if (window.jQuery) {
                            window.jQuery(el).val(val).trigger('input').trigger('change').trigger('blur');
                        }
                        if (fnName && typeof window[fnName] === 'function') {
                            try {
                                extraArg !== undefined ? window[fnName](el, extraArg) : window[fnName](el);
                            } catch (e) {}
                        }
                    }
                    return !!(el.value || '').trim();
                };
                const okName = setVal('txtPAOwnerCoverNomineeName', data.name, 'ValidatePAName', 'Nominee Name');
                setVal('Nominee_Date_Birth', data.dob, 'CheckNomineeDOB', 'PATOOWNERDRIVER');
                setVal('txtNomineeAge', data.age);
                return okName;
            }""",
            {
                "name": nom_name,
                "dob": nom_dob,
                "age": nom_age,
            },
        )

        if nom_rel:
            self._proposal_pick(
                "Nominee Relationship",
                "nominee_relationshipownerdriver",
                nom_rel,
            )

        rel_selected = self.page.evaluate(
            """(targetRel) => {
                const readSelected = (el, ddl) => {
                    if (ddl && typeof ddl.text === 'function') {
                        const t = String(ddl.text() || '').trim();
                        if (t) return t;
                    }
                    if (el && el.tagName === 'SELECT' && el.selectedIndex >= 0 && el.options[el.selectedIndex]) {
                        return (el.options[el.selectedIndex].text || el.options[el.selectedIndex].value || '').trim();
                    }
                    const span = document.querySelector('[aria-owns="Nominee_RelationshipOwnerDriver_listbox"] .k-input');
                    if (span) return (span.innerText || span.textContent || '').trim();
                    return el ? String(el.value || '').trim() : '';
                };

                const relEl = document.getElementById('Nominee_RelationshipOwnerDriver');
                let selectedText = '';
                if (relEl && targetRel) {
                    const needle = targetRel.trim().toLowerCase();
                    const ddl = (window.jQuery && window.jQuery(relEl).data('kendoDropDownList')) || null;
                    selectedText = readSelected(relEl, ddl);

                    if (selectedText.toLowerCase() !== needle) {
                        let matched = false;
                        if (relEl.tagName === 'SELECT') {
                            const opt = Array.from(relEl.options).find(
                                o => (o.text || '').trim().toLowerCase() === needle || (o.value || '').trim().toLowerCase() === needle
                            );
                            if (opt) {
                                relEl.selectedIndex = opt.index;
                                relEl.value = opt.value;
                                matched = true;
                            }
                        }
                        if (ddl) {
                            try {
                                const ds = ddl.dataSource ? ddl.dataSource.data() : [];
                                for (let i = 0; i < ds.length; i++) {
                                    const item = ds[i];
                                    const vals = (item && typeof item === 'object')
                                        ? Object.values(item).map(x => String(x || '').trim().toLowerCase())
                                        : [String(item || '').trim().toLowerCase()];
                                    if (vals.includes(needle)) {
                                        ddl.select(i);
                                        ddl.trigger('change');
                                        matched = true;
                                        break;
                                    }
                                }
                            } catch (e) {}
                        }
                        if (!matched) {
                            const li = Array.from(
                                document.querySelectorAll('#Nominee_RelationshipOwnerDriver_listbox li, .k-animation-container li')
                            ).find(el => (el.innerText || el.textContent || '').trim().toLowerCase() === needle);
                            if (li) {
                                li.click();
                                matched = true;
                            }
                        }
                        if (matched) {
                            relEl.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                        selectedText = readSelected(relEl, ddl);
                    }
                    if (typeof OnchangeofRelatioship === 'function') {
                        try { OnchangeofRelatioship(); } catch (e) {}
                    }
                }

                // Click modal/section save button only if scoped inside #DivCover24 or a Nominee modal
                const div24 = document.getElementById('DivCover24');
                if (div24) {
                    const innerBtn = Array.from(div24.querySelectorAll('button, input[type="button"]'))
                        .find(b => b.offsetParent !== null && /^(save|ok|submit|apply)$/i.test((b.value || b.innerText || '').trim()));
                    if (innerBtn) {
                        try { innerBtn.click(); } catch (e) {}
                    }
                }
                return selectedText;
            }""",
            nom_rel,
        )
        if nom_rel and isinstance(rel_selected, str) and rel_selected and rel_selected.strip().lower() != nom_rel.strip().lower():
            self.logger.warning(
                "Proposal: Nominee relation requested '%s', portal shows '%s'.",
                nom_rel,
                rel_selected,
            )
        if nom_filled:
            self.logger.info(
                "Proposal: filled Nominee details (Name=%s, Relation=%s).",
                mask_sensitive(nom_name, visible_tail=2),
                rel_selected if isinstance(rel_selected, str) and rel_selected else nom_rel,
            )
        elif cover_input.pa_to_owner_driver:
            problems.append("Proposal: could not populate Nominee Name (#txtPAOwnerCoverNomineeName).")
        return problems

    def fill_proposal_vehicle_and_complete(
        self,
        vehicle: VehicleFormInput,
        customer: CustomerInput,
        address: AddressInput,
        cover_input: CoverDetailsInput,
        db_row: dict,
        *,
        fallback_dialog_handler: Callable | None = None,
    ) -> list[str]:
        """Complete proposal Vehicle Details, Cover choices, Nominee, Document Upload, Save & Payment."""
        problems: list[str] = []
        expand_section(self.page, "Vehicle Details", self.logger)

        engine_val = vehicle.engine_number.strip()
        chassis_val = vehicle.chassis_number.strip()
        for field_label, el_id, fn_name, val in (
            ("Engine Number", "EngineNumberVehicle", "ValidateEngineNumber", engine_val),
            ("Chassis Number", "ChasisNumberVehicle", "ValidateChasissNumber", chassis_val),
        ):
            if not val:
                continue
            self.page.evaluate(
                """({id, val, fnName}) => {
                    const el = document.getElementById(id);
                    if (el) {
                        el.value = val;
                        ['input', 'change', 'blur'].forEach(ev => el.dispatchEvent(new Event(ev, { bubbles: true })));
                        if (fnName && typeof window[fnName] === 'function') {
                            try { window[fnName](); } catch (e) {}
                        }
                    }
                }""",
                {"id": el_id, "val": val, "fnName": fn_name},
            )
            loc = self.page.locator(f"#{el_id}")
            if loc.count():
                try:
                    loc.first.fill(val, timeout=2000)
                except Exception:
                    pass
                self.logger.info(
                    "Proposal: filled %s (%s).", field_label, mask_sensitive(val, visible_tail=4)
                )
            else:
                problems.append(f"Proposal: #{el_id} element not found on page.")

        self.capture_screenshot("proposal-vehicle-details-filled")

        if bool(db_row.get("click_get_coverage_details")):
            clicked = self.page.evaluate(
                """(excludedId) => {
                    const btn = document.getElementById('btnFetchIDV') ||
                        document.querySelector('input[value="Get Coverage Details"]') ||
                        Array.from(document.querySelectorAll('input[type="button"], button')).find(
                            b => b.id !== excludedId && (b.value || b.innerText || '').includes('Coverage Details')
                        );
                    if (btn) {
                        if (typeof FetchIDV === 'function') {
                            try { FetchIDV(btn, 'EditMode '); } catch(e) { btn.click(); }
                        } else {
                            btn.click();
                        }
                        return true;
                    }
                    return false;
                }""",
                self.portal.excluded_action_button_id,
            )
            if clicked:
                wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 12000))
                wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000))
                self.capture_screenshot("proposal-after-get-coverage-details")

        # Upload documents BEFORE finalizing Cover Details / Nominee so AJAX upload postbacks
        # cannot reset Cover Details checkboxes or Nominee fields.
        if bool(db_row.get("upload_document")):
            try:
                problems.extend(
                    self._upload_document(
                        str(db_row["upload_doc_type"]),
                        str(db_row["upload_doc_path"]),
                        fallback_dialog_handler=fallback_dialog_handler,
                    )
                )
            except Exception as exc:
                problems.append(f"Proposal: Document Upload error: {exc}")

        # Ensure Cover Details section is expanded and settled before applying DB cover choices
        expand_section(self.page, "Cover Details", self.logger)
        wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.timeout_ms, 8000))
        try:
            self.page.locator("input[id*='Cover'], #btnCalculate, input[value='Calculate Premium']").first.wait_for(
                state="visible", timeout=min(self.settings.timeout_ms, 5000)
            )
        except PlaywrightTimeoutError:
            pass

        try:
            configure_cover_checkboxes(self.page, self.logger, cover_input)
            if cover_input.tppd:
                select_tppd_limit(self.page, self.logger, cover_input.tppd_limit, self.portal)
            if cover_input.pa_to_owner_driver:
                select_cpa_tenure(self.page, self.logger, cover_input.cpa_tenure)
        except Exception as exc:
            self.logger.debug("Proposal cover re-verification notice: %s", exc)

        if cover_input.nil_depreciation:
            selected = self.page.evaluate(
                """(firstTime) => {
                    const wanted = firstTime ? ['true', 'yes', '1'] : ['false', 'no', '0'];
                    const target = Array.from(document.querySelectorAll('input[type="radio"]')).find(r => {
                        const name = (r.name || '').toLowerCase();
                        const value = (r.value || '').toLowerCase();
                        const id = (r.id || '').toLowerCase();
                        return name.includes('isnilrateapplyingfirsttime') &&
                            (wanted.includes(value) || id.includes(firstTime ? 'yes' : 'no'));
                    });
                    if (!target) return false;
                    target.checked = true;
                    target.dispatchEvent(new Event('change', {bubbles: true}));
                    target.dispatchEvent(new Event('click', {bubbles: true}));
                    if (window.jQuery) window.jQuery(target).trigger('change').trigger('click');
                    return true;
                }""",
                cover_input.nil_depreciation_first_time,
            )
            if not selected:
                raise RuntimeError("Could not select DB-configured Nil Depreciation first-time option.")

        problems.extend(self._fill_nominee_details(customer, cover_input))

        if address.same_as_comm:
            self.page.evaluate(
                """() => {
                    const chk = document.getElementById('IsRegistrationAddresssame');
                    if (chk) {
                        if (!chk.checked) chk.click();
                        if (!chk.checked) {
                            chk.checked = true;
                            chk.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                        if (typeof showCommAddress === 'function') { try { showCommAddress(); } catch (e) {} }
                    }
                    const copyVal = (srcId, dstId) => {
                        const src = document.getElementById(srcId);
                        const dst = document.getElementById(dstId);
                        if (src && dst && !dst.value) {
                            dst.value = src.value;
                            dst.dispatchEvent(new Event('input', { bubbles: true }));
                            dst.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                    };
                    for (const prefix of ['objRegistrationAddress', 'objInspectionAddress']) {
                        copyVal('objAddressAddress1', prefix + 'Address1');
                        copyVal('objAddressAddress2', prefix + 'Address2');
                        copyVal('objAddressddlState', prefix + 'ddlState');
                        copyVal('objAddressddlDistrict', prefix + 'ddlDistrict');
                        copyVal('objAddressddlCity', prefix + 'ddlCity');
                        copyVal('objAddressddlArea', prefix + 'ddlArea');
                    }
                }"""
            )

        if bool(db_row.get("click_calculate_premium")):
            def _calc_dialog(dialog) -> None:
                self.logger.info("Proposal dialog accepted: '%s'", dialog.message)
                try:
                    dialog.accept()
                except Exception:
                    pass

            with managed_dialog_handler(
                self.page, _calc_dialog, fallback_handler=fallback_dialog_handler
            ):
                calc_btn = self.page.locator("#btnCalculate, input[value='Calculate Premium']")
                if calc_btn.count():
                    try:
                        calc_btn.first.scroll_into_view_if_needed(timeout=2000)
                    except Exception:
                        pass
                    self.page.evaluate(
                        """() => {
                            const btn = document.getElementById('btnCalculate') || document.querySelector('input[value="Calculate Premium"]');
                            if (btn) {
                                if (typeof ButtonCalculate === 'function') { try { ButtonCalculate(); } catch(e) { btn.click(); } }
                                else { btn.click(); }
                            }
                        }"""
                    )
                    wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 12000))
                    wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000))
                    try:
                        self.page.wait_for_function(
                            """() => {
                                const bodyText = (document.body && document.body.innerText) || '';
                                const hasSummary = /Motor Premium Summary|Total Premium|Net Premium/i.test(bodyText);
                                const isVis = el => !!(el && el.offsetParent !== null && !el.disabled && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                                const saveBtn = document.getElementById('btnSave') || document.querySelector('input[value="Save"]');
                                const payBtn = document.getElementById('BtnmakeLive') || document.querySelector('input[value="Make Payment"]');
                                const errEl = Array.from(document.querySelectorAll('.validation-summary-errors, .alert-danger, .field-validation-error, #containerMain')).find(
                                    el => el.getClientRects().length > 0 && (el.innerText || '').trim().length > 2 && !(el.innerText || '').includes('Last Login Date')
                                );
                                return hasSummary || isVis(saveBtn) || isVis(payBtn) || !!errEl;
                            }""",
                            timeout=min(self.settings.navigation_timeout_ms, 8000),
                        )
                    except PlaywrightTimeoutError:
                        pass
                    self.capture_screenshot("proposal-final-calculated-premium")

                    calc_errors = self._visible_proposal_errors()
                    if calc_errors:
                        msg = "Proposal Calculate Premium validation error: " + " | ".join(calc_errors)
                        self.logger.error(msg)
                        raise RuntimeError(msg)

                if bool(db_row.get("save_proposal")):
                    try:
                        self.page.wait_for_function(
                            """() => {
                                const isVis = el => !!(el && el.offsetParent !== null && !el.disabled && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                                const btn = document.getElementById('btnSave') ||
                                    document.querySelector('input[value="Save"]') ||
                                    document.querySelector('input[name="btnsave"]') ||
                                    Array.from(document.querySelectorAll('input[type="button"], button')).find(
                                        b => (b.value || b.innerText || '').trim().toLowerCase() === 'save'
                                    );
                                return isVis(btn);
                            }""",
                            timeout=min(self.settings.timeout_ms, 6000),
                        )
                    except PlaywrightTimeoutError:
                        pass

                    save_res = self.page.evaluate(
                        """() => {
                            const isVis = el => !!(el && el.offsetParent !== null && !el.disabled && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                            const btn = document.getElementById('btnSave') ||
                                document.querySelector('input[value="Save"]') ||
                                document.querySelector('input[name="btnsave"]') ||
                                Array.from(document.querySelectorAll('input[type="button"], button')).find(
                                    b => (b.value || b.innerText || '').trim().toLowerCase() === 'save'
                                );
                            if (isVis(btn)) {
                                try { btn.scrollIntoView(); } catch(e) {}
                                if (typeof SaveInformation === 'function') { try { SaveInformation(); } catch(e) { btn.click(); } }
                                else { btn.click(); }
                                return { clicked: true, id: btn.id || btn.value || 'save' };
                            }
                            return { clicked: false, present: !!btn, reason: btn ? 'hidden_or_disabled' : 'missing' };
                        }"""
                    )
                    saved_ok = bool(save_res.get("clicked")) if isinstance(save_res, dict) else bool(save_res)
                    if not saved_ok:
                        self.logger.warning("Proposal Save button not visible/enabled (%s); skipping Save click.", save_res)
                    if saved_ok:
                        wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 12000))
                        wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000))
                        try:
                            self.page.wait_for_function(
                                """(targets) => {
                                    const wanted = new Set(targets.map(t => t.toLowerCase()));
                                    return Array.from(document.querySelectorAll(
                                        '.k-window button, .modal button, div[role="dialog"] button, .bootbox button, .swal-button'
                                    )).some(b => b.getClientRects().length > 0 && wanted.has((b.innerText || b.value || '').trim().toLowerCase()));
                                }""",
                                arg=list(self.portal.confirm_button_texts),
                                timeout=min(self.settings.timeout_ms, 3000),
                            )
                        except PlaywrightTimeoutError:
                            pass
                        click_confirmation_modal(self.page, self.portal.confirm_button_texts)
                        wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 8000))
                        wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.timeout_ms, 10000))
                        try:
                            self.page.wait_for_function(
                                """() => {
                                    const isVis = el => !!(el && el.offsetParent !== null && !el.disabled && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                                    const payBtn = document.getElementById('BtnmakeLive') ||
                                        document.querySelector('input[value="Make Payment"]') ||
                                        Array.from(document.querySelectorAll('button, input[type="button"]')).find(
                                            b => (b.value || b.innerText || '').includes('Make Payment')
                                        );
                                    return isVis(payBtn);
                                }""",
                                timeout=min(self.settings.timeout_ms, 6000),
                            )
                        except PlaywrightTimeoutError:
                            pass
                        self.capture_screenshot("proposal-after-save")

                        save_errors = self._visible_proposal_errors()
                        if save_errors:
                            msg = "Proposal Save validation error: " + " | ".join(save_errors)
                            self.logger.error(msg)
                            raise RuntimeError(msg)

                if bool(db_row.get("proceed_to_payment")):
                    expand_section(self.page, "Premium Summary and Payment", self.logger)
                    try:
                        self.page.wait_for_function(
                            """() => {
                                const isVis = el => !!(el && el.offsetParent !== null && !el.disabled && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                                const btn = document.getElementById('BtnmakeLive') ||
                                    document.querySelector('input[value="Make Payment"]') ||
                                    Array.from(document.querySelectorAll('button, input[type="button"]')).find(
                                        b => (b.value || b.innerText || '').includes('Make Payment')
                                    );
                                return isVis(btn);
                            }""",
                            timeout=min(self.settings.timeout_ms, 5000),
                        )
                    except PlaywrightTimeoutError:
                        pass

                    pay_res = self.page.evaluate(
                        """() => {
                            const isVis = el => !!(el && el.offsetParent !== null && !el.disabled && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden');
                            const btn = document.getElementById('BtnmakeLive') ||
                                document.querySelector('input[value="Make Payment"]') ||
                                Array.from(document.querySelectorAll('button, input[type="button"]')).find(
                                    b => (b.value || b.innerText || '').includes('Make Payment')
                                );
                            if (isVis(btn)) {
                                try { btn.scrollIntoView(); } catch(e) {}
                                btn.click();
                                return { clicked: true, id: btn.id || btn.value || 'make_payment' };
                            }
                            const policyEl = document.getElementById('PolicyId') || document.querySelector('input[name*="PolicyId"]');
                            return {
                                clicked: false,
                                present: !!btn,
                                disabled: !!(btn && btn.disabled),
                                display: btn ? getComputedStyle(btn).display : 'missing',
                                policyId: policyEl ? (policyEl.value || '') : ''
                            };
                        }"""
                    )
                    pay_clicked = bool(pay_res.get("clicked")) if isinstance(pay_res, dict) else bool(pay_res)
                    if not pay_clicked:
                        self.capture_screenshot("proposal-payment-button-unavailable")
                        post_save_errors = self._visible_proposal_errors()
                        err_suffix = ("; Errors: " + " | ".join(post_save_errors)) if post_save_errors else ""
                        msg = (
                            "Proposal Make Payment button (#BtnmakeLive) is not visible/enabled after Save "
                            f"({pay_res}){err_suffix}."
                        )
                        self.logger.error(msg)
                        raise RuntimeError(msg)

                    try:
                        self.page.wait_for_function(
                            """(targets) => {
                                const wanted = new Set(targets.map(t => t.toLowerCase()));
                                return Array.from(document.querySelectorAll(
                                    '.k-window button, .modal button, div[role="dialog"] button, .bootbox button, .swal-button'
                                )).some(b => b.getClientRects().length > 0 && wanted.has((b.innerText || b.value || '').trim().toLowerCase()));
                            }""",
                            arg=list(self.portal.confirm_button_texts),
                            timeout=min(self.settings.timeout_ms, 3000),
                        )
                    except PlaywrightTimeoutError:
                        pass
                    click_confirmation_modal(self.page, self.portal.confirm_button_texts)
                    wait_for_network_quiet(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 12000))
                    wait_for_loading_overlay(self.page, timeout_ms=min(self.settings.navigation_timeout_ms, 15000))
                    self.capture_screenshot("proposal-payment-details-step")

                    payment_errors = self._visible_proposal_errors()
                    if payment_errors:
                        msg = "Proposal Payment page error: " + " | ".join(payment_errors)
                        self.logger.error(msg)
                        raise RuntimeError(msg)

        return problems

    def fill_quote_page_customer_if_present(
        self, customer: CustomerInput, address: AddressInput
    ) -> None:
        """Handle legacy quote-page customer/address form if present directly on the quote page."""
        expand_section(self.page, "Customer Details", self.logger)
        if not select_customer_type_radio(self.page, customer.customer_type):
            raise RuntimeError(f"Could not select DB customer_type '{customer.customer_type}'.")

        if customer.gender:
            salutation = "Mr." if customer.gender.lower() == "male" else "Ms."
            select_kendo_dropdown(
                self.page, self.logger, "salutation", salutation, "Title", "Salutation", "ddlTitle"
            )

        fill_field(self.page, self.logger, "first_name", customer.first_name, "#txtFirstName", "input[name*='FirstName']", log_value=False)
        fill_field(self.page, self.logger, "middle_name", customer.middle_name, "#txtMiddleName", "input[name*='MiddleName']", log_value=False)
        fill_field(self.page, self.logger, "last_name", customer.last_name, "#txtLastName", "input[name*='LastName']", log_value=False)
        fill_field(self.page, self.logger, "dob", customer.dob, "#txtDOB", "input[name*='DOB']", log_value=False)
        fill_field(self.page, self.logger, "pan", customer.pan, "#txtPAN", "input[name*='PAN']", log_value=False)
        fill_field(self.page, self.logger, "aadhar", customer.aadhar, "#txtAadhar", "input[id*='Aadhar']", log_value=False)

        expand_section(self.page, "Communication Address", self.logger)
        fill_field(self.page, self.logger, "flat", address.flat, "input[id*='Flat']", "input[name*='Flat']", log_value=False)
        fill_field(self.page, self.logger, "building", address.building, "input[id*='Building']", "input[name*='Building']", log_value=False)
        fill_field(self.page, self.logger, "street", address.street, "input[id*='Street']", "input[name*='Street']", log_value=False)
        fill_field(self.page, self.logger, "pincode", address.pincode, "input[id*='PincodeSearch']", "input[id*='pincode']", log_value=False)
        fill_field(self.page, self.logger, "mobile", address.mobile, "input[id*='Mobile']", "input[name*='Mobile']", log_value=False)
        fill_field(self.page, self.logger, "email", address.email, "input[id*='Email']", "input[name*='Email']", log_value=False)

        if address.same_as_comm:
            expand_section(self.page, "Permanent Address", self.logger)
            try:
                chk = self.page.locator("input[id*='SameAsCommunication'], input[id*='PermanentSame']").first
                if chk.count() and chk.is_visible():
                    chk.check()
            except Exception:
                pass
