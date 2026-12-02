"""Page Object for a configurable, authorized website login form."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from threading import Lock

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from config.portal_config import PortalConfig
from config.settings import PROJECT_ROOT, Settings
from utils.artifacts import capture_screenshot

_TESSERACT_CMD: str | None = None
_DDDD_OCR_INSTANCE = None
_OCR_INIT_LOCK = Lock()
_OCR_CLASSIFY_LOCK = Lock()  # ddddocr is not documented thread-safe; serialize calls
_SESSION_WRITE_LOCK = Lock()


def _get_dddd_ocr():
    """Return a cached ddddocr.DdddOcr instance, initialised exactly once."""
    global _DDDD_OCR_INSTANCE
    if _DDDD_OCR_INSTANCE is not None:
        return _DDDD_OCR_INSTANCE
    with _OCR_INIT_LOCK:
        if _DDDD_OCR_INSTANCE is not None:
            return _DDDD_OCR_INSTANCE
        try:
            import ddddocr
            _DDDD_OCR_INSTANCE = ddddocr.DdddOcr(show_ad=False)
            return _DDDD_OCR_INSTANCE
        except Exception:
            return None


def _find_tesseract() -> str:
    """Return the path to the Tesseract binary, cached after first lookup."""
    global _TESSERACT_CMD
    if _TESSERACT_CMD:
        return _TESSERACT_CMD

    env_path = os.getenv("TESSERACT_CMD", "").strip()
    if env_path and Path(env_path).is_file():
        _TESSERACT_CMD = env_path
        return _TESSERACT_CMD

    win_default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if win_default.is_file():
        _TESSERACT_CMD = str(win_default)
        return _TESSERACT_CMD

    _TESSERACT_CMD = "tesseract"
    return _TESSERACT_CMD


def _ocr_dependencies_available() -> bool:
    """Return True if either ddddocr or Pillow+numpy+pytesseract is available."""
    if _get_dddd_ocr() is not None:
        return True
    try:
        import numpy  # noqa: F401
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401

        return True
    except ImportError:
        return False


def _solve_with_ddddocr(image_bytes: bytes, logger: logging.Logger) -> str:
    """Use ddddocr on raw PNG bytes and return uppercase letters, or '' on failure.

    Classification calls are serialised via _OCR_CLASSIFY_LOCK because
    ddddocr does not document thread safety on its model inference path.
    """
    ocr = _get_dddd_ocr()
    if ocr is None:
        return ""
    try:
        with _OCR_CLASSIFY_LOCK:
            result: str = ocr.classification(image_bytes)
        cleaned = re.sub(r"[^A-Za-z]", "", result).upper()
        if cleaned:
            logger.info("ddddocr CAPTCHA result length=%d", len(cleaned))
        return cleaned
    except Exception as exc:
        logger.warning("ddddocr failed: %s", exc)
        return ""


def _ocr_captcha_image(
    image_bytes: bytes,
    logger: logging.Logger,
    *,
    expected_length: int = 4,
    save_debug: bool = False,
    screenshots_dir: Path | None = None,
) -> str:
    """Solve a CAPTCHA image using ddddocr (primary) then Tesseract (fallback)."""
    dddd_result = _solve_with_ddddocr(image_bytes, logger)
    if len(dddd_result) == expected_length:
        return dddd_result

    if dddd_result:
        logger.info(
            "ddddocr returned %d chars (expected %d); trying Tesseract.",
            len(dddd_result),
            expected_length,
        )
    else:
        logger.info("ddddocr returned empty result; trying Tesseract.")

    try:
        from collections import Counter
        import numpy as np
        import pytesseract
        from PIL import Image, ImageEnhance, ImageOps
    except ImportError as exc:
        logger.error("Pillow, numpy, or pytesseract is not installed.")
        if dddd_result:
            return dddd_result
        raise RuntimeError("CAPTCHA OCR dependencies missing") from exc

    pytesseract.pytesseract.tesseract_cmd = _find_tesseract()

    raw_img = Image.open(io.BytesIO(image_bytes))
    if raw_img.mode != "RGB":
        raw_img = raw_img.convert("RGB")

    w, h = raw_img.size
    scaled = raw_img.resize((w * 3, h * 3), Image.BICUBIC)
    r, _, _ = scaled.split()
    gray = scaled.convert("L")

    if np.mean(np.array(r)) < 127:
        r = ImageOps.invert(r)
    if np.mean(np.array(gray)) < 127:
        gray = ImageOps.invert(gray)

    if save_debug:
        target_dir = screenshots_dir or (PROJECT_ROOT / "screenshots")
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            r.save(str(target_dir / "_captcha_debug.png"))
        except Exception:
            pass

    pad_px = 15
    variants = [
        ("red", ImageOps.expand(r, border=pad_px, fill="white")),
        (
            "red_enhanced",
            ImageOps.expand(ImageEnhance.Contrast(r).enhance(2.0), border=pad_px, fill="white"),
        ),
        (
            "thresh_r_140",
            ImageOps.expand(
                r.point(lambda p: 255 if p > 140 else 0, "1").convert("L"),
                border=pad_px,
                fill="white",
            ),
        ),
        (
            "gray_enhanced",
            ImageOps.expand(
                ImageEnhance.Contrast(gray).enhance(2.0), border=pad_px, fill="white"
            ),
        ),
        (
            "thresh_g_140",
            ImageOps.expand(
                gray.point(lambda p: 255 if p > 140 else 0, "1").convert("L"),
                border=pad_px,
                fill="white",
            ),
        ),
        (
            "thresh_r_155",
            ImageOps.expand(
                r.point(lambda p: 255 if p > 155 else 0, "1").convert("L"),
                border=pad_px,
                fill="white",
            ),
        ),
        ("gray", ImageOps.expand(gray, border=pad_px, fill="white")),
    ]

    whitelist = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    configs = (
        f"--oem 3 --psm 6 -c tessedit_char_whitelist={whitelist}",
        f"--oem 3 --psm 7 -c tessedit_char_whitelist={whitelist}",
        f"--oem 3 --psm 8 -c tessedit_char_whitelist={whitelist}",
    )

    candidates_expected: list[str] = []
    all_candidates: list[str] = []

    for v_name, v_img in variants:
        for config in configs:
            psm = config.split("--psm ")[1][:2].strip()
            raw_text = pytesseract.image_to_string(v_img, config=config)
            cleaned = re.sub(r"[^A-Z]", "", raw_text).strip()
            if not cleaned:
                continue

            all_candidates.append(cleaned)
            if len(cleaned) == expected_length:
                candidates_expected.append(cleaned)
                counts = Counter(candidates_expected)
                top, freq = counts.most_common(1)[0]
                if freq >= 2:
                    logger.info(
                        "CAPTCHA Tesseract consensus reached (freq=%d/%d, variant=%s, psm=%s)",
                        freq,
                        len(candidates_expected),
                        v_name,
                        psm,
                    )
                    return top

    if candidates_expected:
        top, freq = Counter(candidates_expected).most_common(1)[0]
        logger.info(
            "CAPTCHA Tesseract majority selected (freq=%d/%d)",
            freq,
            len(candidates_expected),
        )
        return top

    if dddd_result:
        return dddd_result

    if all_candidates:
        top, _ = Counter(all_candidates).most_common(1)[0]
        return top

    logger.warning("CAPTCHA OCR produced no usable text across all solvers.")
    return ""


class LoginPage:
    """Encapsulate login-page selectors and user-facing login interactions."""

    def __init__(
        self,
        page: Page,
        settings: Settings,
        logger: logging.Logger,
        captcha_wait: Callable[[], None] | None = None,
        portal_config: PortalConfig | None = None,
    ) -> None:
        self.page = page
        self.settings = settings
        self.logger = logger
        self._captcha_wait = captcha_wait
        self.portal = portal_config or PortalConfig.from_env()
        self.screenshots_directory: Path = (
            getattr(settings, "screenshots_dir", None) or (PROJECT_ROOT / "screenshots")
        )
        self.session_directory: Path = (
            getattr(settings, "session_dir", None) or (PROJECT_ROOT / ".auth")
        )
        self._login_path_marker: str = (
            getattr(settings, "login_path_marker", "") or self.portal.login_path_marker
        )
        # Cache frequently used timeouts to avoid repeated getattr calls.
        self._timeout_ms: int = int(getattr(settings, "timeout_ms", 10000))
        self._nav_timeout_ms: int = int(getattr(settings, "navigation_timeout_ms", 60000))
        self._ui_settle_ms: int = int(getattr(settings, "ui_settle_ms", 200))
        self._max_captcha_attempts: int = int(getattr(settings, "max_captcha_attempts", 10))
        self._allow_manual_captcha_fallback: bool = bool(
            getattr(settings, "allow_manual_captcha_fallback", True)
        )

    def _session_file(self) -> Path:
        owner = self._session_owner()
        return self.session_directory / f"session-{owner[:16]}.json"

    def open(self) -> None:
        """Navigate to the configured login page."""
        self.logger.info("Opening configured login page.")
        try:
            self.page.goto(
                self.settings.base_url,
                wait_until="domcontentloaded",
                timeout=self._nav_timeout_ms,
            )
        except PlaywrightTimeoutError:
            self.logger.warning(
                "domcontentloaded timed out; retrying with wait_until='commit'."
            )
            self.page.goto(
                self.settings.base_url,
                wait_until="commit",
                timeout=self._nav_timeout_ms,
            )
        self.page.locator(self.settings.username_selector).wait_for(
            state="visible", timeout=self._nav_timeout_ms
        )

    def enter_credentials(self) -> None:
        """Fill the username and password without logging either value."""
        self.logger.info("Entering configured username.")
        self.page.locator(self.settings.username_selector).fill(self.settings.username)
        self.logger.info("Entering configured password from the local environment.")
        self.page.locator(self.settings.password_selector).fill(self.settings.password)

    def ensure_credentials(self) -> None:
        """Verify username and password fields are filled; re-fill if cleared by postbacks."""
        try:
            u_el = self.page.locator(self.settings.username_selector).first
            p_el = self.page.locator(self.settings.password_selector).first
            if u_el.count() and not u_el.input_value().strip():
                u_el.fill(self.settings.username)
            if p_el.count() and not p_el.input_value():
                p_el.fill(self.settings.password)
        except Exception:
            pass

    def _screenshot_captcha_image(self) -> bytes | None:
        """Take a screenshot of the CAPTCHA image element and dispose JS handles cleanly."""
        for selector in self.portal.captcha_image_selectors:
            try:
                loc = self.page.locator(selector).first
                if loc.count() and loc.is_visible():
                    self.logger.info("Found CAPTCHA image via selector: %s", selector)
                    return loc.screenshot(type="png")
            except Exception:
                continue

        handle = self.page.evaluate_handle(
            """() => {
                const imgs = Array.from(document.querySelectorAll('img'));
                for (const img of imgs) {
                    const attrs = [img.src, img.id, img.alt, img.className].join(' ').toLowerCase();
                    if (attrs.includes('captcha') && img.getClientRects().length > 0) {
                        return img;
                    }
                }
                return null;
            }"""
        )
        try:
            element = handle.as_element()
            if element is None:
                self.logger.warning("Could not locate the CAPTCHA image element on the page.")
                return None
            self.logger.info("Found CAPTCHA image via JS fallback search.")
            return element.screenshot(type="png")
        except Exception as exc:
            self.logger.warning("Could not screenshot the CAPTCHA image: %s", exc)
            return None
        finally:
            try:
                handle.dispose()
            except Exception:
                pass

    def _solve_captcha_ocr(self) -> str | None:
        """Attempt to read the CAPTCHA text using OCR. Returns None on failure."""
        image_bytes = self._screenshot_captcha_image()
        if not image_bytes:
            return None
        try:
            text = _ocr_captcha_image(
                image_bytes,
                self.logger,
                expected_length=self.portal.captcha_expected_length,
                save_debug=bool(getattr(self.settings, "debug_save_captcha_image", False)),
                screenshots_dir=self.screenshots_directory,
            )
            if text:
                return text
            self.logger.warning("OCR returned empty text for the CAPTCHA image.")
            return None
        except Exception as exc:
            self.logger.warning("CAPTCHA OCR failed: %s", exc)
            return None

    def _refresh_captcha(self) -> None:
        """Click the CAPTCHA refresh button if one exists and wait for image reload."""
        for selector in self.portal.captcha_refresh_selectors:
            try:
                loc = self.page.locator(selector).first
                if not (loc.count() and loc.is_visible()):
                    continue
                old_src = None
                try:
                    old_src = self.page.evaluate(
                        """() => {
                            const img = document.querySelector(
                                '#imgCaptcha, #CaptchaImage, img[src*="aptcha"]'
                            );
                            return img ? img.getAttribute('src') : null;
                        }"""
                    )
                except Exception:
                    pass
                loc.click()
                if old_src is not None:
                    try:
                        self.page.wait_for_function(
                            """(prev) => {
                                const img = document.querySelector(
                                    '#imgCaptcha, #CaptchaImage, img[src*="aptcha"]'
                                );
                                return !img || (img.complete && img.getAttribute('src') !== prev);
                            }""",
                            arg=old_src,
                            timeout=max(1000, self._ui_settle_ms * 5),
                        )
                    except PlaywrightTimeoutError:
                        pass
                self.logger.info("Refreshed CAPTCHA image via: %s", selector)
                return
            except Exception:
                continue
        self.logger.debug("No CAPTCHA refresh button found; will rely on page reload.")

    def handle_captcha(self) -> None:
        """Solve the CAPTCHA automatically with OCR; fall back to manual entry if OCR fails."""
        selector = self.settings.captcha_selector
        if not selector:
            self.logger.info("No CAPTCHA selector configured; skipping CAPTCHA handling.")
            return

        self.page.locator(selector).wait_for(state="visible", timeout=self._timeout_ms)

        if not _ocr_dependencies_available():
            if self._allow_manual_captcha_fallback:
                self.logger.info(
                    "OCR dependencies not installed; waiting for manual CAPTCHA entry."
                )
                self._manual_captcha_fallback()
                return
            raise RuntimeError(
                "CAPTCHA OCR dependencies are missing and manual fallback is disabled."
            )

        # Wait until the CAPTCHA image has fully loaded before screenshotting.
        captcha_img_selectors = list(self.portal.captcha_image_selectors[:5])
        self._wait_for_captcha_image(captcha_img_selectors, timeout=min(self._timeout_ms, 5000))

        for attempt in range(1, self._max_captcha_attempts + 1):
            self.logger.info(
                "CAPTCHA OCR attempt %d of %d", attempt, self._max_captcha_attempts
            )
            captcha_text = self._solve_captcha_ocr()
            if captcha_text:
                captcha_input = self.page.locator(selector)
                captcha_input.fill("")
                captcha_input.fill(captcha_text)
                self.logger.info(
                    "Filled CAPTCHA input with OCR result (length=%d).", len(captcha_text)
                )
                return

            self.logger.warning(
                "CAPTCHA OCR attempt %d produced no usable text; refreshing.", attempt
            )
            self._refresh_captcha()
            self._wait_for_captcha_image(captcha_img_selectors, timeout=min(self._timeout_ms, 3000))

        if self._allow_manual_captcha_fallback:
            self.logger.warning(
                "All %d CAPTCHA OCR attempts failed; falling back to manual entry.",
                self._max_captcha_attempts,
            )
            self._manual_captcha_fallback()
        else:
            raise RuntimeError(
                f"CAPTCHA could not be solved after {self._max_captcha_attempts} OCR attempts "
                "and manual fallback is disabled."
            )

    def _wait_for_captcha_image(self, selectors: list[str], *, timeout: int) -> None:
        """Block until one of the CAPTCHA image selectors reports a fully loaded image."""
        try:
            self.page.wait_for_function(
                """(sels) => sels.some(sel => {
                    const img = document.querySelector(sel);
                    return img && img.complete && img.naturalWidth > 0
                        && img.getClientRects().length > 0;
                })""",
                arg=selectors,
                timeout=timeout,
            )
        except PlaywrightTimeoutError:
            pass

    def _manual_captcha_fallback(self) -> None:
        """Fall back to manual CAPTCHA entry when OCR fails."""
        self.logger.info("Waiting for the CAPTCHA to be entered manually in the browser.")
        (self._captcha_wait or self._wait_for_terminal_confirmation)()

    @staticmethod
    def _wait_for_terminal_confirmation() -> None:
        """Ask the operator at the terminal to press Enter when done."""
        try:
            input("Enter the CAPTCHA in the browser window, then press Enter here to continue... ")
        except EOFError as exc:
            raise RuntimeError(
                "Manual CAPTCHA entry needs an interactive terminal (for pytest, use -s)."
            ) from exc

    def submit_and_check(self) -> bool:
        """Submit the login form and determine success or failure."""
        self.ensure_credentials()
        starting_url = self.page.url

        # Skip clicking if the user already left the login page manually.
        already_navigated = bool(
            self._login_path_marker and self._login_path_marker not in self.page.url
        )

        login_button = self.page.locator(self.settings.login_button_selector).first
        if already_navigated:
            self.logger.info("User already left the login page; skipping login-button click.")
        elif login_button.is_visible():
            self.logger.info("Submitting login form.")
            try:
                login_button.click()
            except PlaywrightTimeoutError:
                if login_button.is_visible():
                    raise
                self.logger.info("Login form was submitted in the browser while clicking.")
        else:
            self.logger.info("Login button not visible; assuming already submitted.")

        success_sel = (self.settings.success_selector or "").strip()
        failure_sel = (self.settings.failure_selector or "").strip()
        err_selectors = list(self.portal.login_error_selectors)
        if failure_sel and failure_sel not in err_selectors:
            err_selectors.insert(0, failure_sel)
        error_markers = list(self.portal.login_error_markers)

        # Shared JS args — built once, passed to both wait and evaluate calls.
        js_args = {
            "startingUrl": starting_url,
            "successSelector": success_sel,
            "failureSelector": failure_sel,
            "loginMarker": self._login_path_marker,
            "errorSelectors": err_selectors,
            "errorMarkers": error_markers,
        }

        # Inline isVisible helper — defined once, referenced in both JS snippets.
        _is_visible_js = """
            const isVisible = sel => {
                if (!sel) return false;
                const el = document.querySelector(sel);
                if (!el) return false;
                const st = window.getComputedStyle(el);
                return el.getClientRects().length > 0 &&
                    st.visibility !== 'hidden' && st.display !== 'none';
            };
        """

        try:
            self.page.wait_for_function(
                f"""args => {{
                    {_is_visible_js}
                    if (isVisible(args.successSelector)) return true;
                    if (isVisible(args.failureSelector)) return true;
                    const url = window.location.href;
                    if (args.loginMarker && !url.includes(args.loginMarker)) return true;
                    if (!args.loginMarker && url !== args.startingUrl) return true;
                    for (const sel of args.errorSelectors) {{
                        const err = document.querySelector(sel);
                        if (err && err.innerText && err.innerText.trim()) return true;
                    }}
                    const body = document.body ? document.body.innerText.toLowerCase() : '';
                    return args.errorMarkers.some(m => body.includes(m));
                }}""",
                arg=js_args,
                timeout=self._timeout_ms,
            )
        except PlaywrightTimeoutError:
            pass

        outcome_eval = self.page.evaluate(
            f"""args => {{
                {_is_visible_js}
                if (isVisible(args.successSelector))
                    return {{ ok: true, reason: 'success_selector' }};
                if (isVisible(args.failureSelector)) {{
                    const el = document.querySelector(args.failureSelector);
                    return {{ ok: false, error: (el?.innerText || '').trim() || 'failure_selector' }};
                }}
                if (args.loginMarker && !window.location.href.includes(args.loginMarker))
                    return {{ ok: true, reason: 'redirected' }};
                for (const sel of args.errorSelectors) {{
                    const el = document.querySelector(sel);
                    if (el && el.innerText && el.innerText.trim())
                        return {{ ok: false, error: el.innerText.trim() }};
                }}
                const body = document.body ? document.body.innerText : '';
                const lower = body.toLowerCase();
                for (const marker of args.errorMarkers) {{
                    if (lower.includes(marker)) {{
                        const line = body.split('\\n').find(
                            l => l.toLowerCase().includes(marker)
                        ) || marker;
                        return {{ ok: false, error: line.trim() }};
                    }}
                }}
                if (!args.loginMarker && window.location.href !== args.startingUrl)
                    return {{ ok: true, reason: 'url_changed' }};
                return {{ ok: false, error: null }};
            }}""",
            js_args,
        )

        login_succeeded = bool(outcome_eval and outcome_eval.get("ok"))
        if not login_succeeded:
            err_text = outcome_eval.get("error") if isinstance(outcome_eval, dict) else None
            self.logger.warning(
                "Login unsuccessful: %s", err_text or "still on login page after submit."
            )

        outcome = "success" if login_succeeded else "failure"
        screenshot_path = self.capture_screenshot(outcome)
        self.logger.info(
            "Login outcome: %s. Screenshot: %s",
            outcome,
            screenshot_path.name if screenshot_path else "unavailable",
        )
        return login_succeeded

    def login(self, max_attempts: int | None = None) -> bool:
        """Run the login flow for the configured number of attempts."""
        if max_attempts is None:
            max_attempts = getattr(self.settings, "max_attempts", 1)
        try:
            if self._restore_session():
                return True
            for attempt in range(1, max_attempts + 1):
                self.logger.info("Login attempt %d of %d", attempt, max_attempts)
                self.open()
                self.enter_credentials()
                self.handle_captcha()
                self.ensure_credentials()
                if self.submit_and_check():
                    self._save_session()
                    return True
                still_on_login = (
                    self._login_path_marker in self.page.url
                    if self._login_path_marker
                    else self.page.locator(self.settings.username_selector).first.is_visible()
                )
                if still_on_login and attempt < max_attempts:
                    self.logger.warning("Retrying with a fresh login page and CAPTCHA.")
                else:
                    break
            return False
        except Exception:
            self.logger.exception("Login workflow raised an exception.")
            self.capture_screenshot("failure")
            raise

    def _session_owner(self) -> str:
        """Identify the site and account a saved session belongs to, without storing either."""
        raw = f"{self.settings.base_url}\n{self.settings.username}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _save_session(self) -> None:
        """Save the logged-in cookies in a per-account session file."""
        session_file = self._session_file()
        try:
            with _SESSION_WRITE_LOCK:
                session_file.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "owner": self._session_owner(),
                    "cookies": self.page.context.cookies(),
                }
                session_file.write_text(json.dumps(payload), encoding="utf-8")
                try:
                    os.chmod(session_file, 0o600)
                except OSError:
                    pass
            self.logger.info("Saved login session for reuse (%s).", session_file.name)
        except Exception:
            self.logger.exception("Could not save the login session; next run will log in again.")

    def _restore_session(self) -> bool:
        """Return True if a saved session is still active."""
        session_file = self._session_file()
        if not session_file.exists():
            return False
        try:
            payload = json.loads(session_file.read_text(encoding="utf-8"))
            if payload.get("owner") != self._session_owner() or not payload.get("cookies"):
                return False
            self.page.context.add_cookies(payload["cookies"])

            # Prefer session_check_url → vehicle_details_url → base_url (all from settings).
            check_url = (
                getattr(self.settings, "session_check_url", "")
                or getattr(self.settings, "vehicle_details_url", "")
                or self.settings.base_url
            )
            try:
                self.page.goto(check_url, wait_until="domcontentloaded", timeout=self._nav_timeout_ms)
            except PlaywrightTimeoutError:
                self.page.goto(check_url, wait_until="commit", timeout=self._nav_timeout_ms)

            try:
                self.page.wait_for_load_state("load", timeout=min(self._nav_timeout_ms, 3000))
            except PlaywrightTimeoutError:
                pass

            on_login_form = (
                (self._login_path_marker and self._login_path_marker in self.page.url)
                or self.page.locator(self.settings.username_selector).first.is_visible()
            )
            if not on_login_form:
                self.logger.info("Reused saved login session; no CAPTCHA needed.")
                return True
            self.logger.info("Saved login session has expired; logging in again.")
        except Exception:
            self.logger.exception("Could not reuse the saved login session; logging in again.")

        try:
            self.page.context.clear_cookies()
            session_file.unlink(missing_ok=True)
        except Exception:
            pass
        return False

    def capture_screenshot(self, outcome: str) -> Path | None:
        """Save a full-page screenshot for this login outcome, if possible."""
        return capture_screenshot(
            self.page,
            self.screenshots_directory,
            f"login-{outcome}",
            self.logger,
            full_page=True,
            timeout_ms=5000,
            fallback_viewport=True,
            log_success=False,
        )
