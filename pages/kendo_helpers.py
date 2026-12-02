"""Reusable, optimized Playwright and Kendo UI DOM interaction helpers."""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from typing import Callable, Iterable, Sequence

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from config.portal_config import PortalConfig


KENDO_FIND_JS = """
function findKendo(hints, role) {
    const $ = window.jQuery;
    if (!$) return null;
    const hl = hints.map(h => h.toLowerCase());
    let fallback = null;
    for (const el of document.querySelectorAll('[data-role]')) {
        const owns = (el.id || '').toLowerCase() + '_listbox';
        if (!el.id || !hl.some(h => owns.includes(h))) continue;
        const w = $(el).data(role);
        if (!w) continue;
        const wrap = (w.wrapper && w.wrapper[0]) || el;
        if (wrap.getClientRects().length > 0) return w;
        fallback = fallback || w;
    }
    return fallback;
}
"""

_MONEY_RE = re.compile(
    r"^\s*(?:₹|Rs\.?|INR)?\s*-?\d[\d,]*(?:\.\d+)?\s*$", re.IGNORECASE
)


def money_or_none(value: str | None) -> str | None:
    """Return stripped monetary text if numeric, else None."""
    if value is None:
        return None
    text = str(value).strip()
    return text if _MONEY_RE.match(text) else None


def escape_selector_value(value: str) -> str:
    """Escape backslashes and quotes for safe CSS attribute selector literals."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"')


@contextmanager
def managed_dialog_handler(
    page: Page,
    handler: Callable,
    *,
    fallback_handler: Callable | None = None,
):
    """Temporarily replace any fallback dialog listener so only one handler responds."""
    if fallback_handler is not None:
        try:
            page.remove_listener("dialog", fallback_handler)
        except Exception:
            pass
    page.on("dialog", handler)
    try:
        yield
    finally:
        try:
            page.remove_listener("dialog", handler)
        except Exception:
            pass
        if fallback_handler is not None:
            try:
                page.on("dialog", fallback_handler)
            except Exception:
                pass


def wait_for_network_quiet(page: Page, timeout_ms: int) -> None:
    """Bounded wait for load/networkidle without failing the workflow on background polls."""
    try:
        page.wait_for_load_state("domcontentloaded", timeout=min(timeout_ms, 5000))
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except PlaywrightTimeoutError:
        pass


def wait_for_loading_overlay(page: Page, timeout_ms: int = 15000) -> None:
    """Wait until any portal 'Please Wait...' / Kendo loading mask overlay disappears."""
    try:
        page.wait_for_function(
            """() => {
                const isShown = el => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    return el.getClientRects().length > 0 &&
                        st.display !== 'none' &&
                        st.visibility !== 'hidden' &&
                        st.opacity !== '0';
                };
                const selectors = [
                    '.k-loading-mask', '#divLoading', '#loading', '#Loading',
                    '.loading', '.loader', '.blockUI', '.blockOverlay',
                    'img[src*="loader" i]', 'img[src*="loading" i]', 'img[src*="spinner" i]'
                ];
                for (const sel of selectors) {
                    for (const el of document.querySelectorAll(sel)) {
                        if (isShown(el)) return false;
                    }
                }
                const modals = document.querySelectorAll('.modal, .k-window, div[role="dialog"], div');
                for (const el of modals) {
                    const txt = (el.innerText || '').trim().toLowerCase();
                    if (txt === 'please wait...' || txt === 'please wait') {
                        if (isShown(el)) return false;
                    }
                }
                return true;
            }""",
            timeout=timeout_ms,
        )
    except PlaywrightTimeoutError:
        pass


def text_of(page: Page, *selectors: str) -> str | None:
    """Return inner text of the first visible matching element."""
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                txt = el.inner_text().strip()
                if txt:
                    return txt
        except Exception:
            continue
    return None


def get_field_value(page: Page, *selectors: str) -> str | None:
    """Return value or inner text of the first matching input, select, or text element."""
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if not el.count():
                continue
            val = el.evaluate(
                """e => {
                    if (!e) return '';
                    if (e.tagName === 'SELECT') {
                        return e.options && e.selectedIndex >= 0
                            ? e.options[e.selectedIndex].text.trim()
                            : (e.value || '');
                    }
                    if (e.tagName === 'INPUT' || e.tagName === 'TEXTAREA') {
                        return (e.value || '').trim();
                    }
                    return (e.innerText || e.textContent || '').trim();
                }"""
            )
            if val:
                return str(val).strip()
        except Exception:
            continue
    return None


def fill_field(
    page: Page,
    logger: logging.Logger,
    label: str,
    value: str,
    *selectors: str,
    log_value: bool = True,
) -> bool:
    """Fill matching element with Kendo UI / hidden-element JS fallback."""
    if value is None or str(value).strip() == "":
        return False
    display_val = str(value) if log_value else "[REDACTED]"
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if not el.count():
                continue
            if el.is_visible():
                tag = el.evaluate("e => e.tagName")
                itype = el.evaluate("e => e.type") if tag == "INPUT" else ""
                if tag == "SELECT":
                    try:
                        el.select_option(label=str(value))
                    except Exception:
                        el.select_option(value=str(value))
                elif itype in ("radio", "checkbox"):
                    el.check()
                else:
                    el.fill(str(value))
                logger.info("Filled '%s' = '%s' via %s", label, display_val, sel)
                return True

            filled = page.evaluate(
                """({sel, val}) => {
                    const el = document.querySelector(sel);
                    if (!el || !val || !val.trim()) return false;
                    if (el.tagName === 'SELECT') {
                        for (let i = 0; i < el.options.length; i++) {
                            const opt = el.options[i];
                            if (opt.text.toLowerCase().includes(val.toLowerCase()) || opt.value === val) {
                                el.selectedIndex = i;
                                el.dispatchEvent(new Event('change', { bubbles: true }));
                                if (window.$) {
                                    $(el).trigger('change');
                                    const kw = $(el).data('kendoDropDownList');
                                    if (kw) { kw.value(el.value); kw.trigger('change'); }
                                }
                                return true;
                            }
                        }
                    } else if (el.type === 'radio' || el.type === 'checkbox') {
                        el.checked = true;
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                        el.dispatchEvent(new Event('click', { bubbles: true }));
                        if (window.$) $(el).trigger('change').trigger('click');
                        return true;
                    } else {
                        el.value = val;
                        el.dispatchEvent(new Event('input', { bubbles: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                        if (window.$) {
                            $(el).trigger('input').trigger('change');
                            const ac = $(el).data('kendoAutoComplete');
                            if (ac) ac.value(val);
                        }
                        return true;
                    }
                    return false;
                }""",
                {"sel": sel, "val": str(value)},
            )
            if filled:
                logger.info("Filled '%s' = '%s' via JS fallback %s", label, display_val, sel)
                return True
        except Exception:
            continue
    logger.warning("Could not fill '%s' with selectors: %s", label, list(selectors))
    return False


def kendo_state(
    page: Page, hint: str, role: str = "kendoDropDownList"
) -> dict[str, object]:
    """Return current displayed text and options of a live Kendo widget."""
    try:
        return page.evaluate(
            "(a) => {"
            + KENDO_FIND_JS
            + """
                const w = findKendo(a.hints, a.role);
                if (!w) return {found: false, text: '', options: []};
                return {
                    found: true,
                    text: (w.text() || '').trim(),
                    options: w.ul.children('li').toArray().map(li => (li.innerText || '').trim())
                };
            }""",
            {"hints": [hint.lower()], "role": role},
        )
    except Exception:
        return {"found": False, "text": "", "options": []}


def kendo_pick(
    page: Page,
    logger: logging.Logger,
    label: str,
    value: str,
    role: str,
    hints: Sequence[str],
    *,
    portal: PortalConfig,
    first_if_no_match: bool = False,
    wait_ms: int = 8000,
    poll_interval_ms: int = 400,
    settle_ms: int = 300,
) -> str | None:
    """Pick an item in a live Kendo dropdown or autocomplete widget."""
    if not value:
        return None
    args = {
        "hints": [h.lower() for h in hints],
        "role": role,
        "text": str(value).strip(),
    }
    is_autocomplete = role == "kendoAutoComplete"
    invalid_words = portal.invalid_option_words

    try:
        opened = page.evaluate(
            "(a) => {"
            + KENDO_FIND_JS
            + """
                const w = findKendo(a.hints, a.role);
                if (!w) return false;
                if (a.role === 'kendoAutoComplete') {
                    w.element.removeAttr('readonly').removeAttr('disabled');
                    w.element.focus();
                    w.element.val(a.text);
                    w.search(a.text);
                } else {
                    w.open();
                }
                return true;
            }""",
            args,
        )
        if not opened:
            return None

        index, texts = -1, []
        needle = args["text"].lower()
        steps = max(1, wait_ms // max(50, poll_interval_ms))
        for _ in range(steps):
            texts = page.evaluate(
                "(a) => {"
                + KENDO_FIND_JS
                + """
                    const w = findKendo(a.hints, a.role);
                    return w ? w.ul.children('li').toArray().map(
                        li => (li.innerText || li.textContent || '').trim()
                    ) : [];
                }""",
                args,
            )
            lowered = [t.lower() for t in texts]
            valid_indices = [
                i
                for i, t in enumerate(texts)
                if t.strip() and not any(bad in t.lower() for bad in invalid_words)
            ]
            if needle in lowered and lowered.index(needle) in valid_indices:
                index = lowered.index(needle)
            else:
                index = next(
                    (i for i, t in enumerate(lowered) if needle in t and i in valid_indices),
                    -1,
                )
                if index < 0 and first_if_no_match and is_autocomplete and valid_indices:
                    index = valid_indices[0]
            if index >= 0:
                break
            page.wait_for_timeout(poll_interval_ms)

        if index < 0:
            logger.warning(
                "'%s': no option matching '%s' in live list. Options: %s",
                label,
                value,
                texts[:15],
            )
            page.keyboard.press("Escape")
            return None

        args["index"] = index
        handle = page.evaluate_handle(
            "(a) => {"
            + KENDO_FIND_JS
            + """
                const w = findKendo(a.hints, a.role);
                return w ? w.ul.children('li')[a.index] : null;
            }""",
            args,
        )
        try:
            item = handle.as_element()
            if item is None:
                raise RuntimeError("item not found")
            item.click(timeout=3000)
        except Exception as exc:
            logger.debug("'%s': mouse click on option failed (%s); using widget API.", label, exc)
            page.evaluate(
                "(a) => {"
                + KENDO_FIND_JS
                + """
                    const w = findKendo(a.hints, a.role);
                    if (!w) return;
                    const li = w.ul.children('li').eq(a.index);
                    if (a.role === 'kendoAutoComplete') {
                        li.trigger('mousedown').trigger('click');
                        if (typeof w.select === 'function') w.select(li);
                        w.trigger('change');
                        w.close();
                        return;
                    }
                    w.select(li); w.trigger('change'); w.close();
                }""",
                args,
            )
        finally:
            try:
                handle.dispose()
            except Exception:
                pass

        if settle_ms > 0:
            page.wait_for_timeout(settle_ms)

        if not is_autocomplete:
            ok = page.evaluate(
                "(a) => {"
                + KENDO_FIND_JS
                + """
                    const w = findKendo(a.hints, a.role);
                    if (!w) return false;
                    const want = w.ul.children('li').eq(a.index);
                    const wantText = (want.text() || '').trim();
                    if ((w.text() || '').trim() !== wantText) {
                        w.select(want); w.trigger('change'); w.close();
                    }
                    return (w.text() || '').trim() === wantText;
                }""",
                args,
            )
            if not ok:
                logger.warning("'%s': site did not retain '%s'.", label, texts[index])
                return None
        return texts[index]
    except Exception as exc:
        logger.debug("kendo_pick('%s') error: %s", label, exc)
        return None


def kendo_pick_autocomplete(
    page: Page,
    logger: logging.Logger,
    *,
    label: str,
    target: str,
    search_terms: Sequence[str],
    scorer: Callable[[str, str], int],
    input_id: str,
    hidden_id: str,
    fallback_input_selector: str,
    listbox_fallback_selector: str,
    verify_fn_name: str,
    portal: PortalConfig,
    post_select_check: Callable[[], bool] | None = None,
    wait_ms: int = 10000,
    poll_interval_ms: int = 400,
) -> str | None:
    """Unified Kendo AutoComplete selector used for Make/Model and RTO fields."""
    clean_target = str(target).replace('"', "").replace("'", "").strip()
    logger.info("Picking %s: target='%s', search_terms=%s", label, clean_target, list(search_terms))
    poll_steps = max(1, wait_ms // max(50, poll_interval_ms))
    invalid_words = list(portal.invalid_option_words)

    for term in search_terms:
        logger.info("Attempting %s autocomplete search with keyword: '%s'", label, term)
        try:
            searched = page.evaluate(
                """({term, inputId, fallbackSel}) => {
                    const $ = window.jQuery;
                    const findWidget = () => {
                        if (!$) return null;
                        let w = $('#' + inputId).data('kendoAutoComplete');
                        if (w) return w;
                        for (const el of document.querySelectorAll(fallbackSel + ', [data-role="autocomplete"]')) {
                            w = $(el).data('kendoAutoComplete');
                            if (w) return w;
                        }
                        return null;
                    };
                    const w = findWidget();
                    if (w) {
                        w.element.removeAttr('readonly').removeAttr('disabled');
                        w.element.focus();
                        w.element.val(term);
                        w.search(term);
                        return true;
                    }
                    const inp = document.getElementById(inputId) || document.querySelector(fallbackSel);
                    if (inp) {
                        inp.removeAttribute('readonly');
                        inp.removeAttribute('disabled');
                        inp.focus();
                        inp.value = term;
                        ['input', 'keyup'].forEach(ev => inp.dispatchEvent(new Event(ev, { bubbles: true })));
                        return true;
                    }
                    return false;
                }""",
                {"term": term, "inputId": input_id, "fallbackSel": fallback_input_selector},
            )

            if not searched:
                try:
                    inp_loc = page.locator(f"#{input_id}, {fallback_input_selector}").first
                    inp_loc.click(timeout=3000)
                    inp_loc.fill(term)
                except Exception:
                    pass

            valid_options: list[tuple[int, str]] = []
            for _ in range(poll_steps):
                items = page.evaluate(
                    """({inputId, fallbackSel, listboxFallback}) => {
                        const $ = window.jQuery;
                        let w = $ ? $('#' + inputId).data('kendoAutoComplete') : null;
                        if (!w && $) {
                            for (const el of document.querySelectorAll(fallbackSel + ', [data-role="autocomplete"]')) {
                                w = $(el).data('kendoAutoComplete');
                                if (w) break;
                            }
                        }
                        let ul = w && w.ul ? w.ul[0] : null;
                        if (!ul) ul = document.querySelector(listboxFallback);
                        if (!ul) return [];
                        return Array.from(ul.querySelectorAll('li')).map((li, idx) => ({
                            idx,
                            text: (li.innerText || li.textContent || '').trim()
                        }));
                    }""",
                    {
                        "inputId": input_id,
                        "fallbackSel": fallback_input_selector,
                        "listboxFallback": listbox_fallback_selector,
                    },
                )
                valid_options = [
                    (it["idx"], it["text"])
                    for it in items
                    if it["text"] and not any(bad in it["text"].lower() for bad in invalid_words)
                ]
                if valid_options:
                    break
                page.wait_for_timeout(poll_interval_ms)

            if not valid_options:
                logger.warning("No valid options appeared for %s term '%s'.", label, term)
                continue

            scored = [(scorer(text, clean_target), idx, text) for idx, text in valid_options]
            scored.sort(key=lambda item: item[0], reverse=True)
            best_score, best_idx, best_text = scored[0]
            logger.info(
                "Found %d %s options for '%s'. Best match: '%s' (score=%d, idx=%d)",
                len(valid_options),
                label,
                term,
                best_text,
                best_score,
                best_idx,
            )

            handle = page.evaluate_handle(
                """({idx, inputId, fallbackSel, listboxFallback}) => {
                    const $ = window.jQuery;
                    let w = $ ? $('#' + inputId).data('kendoAutoComplete') : null;
                    if (!w && $) {
                        for (const el of document.querySelectorAll(fallbackSel + ', [data-role="autocomplete"]')) {
                            w = $(el).data('kendoAutoComplete');
                            if (w) break;
                        }
                    }
                    const ul = w && w.ul ? w.ul[0] : document.querySelector(listboxFallback);
                    return ul ? ul.querySelectorAll('li')[idx] : null;
                }""",
                {
                    "idx": best_idx,
                    "inputId": input_id,
                    "fallbackSel": fallback_input_selector,
                    "listboxFallback": listbox_fallback_selector,
                },
            )
            try:
                item = handle.as_element()
                if item:
                    item.click(timeout=2000)
            except Exception as click_err:
                logger.debug("Playwright click on %s li: %s", label, click_err)
            finally:
                try:
                    handle.dispose()
                except Exception:
                    pass

            page.evaluate(
                """({idx, text, inputId, hiddenId, fallbackSel, listboxFallback, fnName}) => {
                    const $ = window.jQuery;
                    let w = $ ? $('#' + inputId).data('kendoAutoComplete') : null;
                    if (!w && $) {
                        for (const el of document.querySelectorAll(fallbackSel + ', [data-role="autocomplete"]')) {
                            w = $(el).data('kendoAutoComplete');
                            if (w) break;
                        }
                    }
                    const ul = w && w.ul ? w.ul[0] : document.querySelector(listboxFallback);
                    if (ul) {
                        const li = ul.querySelectorAll('li')[idx];
                        if (li) {
                            if ($) $(li).trigger('mousedown').trigger('click');
                            else li.click();
                            if (w) {
                                if (typeof w.select === 'function') w.select($ ? $(li) : li);
                                w.value(text);
                                w.trigger('select', { item: $ ? $(li) : li });
                                w.trigger('change');
                                w.close();
                            }
                        }
                    }
                    const inp = document.getElementById(inputId) || document.querySelector(fallbackSel);
                    if (inp) {
                        inp.value = text;
                        ['input', 'change'].forEach(ev => inp.dispatchEvent(new Event(ev, { bubbles: true })));
                    }
                    const hdn = document.getElementById(hiddenId) || document.querySelector('input[name*="' + hiddenId + '"]');
                    if (hdn) {
                        hdn.value = text;
                        ['input', 'change'].forEach(ev => hdn.dispatchEvent(new Event(ev, { bubbles: true })));
                    }
                    if (fnName && typeof window[fnName] === 'function') {
                        try { window[fnName](); } catch (e) {}
                    }
                }""",
                {
                    "idx": best_idx,
                    "text": best_text,
                    "inputId": input_id,
                    "hiddenId": hidden_id,
                    "fallbackSel": fallback_input_selector,
                    "listboxFallback": listbox_fallback_selector,
                    "fnName": verify_fn_name,
                },
            )

            if post_select_check is None:
                return best_text

            if _poll_until(page, post_select_check, wait_ms=wait_ms, interval_ms=poll_interval_ms):
                picked_val = page.evaluate(
                    "(id) => (document.getElementById(id) || {}).value || ''",
                    input_id,
                )
                logger.info("%s successfully selected and verified: '%s'", label, picked_val or best_text)
                return picked_val or best_text

            logger.info("%s verification pending; pressing Enter to finalize selection.", label)
            page.keyboard.press("Enter")
            if _poll_until(page, post_select_check, wait_ms=min(wait_ms, 3000), interval_ms=poll_interval_ms):
                picked_val = page.evaluate(
                    "(id) => (document.getElementById(id) || {}).value || ''",
                    input_id,
                )
                return picked_val or best_text

            if label == "RTO":
                return best_text
        except Exception as exc:
            logger.warning("Error picking %s with term '%s': %s", label, term, exc)

    logger.error("Failed to pick a valid %s matching '%s'", label, target)
    return None


def _poll_until(
    page: Page,
    predicate: Callable[[], bool],
    *,
    wait_ms: int,
    interval_ms: int,
) -> bool:
    steps = max(1, wait_ms // max(50, interval_ms))
    for _ in range(steps):
        if predicate():
            return True
        page.wait_for_timeout(interval_ms)
    return predicate()


def select_kendo_dropdown(
    page: Page, logger: logging.Logger, label: str, value: str, *id_hints: str
) -> bool:
    """Select a Kendo-enhanced <select> via jQuery Kendo widget API."""
    if not value:
        return False
    selected = page.evaluate(
        """({value, hints}) => {
            const needle = String(value).trim().toLowerCase();
            const hintLower = hints.map(h => h.toLowerCase());
            for (const select of Array.from(document.querySelectorAll('select'))) {
                const identity = [select.id, select.name, select.className]
                    .filter(Boolean).join(' ').toLowerCase();
                if (hintLower.length && !hintLower.some(h => identity.includes(h))) continue;
                const options = Array.from(select.options);
                const option = options.find(o =>
                    o.text.trim().toLowerCase() === needle ||
                    o.text.trim().toLowerCase().includes(needle) ||
                    String(o.value).trim().toLowerCase() === needle
                );
                if (!option) continue;
                select.value = option.value;
                select.dispatchEvent(new Event('input', {bubbles: true}));
                select.dispatchEvent(new Event('change', {bubbles: true}));
                if (window.jQuery) {
                    const $sel = window.jQuery(select);
                    $sel.trigger('change');
                    const kw = $sel.data('kendoDropDownList');
                    if (kw) {
                        kw.value(option.value);
                        kw.trigger('change');
                    }
                }
                return {id: select.id, text: option.text};
            }
            return null;
        }""",
        {"value": str(value), "hints": list(id_hints)},
    )
    if selected:
        logger.info(
            "Filled '%s' = '%s' via Kendo dropdown (select#%s → '%s')",
            label,
            value,
            selected.get("id", "?"),
            selected.get("text", "?"),
        )
        return True
    return False


def select_kendo_by_row_label(
    page: Page, logger: logging.Logger, label: str, value: str, *row_terms: str
) -> bool:
    """Find a dropdown by row/label text and set it silently without triggering AJAX."""
    if not value:
        return False
    selected = page.evaluate(
        """({value, terms}) => {
            const needle = String(value).trim().toLowerCase();
            const termLower = terms.map(t => t.toLowerCase());
            for (const select of Array.from(document.querySelectorAll('select'))) {
                const identity = [select.id, select.name, select.className]
                    .filter(Boolean).join(' ').toLowerCase();
                const row = select.closest('tr') || select.closest('div') || select.parentElement;
                const rowText = (row ? row.innerText : '').toLowerCase();
                const labelText = Array.from(document.querySelectorAll('label'))
                    .filter(l => l.htmlFor === select.id)
                    .map(l => l.innerText).join(' ').toLowerCase();

                const match = termLower.some(t =>
                    identity.includes(t) || rowText.includes(t) || labelText.includes(t)
                );
                if (!match) continue;

                const opts = Array.from(select.options);
                let idx = opts.findIndex(o => o.text.trim().toLowerCase() === needle);
                if (idx < 0) idx = opts.findIndex(o => o.text.trim().toLowerCase().includes(needle));
                if (idx < 0) idx = opts.findIndex(o => o.value.toLowerCase() === needle);
                if (idx < 0) continue;

                const option = opts[idx];
                select.selectedIndex = idx;
                select.value = option.value;
                select.dispatchEvent(new Event('change', {bubbles: false}));
                return {id: select.id, text: option.text};
            }
            return null;
        }""",
        {"value": value, "terms": list(row_terms)},
    )
    if selected:
        logger.info(
            "Set '%s' = '%s' via row-label DOM (select#%s)",
            label,
            selected.get("text", value),
            selected.get("id", "?"),
        )
        return True
    logger.warning("Could not set '%s' = '%s' via row-label search.", label, value)
    return False


def click_kendo_dropdown(
    page: Page,
    logger: logging.Logger,
    label: str,
    value: str,
    *id_hints: str,
    portal: PortalConfig,
    poll_interval_ms: int = 300,
) -> bool:
    """Select a Kendo dropdown via live widget or aria-owns listbox fallback."""
    if not value:
        return False
    needle = str(value).strip().lower()

    picked = kendo_pick(
        page,
        logger,
        label,
        value,
        "kendoDropDownList",
        tuple(id_hints),
        portal=portal,
        wait_ms=4000,
        poll_interval_ms=poll_interval_ms,
    )
    if picked:
        logger.info("Selected '%s' = '%s' via live Kendo widget (item='%s')", label, value, picked)
        return True

    try:
        listbox_id = page.evaluate(
            """({hints}) => {
                const hl = hints.map(h => h.toLowerCase());
                for (const sp of document.querySelectorAll('[aria-owns]')) {
                    const owns = (sp.getAttribute('aria-owns') || '').toLowerCase();
                    if (hl.some(h => owns.includes(h))) return sp.getAttribute('aria-owns');
                }
                return null;
            }""",
            {"hints": list(id_hints)},
        )
        if not listbox_id:
            return False

        page.evaluate(
            """(lid) => {
                const sp = document.querySelector('[aria-owns="' + lid + '"]');
                if (sp) sp.click();
            }""",
            listbox_id,
        )
        try:
            page.wait_for_function(
                """(lid) => {
                    const ul = document.getElementById(lid);
                    if (!ul) return false;
                    return Array.from(ul.querySelectorAll('li.k-item')).some(
                        li => li.offsetParent !== null || ul.style.display !== 'none'
                    );
                }""",
                arg=listbox_id,
                timeout=3000,
            )
        except PlaywrightTimeoutError:
            pass

        clicked = page.evaluate(
            """({lid, needle}) => {
                const ul = document.getElementById(lid);
                if (!ul) return {ok: false, reason: 'listbox not found'};
                const items = Array.from(ul.querySelectorAll('li.k-item'));
                for (const li of items) {
                    const t = (li.innerText || li.textContent || '').trim().toLowerCase();
                    if (t === needle || t.includes(needle)) {
                        li.click();
                        return {ok: true, text: li.innerText.trim()};
                    }
                }
                return {ok: false, reason: 'no match'};
            }""",
            {"lid": listbox_id, "needle": needle},
        )
        if clicked and clicked.get("ok"):
            logger.info(
                "Selected '%s' = '%s' via Kendo JS click (listbox=%s, item='%s')",
                label,
                value,
                listbox_id,
                clicked.get("text", value),
            )
            return True
        page.keyboard.press("Escape")
    except Exception as exc:
        logger.debug("click_kendo_dropdown('%s') error: %s", label, exc)
    return False


def get_kendo_current_text(page: Page, *id_hints: str) -> str:
    """Return currently displayed text of a Kendo dropdown matching id_hints."""
    try:
        return (
            page.evaluate(
                """({hints}) => {
                    const hintLower = hints.map(h => h.toLowerCase());
                    for (const s of Array.from(document.querySelectorAll('select'))) {
                        const identity = [s.id, s.name, s.className].filter(Boolean).join(' ').toLowerCase();
                        if (!hintLower.some(h => identity.includes(h))) continue;
                        if (window.jQuery) {
                            const kw = window.jQuery(s).data('kendoDropDownList');
                            if (kw && kw.text && kw.text().trim()) return kw.text().trim();
                        }
                        let el = s.nextElementSibling;
                        while (el) {
                            if (el.classList.contains('k-dropdown') || el.classList.contains('k-widget')) {
                                const span = el.querySelector('.k-input, .k-state-default span');
                                if (span && span.innerText.trim()) return span.innerText.trim();
                            }
                            el = el.nextElementSibling;
                        }
                        if (s.selectedIndex >= 0) {
                            return (s.options[s.selectedIndex]?.text || '').trim();
                        }
                    }
                    return '';
                }""",
                {"hints": list(id_hints)},
            )
            or ""
        )
    except Exception:
        return ""


def safe_set_kendo_dropdown(
    page: Page,
    logger: logging.Logger,
    label: str,
    value: str,
    id_hints: tuple[str, ...],
    row_hints: tuple[str, ...],
    *,
    placeholders: Sequence[str] = ("select month", "select year", "select", ""),
) -> bool:
    """Set a Kendo dropdown via DOM/value API without triggering DataSource AJAX reload."""
    if not value:
        return False
    needle = value.strip().lower()
    current = get_kendo_current_text(page, *id_hints).lower()
    if current and current not in placeholders and (current == needle or needle in current):
        logger.info("'%s' already shows '%s' — skipping.", label, current)
        return False

    result = page.evaluate(
        """({value, hints}) => {
            const needle = value.trim().toLowerCase();
            const hintLower = hints.map(h => h.toLowerCase());
            for (const s of Array.from(document.querySelectorAll('select'))) {
                const identity = [s.id, s.name, s.className].filter(Boolean).join(' ').toLowerCase();
                if (!hintLower.some(h => identity.includes(h))) continue;
                const opts = Array.from(s.options);
                const idx = opts.findIndex(o =>
                    o.text.trim().toLowerCase() === needle ||
                    o.text.trim().toLowerCase().includes(needle) ||
                    o.value.toLowerCase() === needle
                );
                if (idx < 0) {
                    return {found: false, optCount: opts.length};
                }
                s.selectedIndex = idx;
                s.value = opts[idx].value;
                if (window.jQuery) {
                    const kw = window.jQuery(s).data('kendoDropDownList');
                    if (kw) kw.value(opts[idx].value);
                }
                s.dispatchEvent(new Event('change', {bubbles: false}));
                return {found: true, text: opts[idx].text, selectId: s.id};
            }
            return {found: false, optCount: -1};
        }""",
        {"value": value, "hints": list(id_hints)},
    )
    if result and result.get("found"):
        logger.info(
            "Set '%s' = '%s' via DOM on select#%s",
            label,
            result.get("text", value),
            result.get("selectId", "?"),
        )
        return True
    return select_kendo_by_row_label(page, logger, label, value, *row_hints)


def check_visible_radio(
    page: Page, logger: logging.Logger, label: str, name_part: str, option_text: str
) -> bool:
    """Tick the visible radio whose label matches option_text."""
    if not option_text:
        return False
    try:
        safe_name = escape_selector_value(name_part)
        radios = page.locator(f"input[type='radio'][name*='{safe_name}']")
        visible = [radios.nth(i) for i in range(radios.count()) if radios.nth(i).is_visible()]
        wanted = option_text.strip().lower()
        for radio in visible:
            text = radio.evaluate(
                """r => {
                    const own = r.labels && r.labels.length ? r.labels[0].innerText : '';
                    const next = r.nextSibling ? (r.nextSibling.textContent || '') : '';
                    const nextEl = r.nextElementSibling ? r.nextElementSibling.innerText : '';
                    return (own || next.trim() || nextEl || '').trim();
                }"""
            ).lower()
            if text == wanted or (len(visible) == 1 and wanted in (text or wanted)):
                radio.check(timeout=3000)
                logger.info(
                    "Selected '%s' = '%s' via visible radio.",
                    label,
                    option_text,
                )
                return True
        logger.warning("'%s': no visible radio labelled '%s' (%d visible).", label, option_text, len(visible))
    except Exception as exc:
        logger.warning("'%s': could not tick radio '%s': %s", label, option_text, exc)
    return False


def expand_section(page: Page, section_name: str, logger: logging.Logger) -> None:
    """Expand a collapsed accordion or panel section without toggling an open one closed."""
    try:
        expanded = page.evaluate(
            """(sectionName) => {
                const needle = sectionName.toLowerCase();
                const isCollapsedIcon = el => !!el.querySelector(
                    '.fa-plus, .glyphicon-plus, .k-plus, .k-i-expand, [class*="plus"], img[src*="plus" i]'
                );
                const isExpandedIcon = el => !!el.querySelector(
                    '.fa-minus, .glyphicon-minus, .k-minus, .k-i-collapse, [class*="minus"], img[src*="minus" i]'
                );
                const findBody = h => {
                    const targetSel = h.getAttribute('data-target') || h.getAttribute('href');
                    if (targetSel && targetSel.startsWith('#') && targetSel.length > 1) {
                        const target = document.querySelector(targetSel);
                        if (target) return target;
                    }
                    const ctrl = h.getAttribute('aria-controls');
                    if (ctrl) {
                        const target = document.getElementById(ctrl);
                        if (target) return target;
                    }
                    if (h.nextElementSibling) return h.nextElementSibling;
                    if (h.parentElement && h.parentElement.nextElementSibling) {
                        return h.parentElement.nextElementSibling;
                    }
                    return null;
                };
                const isBodyVisible = body => {
                    if (!body) return null;
                    const st = window.getComputedStyle(body);
                    if (st.display === 'none' || st.visibility === 'hidden') return false;
                    if (body.classList.contains('collapse') &&
                        !body.classList.contains('in') &&
                        !body.classList.contains('show')) {
                        return false;
                    }
                    return body.getClientRects().length > 0 && body.offsetHeight > 10;
                };

                const headers = Array.from(document.querySelectorAll(
                    'h2, h3, h4, div.panel-heading, a[data-toggle="collapse"], td.heading, div.accordion-header, span, a, li'
                )).filter(el => {
                    const t = (el.innerText || '').trim().toLowerCase();
                    return t.includes(needle) && t.length < 60 && el.getClientRects().length > 0;
                });
                for (const h of headers) {
                    const aria = h.getAttribute('aria-expanded');
                    const txt = (h.innerText || '').trim();
                    if (aria === 'true' || isExpandedIcon(h) || txt.startsWith('-')) {
                        return false;
                    }
                    const bodyVisible = isBodyVisible(findBody(h));
                    if (bodyVisible === true) {
                        return false;
                    }
                    const explicitlyCollapsed = (
                        aria === 'false' ||
                        h.classList.contains('collapsed') ||
                        txt.includes('+') ||
                        isCollapsedIcon(h) ||
                        bodyVisible === false
                    );
                    if (explicitlyCollapsed) {
                        h.click();
                        return true;
                    }
                }
                return false;
            }""",
            section_name,
        )
        if expanded:
            logger.info("Expanded section: %s", section_name)
    except Exception as exc:
        logger.debug("Could not expand section '%s': %s", section_name, exc)


def close_any_modal(page: Page, logger: logging.Logger, selectors: Iterable[str]) -> bool:
    """Close any open modal dialog so it does not intercept clicks."""
    try:
        closed = page.evaluate(
            """(selectors) => {
                let didClose = false;
                for (const sel of selectors) {
                    document.querySelectorAll(sel).forEach(btn => {
                        if (btn.getClientRects().length > 0) {
                            btn.click();
                            didClose = true;
                        }
                    });
                }
                return didClose;
            }""",
            list(selectors),
        )
        if closed:
            logger.info("Closed open modal popup.")
            return True
    except Exception:
        pass
    return False


def click_confirmation_modal(
    page: Page, button_texts: Sequence[str] = ("yes", "proceed", "ok", "continue", "confirm")
) -> bool:
    """Click the primary confirmation button inside any visible modal/popup."""
    try:
        return bool(
            page.evaluate(
                """(targets) => {
                    const wanted = new Set(targets.map(t => t.toLowerCase()));
                    const buttons = Array.from(document.querySelectorAll(
                        '.k-window button, .modal button, div[role="dialog"] button, .bootbox button, .swal-button'
                    ));
                    const match = buttons.find(b => {
                        if (b.getClientRects().length === 0) return false;
                        const t = (b.innerText || b.value || '').trim().toLowerCase();
                        return wanted.has(t);
                    });
                    if (match) {
                        match.click();
                        return true;
                    }
                    return false;
                }""",
                list(button_texts),
            )
        )
    except Exception:
        return False


def log_site_messages(
    page: Page,
    logger: logging.Logger,
    stage: str,
    *,
    watch_ms: int = 900,
    poll_interval_ms: int = 250,
) -> list[str]:
    """Read and log validation messages shown in #containerMain without busy-waiting."""
    seen: list[str] = []
    steps = max(1, watch_ms // max(100, poll_interval_ms))
    for idx in range(steps):
        try:
            text = page.evaluate(
                """() => {
                    const box = document.getElementById('containerMain');
                    return box && box.getClientRects().length ? (box.innerText || '').trim() : '';
                }"""
            )
        except Exception:
            text = ""
        new_found = False
        for line in (ln.strip() for ln in text.splitlines()):
            if line and line not in seen:
                seen.append(line)
                logger.warning("Site message (%s): %s", stage, line)
                new_found = True
        # Stop early if messages have already appeared and stabilized, or on last step
        if idx == steps - 1 or (seen and not new_found):
            break
        page.wait_for_timeout(poll_interval_ms)
    if not seen:
        logger.info("No site message shown (%s).", stage)
    return seen
