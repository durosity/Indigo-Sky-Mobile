#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sky Mobile Indigo Plugin
Monitors Sky Mobile account data including SIM allowances, piggybank balance, and billing.
"""

import indigo
import json
import time
import threading
import requests
import re
from datetime import datetime

###############################################################################
# Constants
###############################################################################

PLUGIN_ID       = "com.durosity.indigoplugin.skymobile"
PLUGIN_VERSION  = "2.00.0"

SKYPORT_URL     = "https://skyport.sky.com/"
LOGIN_URL       = "https://www.sky.com/sign-in"
SKY_BASE_URL    = "https://www.sky.com"

# These API tokens are baked into Sky's JS bundles and are not user-specific.
# The mysky/account pages use this token.
API_TOKEN       = "658daf80-802c-013a-b7e5-624adf4e86a6"
API_TOKEN_HOME  = "b7fc89aa-1040-49b4-97b3-38ebe9456531"

BASE_HEADERS = {
    "Accept":                   "application/json",
    "Accept-Language":          "en-GB",
    "apollographql-client-name": "ApolloClient",
    "apollographql-client-version": "3.x.x",
    "Cache-Control":            "no-cache",
    "Content-Type":             "application/json",
    "Origin":                   "https://www.sky.com",
    "Pragma":                   "no-cache",
    "Referer":                  "https://www.sky.com/",
    "Sec-Fetch-Dest":           "empty",
    "Sec-Fetch-Mode":           "cors",
    "Sec-Fetch-Site":           "same-site",
    "sky-domain":               "service",
    "sky-sales-version":        "2",
    "User-Agent":               "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15",
    "x-api-token":              API_TOKEN,
    "x-sky-optimizely-end-user-id": "184f67b78dcb0e0e8f99fab0dfa51e96",
}

# GraphQL query — fetches everything we need in one call
GQL_GET_HUB_DATA = """query GetHubData($skipBreaches: Boolean = true) {
  mobile {
    account {
      id
      status { primary secondary __typename }
      territory
      withinFirstBillingMonth
      piggybank {
        hasEnoughDataToRoll
        currentBalance
        __typename
      }
      daysUntilAllowancesReset
      __typename
    }
    plans {
      id
      friendlyName
      fulfilmentRoute
      phoneNumber
      status { primary secondary tertiary __typename }
      dataPlans {
        id
        baseAllowance
        contract { duration __typename }
        __typename
      }
      addons {
        id
        status { primary __typename }
        catalogueIdentifier
        propositionName
        __typename
      }
      usage {
        data {
          used
          remaining
          percentageUsed
          percentageRemaining
          totalDataAvailable
          __typename
        }
        callsAndTexts {
          international { spent __typename }
          __typename
        }
        __typename
      }
      consumption @skip(if: $skipBreaches) {
        data {
          allBillingPeriods(numberOfPeriods: 1) {
            isCurrent
            hasAFairUsagePolicyBeenBreached
            __typename
          }
          __typename
        }
        __typename
      }
      flags {
        isWithinFirstMonthOfPlan
        hasLowData
        hasInternationalUsageWithoutSaverAddon
        hasPendingPortOutRequest
        isAwaitingDiscoveryActivation
        __typename
      }
      linkedDevice { model __typename }
      __typename
    }
    devices(category: [PHONE, TABLET_LAPTOP, UNKNOWN]) {
      id
      category
      status { secondary __typename }
      characteristics { model colour storageCapacity __typename }
      flags {
        hasUnsignedCreditAgreement
        isWithinCoolingOffPeriod
        hasBeenGraded
        isFindMyDeviceEnabled
        hasSwapInProgress
        __typename
      }
      swap {
        isEligible
        window
        status
        gradingDetails { valuationOutcome __typename }
        __typename
      }
      images { primary { url __typename } __typename }
      fulfilmentRoute
      __typename
    }
    accessories {
      id
      status { primary secondary tertiary __typename }
      characteristics { colour manufacturer model __typename }
      purchaseMethod
      fulfilmentRoute
      creditAgreement { agreementNumber __typename }
      flags { hasUnsignedCreditAgreement isWithinCoolingOffPeriod __typename }
      images {
        primary { url __typename }
        thumbnail { url __typename }
        __typename
      }
      __typename
    }
    __typename
  }
  me {
    personalDetails {
      firstName
      __typename
    }
    billingAccount(type: mobile) {
      predictedBills(nextBill: true) {
        total
        fromDate
        firstBillIssued
        paymentDueDate
        __typename
      }
      __typename
    }
    __typename
  }
}"""

# Experiments query — must be sent alongside GetHubData
GQL_EXPERIMENTS = """query experiments($project: Project!, $experimentNames: [String!]!, $audience: ExperimentsInputAudience) {
  experimentation {
    experiments(input: {project: $project, experimentNames: $experimentNames, audience: $audience}) {
      experimentName
      decision
      variables {
        key
        ... on StringValue { stringValue: value __typename }
        ... on BooleanValue { booleanValue: value __typename }
        ... on IntegerValue { intValue: value __typename }
        ... on FloatValue { floatValue: value __typename }
        __typename
      }
      __typename
    }
    __typename
  }
}"""

# GraphQL mutation for rolling piggybank data to a SIM
GQL_ROLL_DATA = """mutation RollDataToPlan($accountNumber: String!, $id: String!, $amount: String!) {
  mobile(accountNumber: $accountNumber) {
    account {
      piggybank {
        rollDataToPlan(id: $id, amount: $amount) {
          success
          __typename
        }
        __typename
      }
      __typename
    }
    __typename
  }
}"""


###############################################################################
# Sky API Client
###############################################################################

class SkyClient:
    """Handles authentication and API calls to Sky's GraphQL endpoint."""

    # Cookie names that form the session
    SESSION_COOKIE_NAMES = [
        "skyCEsidmesso01",
        "skyCEsidsso01",
        "skySSO",
        "un",
        "skyCEsidismesso01",
        "__Secure-skyCEdtsid",
        "__Secure-skyidsessionstate",
        "OXdL266b",
    ]

    def __init__(self, plugin, account_dev):
        self.plugin      = plugin
        self.account_dev = account_dev
        self.session     = requests.Session()
        self._pw_context = None  # playwright browser context (kept alive for API calls)
        self._pw_browser = None
        self._pw_instance = None
        self._restore_cookies()

    def _props(self):
        """Return plugin props, falling back to ownerProps if pluginProps is empty."""
        props = self.account_dev.pluginProps
        if not props or not props.get("username"):
            try:
                owner = self.account_dev.ownerProps
                if PLUGIN_ID in owner:
                    return owner[PLUGIN_ID]
            except Exception:
                pass
        return props

    def _log_level(self):
        """Return current log level: error, minimal, normal, debug."""
        props = self._props()
        # Legacy support for old debugEnabled checkbox
        if props.get("debugEnabled", False):
            return "debug"
        return props.get("logLevel", "normal")

    def _log(self, msg, is_debug=False, is_minimal=False):
        """Log a message according to current log level.
        is_debug=True  — only shown at debug level
        is_minimal=True — shown at minimal, normal and debug levels
        otherwise      — shown at normal and debug levels
        """
        level = self._log_level()
        prefix = f"[{self.account_dev.name}] "

        if level == "error":
            return  # errors logged separately via isError=True
        if level == "minimal":
            if not is_minimal:
                return
            indigo.server.log(prefix + msg, type="Sky Mobile")
        elif level == "normal":
            if is_debug:
                return
            indigo.server.log(prefix + msg, type="Sky Mobile")
        elif level == "debug":
            if is_debug:
                indigo.server.log(prefix + msg, type="Sky Mobile Debug")
            else:
                indigo.server.log(prefix + msg, type="Sky Mobile")

    def _restore_cookies(self):
        """Restore cached session cookies from device props."""
        props = self._props()
        cookie_json = props.get("cachedCookies", "")
        if cookie_json:
            try:
                cookies = json.loads(cookie_json)
                for name, value in cookies.items():
                    self.session.cookies.set(name, value, domain=".sky.com")
                self._log("Restored cached session cookies", is_debug=True)
            except Exception as e:
                self._log(f"Could not restore cookies: {e}", is_debug=True)

    def _save_cookies(self):
        """Persist session cookies to device props."""
        cookies = {}
        for cookie in self.session.cookies:
            if cookie.name in self.SESSION_COOKIE_NAMES:
                cookies[cookie.name] = cookie.value
        if cookies:
            try:
                props = self.account_dev.pluginProps.to_mutable_copy()
            except AttributeError:
                props = indigo.Dict(self.account_dev.pluginProps)
            props["cachedCookies"] = json.dumps(cookies)
            self.account_dev.replacePluginPropsOnServer(props)
            self._log(f"Saved {len(cookies)} session cookies", is_debug=True)

    def _clear_cookies(self):
        """Clear cached session cookies to force a fresh login."""
        self.session.cookies.clear()
        self._pw_context = None
        if self._pw_browser:
            try:
                self._pw_browser.close()
            except Exception:
                pass
            self._pw_browser = None
        if self._pw_instance:
            try:
                self._pw_instance.stop()
            except Exception:
                pass
            self._pw_instance = None
        try:
            props = self.account_dev.pluginProps.to_mutable_copy()
        except AttributeError:
            props = indigo.Dict(self.account_dev.pluginProps)
        props["cachedCookies"] = ""
        self.account_dev.replacePluginPropsOnServer(props)
        self._log("Cleared cached cookies", is_debug=True)

    def _has_valid_session(self):
        """Check if we have the full set of session cookies needed for GraphQL."""
        cookie_names = [c.name for c in self.session.cookies]
        required = ["skyCEsidmesso01", "skySSO", "un"]
        has_all = all(r in cookie_names for r in required)
        self._log(f"Session check — have: {cookie_names}, need: {required}, valid: {has_all}", is_debug=True)
        return has_all

    def login(self):
        """
        Authenticate via a headless Chromium browser (playwright).
        This correctly handles Sky's JavaScript-heavy SSO flow and
        Akamai bot-detection headers automatically.
        """
        props    = self._props()
        username = props.get("username", "").strip()
        password = props.get("password", "").strip()

        if not username or not password:
            self._log("No credentials configured — cannot log in")
            return False

        # Check playwright/chromium is available
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self._log(
                "Headless browser not yet installed. "
                "Please go to Plugins menu > Sky Mobile > "
                "Install Headless Browser (first time setup), "
                "then wait for the 'installed successfully' message before retrying."
            )
            return False

        self._log("Attempting headless browser login...")
        # Use channel="chrome" if available to use the real installed Chrome
        # which bypasses Akamai bot detection more reliably
        use_channel = None
        try:
            import shutil
            if shutil.which("google-chrome") or shutil.which("chrome"):
                use_channel = "chrome"
        except Exception:
            pass

        try:
            pw = sync_playwright().start()
            try:
                browser = pw.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    locale="en-GB",
                    timezone_id="Europe/London",
                    viewport={"width": 1280, "height": 800},
                    device_scale_factor=2,
                    has_touch=False,
                    java_script_enabled=True,
                    extra_http_headers={
                        "Accept-Language": "en-GB,en;q=0.9",
                    },
                )

                # Apply playwright-stealth to mask all automation signals
                try:
                    from playwright_stealth import stealth_sync
                    page = context.new_page()
                    stealth_sync(page)
                    self._log("playwright-stealth applied", is_debug=True)
                except ImportError:
                    self._log("playwright-stealth not installed — bot detection may trigger", is_debug=True)
                    page = context.new_page()

                # Additional manual masking
                context.add_init_script("""
                    // Remove webdriver flag
                    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                    delete navigator.__proto__.webdriver;

                    // Fake plugins
                    Object.defineProperty(navigator, 'plugins', {
                        get: () => { const arr = [1,2,3,4,5]; arr.item = i => arr[i]; return arr; }
                    });
                    Object.defineProperty(navigator, 'mimeTypes', {
                        get: () => { const arr = []; arr.item = i => arr[i]; return arr; }
                    });

                    // Set language
                    Object.defineProperty(navigator, 'languages', { get: () => ['en-GB', 'en'] });

                    // Chrome runtime
                    window.chrome = {
                        runtime: {
                            connect: () => {},
                            sendMessage: () => {},
                        },
                        loadTimes: () => {},
                        csi: () => {},
                        app: {},
                    };

                    // Permissions
                    const originalQuery = window.navigator.permissions.query;
                    window.navigator.permissions.query = (params) =>
                        params.name === 'notifications'
                            ? Promise.resolve({ state: Notification.permission })
                            : originalQuery(params);
                """)
                # Navigate directly to id.sky.com — www.sky.com/sign-in doesn't
                # redirect correctly in headless mode
                self._log("Loading Sky sign-in page...", is_debug=True)
                page.goto("https://id.sky.com/", wait_until="networkidle", timeout=30000)

                # Wait for page to settle
                page.wait_for_load_state("networkidle", timeout=20000)
                current_url = page.url
                self._log(f"Sign-in page URL: {current_url}", is_debug=True)

                # Dismiss cookie/consent dialog if present — it blocks all clicks
                try:
                    # Try clicking accept/dismiss buttons inside the consent iframe
                    consent_frame = None
                    for frame in page.frames:
                        if "privacy-mgmt.com" in frame.url or "sp_message" in frame.name:
                            consent_frame = frame
                            break
                    if consent_frame:
                        self._log("Consent iframe found — dismissing...", is_debug=True)
                        for selector in [
                            "button:has-text('Accept')",
                            "button:has-text('Accept all')",
                            "button:has-text('Agree')",
                            "button:has-text('OK')",
                            "button:has-text('Got it')",
                            "button:has-text('Continue')",
                            "button:has-text('Reject')",
                            "button:has-text('Reject all')",
                        ]:
                            try:
                                if consent_frame.is_visible(selector):
                                    consent_frame.click(selector)
                                    self._log(f"Dismissed consent via: {selector}", is_debug=True)
                                    page.wait_for_timeout(1000)
                                    break
                            except Exception:
                                continue
                    else:
                        # Try dismissing on main page
                        for selector in [
                            "#sp_message_container_1326011 button",
                            "[id*=sp_message] button",
                            "button:has-text('Accept all')",
                            "button:has-text('Accept')",
                        ]:
                            try:
                                if page.is_visible(selector):
                                    page.click(selector, force=True)
                                    self._log(f"Dismissed consent on page via: {selector}", is_debug=True)
                                    page.wait_for_timeout(1000)
                                    break
                            except Exception:
                                continue
                except Exception as e:
                    self._log(f"Consent dismissal error: {e}", is_debug=True)

                # Also set consent cookies directly to prevent dialog appearing
                context.add_cookies([
                    {"name": "consentUUID", "value": "consent-accepted", "domain": ".sky.com", "path": "/"},
                    {"name": "_sp_v1_consent", "value": "1!1!1!1!1!1", "domain": ".id.sky.com", "path": "/"},
                    {"name": "_sp_su", "value": "true", "domain": ".id.sky.com", "path": "/"},
                ])

                # Log inputs for debugging
                inputs = page.query_selector_all("input")
                for inp in inputs:
                    try:
                        itype = inp.get_attribute("type") or "?"
                        iname = inp.get_attribute("name") or "?"
                        iid   = inp.get_attribute("id") or "?"
                        self._log(f"Found input: type={itype} name={iname} id={iid}", is_debug=True)
                    except Exception:
                        pass

                self._log("Filling credentials...", is_debug=True)

                # Wait for any visible input
                page.wait_for_selector("input", timeout=15000)

                # Fill the identifier field — use JS eval as fallback if overlay persists
                filled_user = False
                for selector in ["input[name=identifier]", "#identifier"]:
                    try:
                        el = page.query_selector(selector)
                        if el:
                            # Try JS-based fill to bypass any overlay
                            page.evaluate(f"""
                                var el = document.querySelector('{selector}');
                                if (el) {{
                                    el.focus();
                                    el.value = '';
                                    var nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                                    nativeInputValueSetter.call(el, '{username}');
                                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                                }}
                            """)
                            page.wait_for_timeout(300)
                            self._log(f"JS-filled username into {selector}", is_debug=True)
                            filled_user = True
                            break
                    except Exception as e:
                        self._log(f"Username JS fill {selector} failed: {e}", is_debug=True)
                        continue

                if not filled_user:
                    self._log("Could not find username field", is_debug=True)

                # Small human-like delay before submitting
                page.wait_for_timeout(800)
                # Press Enter to submit the identifier form
                page.keyboard.press("Enter")
                page.wait_for_timeout(2000)
                page.wait_for_load_state("networkidle", timeout=10000)
                self._log(f"Pressed Enter on identifier field, URL: {page.url}", is_debug=True)

                # If Enter didn't work, try clicking submit button
                if "id.sky.com" in page.url:
                    for selector in [
                        "button[type=submit]",
                        "button:has-text('Continue')",
                        "button:has-text('Next')",
                        "button:has-text('Sign in')",
                    ]:
                        try:
                            el = page.query_selector(selector)
                            if el:
                                self._log(f"Button found: {selector}, disabled={el.get_attribute('disabled')}", is_debug=True)
                                el.scroll_into_view_if_needed()
                                el.click(force=True)
                                page.wait_for_timeout(2000)
                                page.wait_for_load_state("networkidle", timeout=10000)
                                self._log(f"Clicked: {selector}, URL now: {page.url}", is_debug=True)
                                break
                        except Exception as e:
                            self._log(f"Button click error {selector}: {e}", is_debug=True)
                            continue

                # Log inputs again after potential step transition
                page.wait_for_load_state("networkidle", timeout=10000)
                self._log(f"URL after continue: {page.url}", is_debug=True)
                inputs = page.query_selector_all("input")
                for inp in inputs:
                    try:
                        itype = inp.get_attribute("type") or "?"
                        iname = inp.get_attribute("name") or "?"
                        iid   = inp.get_attribute("id") or "?"
                        self._log(f"Post-continue input: type={itype} name={iname} id={iid}", is_debug=True)
                    except Exception:
                        pass

                # Human-like pause before filling password
                page.wait_for_timeout(600)
                # Fill password
                filled_pass = False
                for selector in [
                    "input[type=password]",
                    "input[name=password]",
                    "#password",
                    "input[autocomplete=current-password]",
                ]:
                    try:
                        if page.is_visible(selector):
                            page.click(selector)
                            page.wait_for_timeout(300)
                            page.type(selector, password, delay=80)
                            self._log(f"Typed password into {selector}", is_debug=True)
                            filled_pass = True
                            break
                    except Exception:
                        continue

                if not filled_pass:
                    # Wait a bit longer in case password step loads slowly
                    try:
                        page.wait_for_selector("input[type=password]", timeout=15000)
                        page.click("input[type=password]")
                        page.wait_for_timeout(300)
                        page.type("input[type=password]", password, delay=80)
                        self._log("Typed password (delayed)", is_debug=True)
                        filled_pass = True
                    except Exception as e:
                        self._log(f"Password field not found: {e}", is_debug=True)
                        # Log current URL and inputs to help diagnose
                        self._log(f"URL when password failed: {page.url}", is_debug=True)
                        for inp in page.query_selector_all("input"):
                            try:
                                self._log(f"  input: type={inp.get_attribute('type')} name={inp.get_attribute('name')} id={inp.get_attribute('id')}", is_debug=True)
                            except Exception:
                                pass

                # Human-like pause before submitting password
                page.wait_for_timeout(700)
                # Submit password — press Enter on the password field
                page.keyboard.press("Enter")
                self._log("Pressed Enter to submit password", is_debug=True)
                page.wait_for_timeout(2000)

                # Also try clicking submit button as fallback
                for selector in [
                    "button[type=submit]",
                    "button:has-text('Sign in')",
                    "button:has-text('Log in')",
                    "button:has-text('Continue')",
                ]:
                    try:
                        el = page.query_selector(selector)
                        if el and el.is_visible():
                            el.click(force=True)
                            self._log(f"Clicked submit: {selector}", is_debug=True)
                            break
                    except Exception:
                        continue

                # Wait for navigation away from enter-password
                self._log("Waiting for post-login redirect...", is_debug=True)
                for _ in range(20):
                    page.wait_for_timeout(1000)
                    current_url = page.url
                    self._log(f"Current URL: {current_url}", is_debug=True)
                    if "enter-password" not in current_url:
                        break

                current_url = page.url
                self._log(f"Post-login URL: {current_url}", is_debug=True)

                # If still on id.sky.com, explicitly navigate to sky.com to
                # complete the SSO handoff and collect the skySSO/skyCE cookies
                if "id.sky.com" in current_url:
                    self._log("Completing SSO handoff to sky.com...", is_debug=True)
                    page.goto("https://www.sky.com/?authenticationStatus=ok",
                              wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(3000)
                    self._log(f"After SSO handoff URL: {page.url}", is_debug=True)

                # Harvest all cookies
                all_cookies = context.cookies()
                self._log(f"Total cookies: {len(all_cookies)}", is_debug=True)
                self._log(f"All cookie names: {[c['name'] for c in all_cookies]}", is_debug=True)

                session_cookies = [c for c in all_cookies if c["name"] in self.SESSION_COOKIE_NAMES]
                self._log(f"Session cookies found: {[c['name'] for c in session_cookies]}", is_debug=True)

                if session_cookies:
                    for c in all_cookies:
                        domain = c.get("domain", ".sky.com")
                        if "sky.com" in domain:
                            domain = ".sky.com"
                        self.session.cookies.set(c["name"], c["value"], domain=domain)
                    self._save_cookies()

                    # Make GraphQL call via page.evaluate fetch()
                    # This uses the exact browser session including in-memory state
                    self._log("Testing session with in-page fetch...", is_debug=True)
                    import json as json_mod
                    try:
                        gql_payload = json_mod.dumps([
                            {"operationName": "experiments", "variables": {"project": "MOBILE", "experimentNames": ["sim_activation_uk_bypass_enabled"], "audience": {"attributes": {}, "populators": []}}, "query": GQL_EXPERIMENTS},
                            {"operationName": "experiments", "variables": {"project": "MOBILE", "experimentNames": ["buy_and_mix_extended_contracts_enabled"], "audience": {"attributes": {"context": "GBR"}, "populators": []}}, "query": GQL_EXPERIMENTS},
                            {"operationName": "experiments", "variables": {"project": "MOBILE", "experimentNames": ["product_settings_mobile_harmonised_swap_enabled"], "audience": {"attributes": {"context": "GBR"}, "populators": []}}, "query": GQL_EXPERIMENTS},
                            {"operationName": "GetHubData", "variables": {"skipBreaches": False}, "query": GQL_GET_HUB_DATA},
                        ])
                        js_result = page.evaluate(f"""async () => {{
                            const resp = await fetch('https://skyport.sky.com/', {{
                                method: 'POST',
                                headers: {{
                                    'Accept': 'application/json',
                                    'Content-Type': 'application/json',
                                    'apollographql-client-name': 'ApolloClient',
                                    'apollographql-client-version': '3.x.x',
                                    'sky-domain': 'service',
                                    'sky-sales-version': '2',
                                    'x-api-token': '658daf80-802c-013a-b7e5-624adf4e86a6',
                                }},
                                credentials: 'include',
                                body: {repr(gql_payload)},
                            }});
                            return await resp.json();
                        }}""")
                        self._log(f"In-page fetch result (first 300): {str(js_result)[:300]}", is_debug=True)

                        # Check if GetHubData (last item) has data
                        hub_data = self._extract_hub_data(js_result)
                        if hub_data:
                            self._cached_hub_data = js_result
                            self._log("Session verified — GraphQL working via in-page fetch")
                        else:
                            self._log(f"In-page fetch result: {str(js_result)[:300]}", is_debug=True)
                            self._cached_hub_data = None
                    except Exception as te:
                        self._log(f"In-page fetch error: {te}", is_debug=True)
                        self._cached_hub_data = None

                    try:
                        browser.close()
                    except Exception:
                        pass
                    try:
                        pw.stop()
                    except Exception:
                        pass

                    self._log(f"Headless login successful — {len(session_cookies)} session cookies obtained")
                    return True
                else:
                    if "sign-in" in current_url or "id.sky.com" in current_url:
                        self._log("Login failed — still on sign-in page. Check credentials.")
                    else:
                        self._log("Login completed but no session cookies found")
                    try:
                        browser.close()
                    except Exception:
                        pass
                    try:
                        pw.stop()
                    except Exception:
                        pass
                    return False

            except Exception as e:
                try:
                    pw.stop()
                except Exception:
                    pass
                raise

        except Exception as e:
            self._log(f"Headless login error: {e}")
            return False

    def inject_cookies_from_string(self, cookie_string):
        """
        Parse a Cookie header string (as copied from DevTools) and store
        the session-relevant cookies. Returns count of session cookies found.
        """
        count = 0
        for part in cookie_string.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            name, _, value = part.partition("=")
            name  = name.strip()
            value = value.strip()
            if name in self.SESSION_COOKIE_NAMES:
                self.session.cookies.set(name, value, domain=".sky.com")
                count += 1
            # Also set non-session cookies that Sky needs
            elif name in ("_abck", "bm_sz", "bm_sv", "ak_bmsc", "geo", "countryAKA"):
                self.session.cookies.set(name, value, domain=".sky.com")
        if count > 0:
            self._save_cookies()
            self._log(f"Injected {count} session cookies successfully")
        return count

    def _graphql(self, payload, retry_login=True):
        """POST a GraphQL payload to skyport.
        Uses requests session; falls back to fresh headless login with in-page fetch.
        """
        return self._graphql_via_requests(payload, retry_login)

    def _graphql_via_playwright(self, payload, retry_login=True):
        """Make GraphQL call using the stored playwright browser context."""
        import json as json_mod
        headers = {k: v for k, v in BASE_HEADERS.items()}
        headers.pop("Accept-Encoding", None)  # playwright handles encoding

        resp = self._pw_context.request.post(
            SKYPORT_URL,
            data=json_mod.dumps(payload),
            headers=headers,
        )
        self._log(f"GraphQL response (playwright): {resp.status}", is_debug=True)

        data = resp.json()
        self._log(f"GraphQL body (first 500): {str(data)[:500]}", is_debug=True)

        if resp.status in (401, 403):
            if retry_login:
                self._clear_cookies()
                if self.login():
                    return self._graphql_via_playwright(payload, retry_login=False)
            raise Exception("Authentication failed")

        # Detect auth errors
        if isinstance(data, list) and data:
            errors = data[0].get("errors", [])
            for err in errors:
                msg = err.get("message", "")
                cause = err.get("cause", {}) if isinstance(err.get("cause"), dict) else {}
                is_auth_error = (
                    "undefined" in msg or
                    "Cannot read" in msg or
                    "session.timed.out" in str(cause.get("errorCodes", [])) or
                    "not authenticated" in msg.lower() or
                    "unauthori" in msg.lower()
                )
                if is_auth_error:
                    self._log("Session expired — re-logging in...", is_debug=True)
                    if retry_login:
                        self._clear_cookies()
                        if self.login():
                            return self._graphql_via_playwright(payload, retry_login=False)
                    raise Exception(f"Authentication failed: {msg}")

        return data

    def _graphql_via_requests(self, payload, retry_login=True):
        """Make GraphQL call using requests session."""
        headers = dict(BASE_HEADERS)
        try:
            resp = self.session.post(
                SKYPORT_URL,
                json=payload,
                headers=headers,
                timeout=30,
            )
            self._log(f"GraphQL response (requests): {resp.status_code}", is_debug=True)
            self._log(f"Cookies sent: {[c.name for c in self.session.cookies]}", is_debug=True)

            if resp.status_code in (401, 403):
                self._log("Session expired (401/403) — re-logging in...", is_debug=True)
                if retry_login:
                    self._clear_cookies()
                    if self.login():
                        # login() caches result via in-page fetch — return raw for extraction
                        return self._graphql_via_requests(payload, retry_login=False)
                raise Exception("Authentication failed")

            resp.raise_for_status()
            data = resp.json()
            self._log(f"GraphQL body (first 500): {str(data)[:500]}", is_debug=True)

            if isinstance(data, list) and data:
                errors = data[0].get("errors", [])
                for err in errors:
                    msg = err.get("message", "")
                    cause = err.get("cause", {}) if isinstance(err.get("cause"), dict) else {}
                    is_auth_error = (
                        "undefined" in msg or
                        "Cannot read" in msg or
                        "session.timed.out" in str(cause.get("errorCodes", [])) or
                        "not authenticated" in msg.lower() or
                        "unauthori" in msg.lower()
                    )
                    if is_auth_error:
                        self._log("Session expired — re-logging in...", is_debug=True)
                        if retry_login:
                            self._clear_cookies()
                            if self.login():
                                return self._graphql_via_requests(payload, retry_login=False)
                        raise Exception(f"Authentication failed: {msg}")

            return data

        except requests.RequestException as e:
            self._log(f"API request error: {e}")
            raise

    def get_hub_data(self):
        """Fetch the main hub data (plans, account, billing)."""
        # Use cached result from login test if available
        if hasattr(self, "_cached_hub_data") and self._cached_hub_data is not None:
            self._log("Using cached hub data from login test", is_debug=True)
            cached = self._cached_hub_data
            self._cached_hub_data = None
            return self._extract_hub_data(cached)

        # Must be sent as a batch with experiments queries — Sky requires it
        payload = [
            {
                "operationName": "experiments",
                "variables": {"project": "MOBILE", "experimentNames": ["sim_activation_uk_bypass_enabled"], "audience": {"attributes": {}, "populators": []}},
                "query": GQL_EXPERIMENTS,
            },
            {
                "operationName": "experiments",
                "variables": {"project": "MOBILE", "experimentNames": ["buy_and_mix_extended_contracts_enabled"], "audience": {"attributes": {"context": "GBR"}, "populators": []}},
                "query": GQL_EXPERIMENTS,
            },
            {
                "operationName": "experiments",
                "variables": {"project": "MOBILE", "experimentNames": ["product_settings_mobile_harmonised_swap_enabled"], "audience": {"attributes": {"context": "GBR"}, "populators": []}},
                "query": GQL_EXPERIMENTS,
            },
            {
                "operationName": "GetHubData",
                "variables": {"skipBreaches": False},
                "query": GQL_GET_HUB_DATA,
            },
        ]
        result = self._graphql(payload)
        data = self._extract_hub_data(result)
        return data

    def _extract_hub_data(self, result):
        """Extract GetHubData result from a batch response."""
        if isinstance(result, list):
            for item in result:
                if isinstance(item, dict):
                    data = item.get("data", {})
                    if data and "mobile" in data:
                        return data
            # Fallback — last item
            if result:
                last = result[-1]
                if isinstance(last, dict):
                    return last.get("data", {})
        elif isinstance(result, dict):
            return result.get("data", {})
        return {}

    def roll_data(self, plan_id, amount_gb, account_number):
        """Roll piggybank data to a specific SIM plan via in-page fetch."""
        import json as _json
        payload = _json.dumps([{
            "operationName": "RollDataToPlan",
            "variables": {
                "accountNumber": str(account_number),
                "id":            str(plan_id),
                "amount":        f"{amount_gb}GB",
            },
            "query": GQL_ROLL_DATA,
        }])

        # Try in-page fetch via a fresh browser session (shares TLS/auth state)
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            try:
                browser = pw.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    locale="en-GB",
                )
                # Inject saved cookies — sanitise names for playwright
                # __Secure- prefixed cookies must be set with secure=True
                cookies_to_set = []
                for cookie in self.session.cookies:
                    name = cookie.name
                    entry = {
                        "name":   name,
                        "value":  cookie.value,
                        "domain": ".sky.com",
                        "path":   "/",
                    }
                    if name.startswith("__Secure-") or name.startswith("__Host-"):
                        entry["secure"] = True
                    cookies_to_set.append(entry)
                if cookies_to_set:
                    context.add_cookies(cookies_to_set)

                page = context.new_page()
                page.goto("https://www.sky.com/productsettings/mobile/piggybank?intent=rolldata", wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2000)
                self._log(f"Roll page URL: {page.url}", is_debug=True)

                js_result = page.evaluate(f"""async () => {{
                    const resp = await fetch('https://skyport.sky.com/', {{
                        method: 'POST',
                        headers: {{
                            'Accept': 'application/json',
                            'Content-Type': 'application/json',
                            'apollographql-client-name': 'ApolloClient',
                            'apollographql-client-version': '3.x.x',
                            'sky-domain': 'service',
                            'sky-sales-version': '2',
                            'x-api-token': '658daf80-802c-013a-b7e5-624adf4e86a6',
                            'Referer': 'https://www.sky.com/',
                            'Origin': 'https://www.sky.com',
                        }},
                        credentials: 'include',
                        body: {repr(payload)},
                    }});
                    const text = await resp.text();
                    try {{ return JSON.parse(text); }}
                    catch(e) {{ return {{'_raw': text.substring(0, 500)}}; }}
                }}""")
                browser.close()
                pw.stop()
                self._log(f"Roll data in-page FULL result: {str(js_result)[:500]}", is_debug=True)
                if isinstance(js_result, list):
                    js_result = js_result[0]
                return js_result.get("data", {})
            except Exception as e:
                try:
                    pw.stop()
                except Exception:
                    pass
                raise
        except Exception as e:
            self._log(f"Roll data playwright error: {e} — falling back to requests")
            # Fallback to requests
            payload_obj = [{
                "operationName": "RollDataToPlan",
                "variables": {
                    "accountNumber": str(account_number),
                    "id":            str(plan_id),
                    "amount":        f"{amount_gb}GB",
                },
                "query": GQL_ROLL_DATA,
            }]
            result = self._graphql(payload_obj)
            if isinstance(result, list):
                result = result[0]
            return result.get("data", {})


###############################################################################
# Helpers
###############################################################################

def parse_data_to_mb(value_str):
    """Convert a data string like '4.41GB', '100MB', '500KB' to integer megabytes."""
    if not value_str:
        return 0
    import re
    match = re.match(r"([0-9.]+)\s*(GB|MB|KB|TB)", str(value_str).strip(), re.I)
    if not match:
        return 0
    amount = float(match.group(1))
    unit   = match.group(2).upper()
    if unit == "TB":
        return int(amount * 1024 * 1024)
    elif unit == "GB":
        return int(amount * 1024)
    elif unit == "MB":
        return int(amount)
    elif unit == "KB":
        return max(1, int(amount / 1024))
    return 0


###############################################################################
# Plugin Class
###############################################################################

class Plugin(indigo.PluginBase):

    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs):
        super().__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs)
        self.debug         = False
        self._clients      = {}   # accountDevId -> SkyClient
        self._timers       = {}   # accountDevId -> threading.Timer
        self._lock         = threading.Lock()

    ###########################################################################
    # Logging helpers
    ###########################################################################

    def _log_for_dev(self, dev, msg, is_debug=False, is_minimal=False, is_error=False):
        """Log respecting the account device's log level setting."""
        if is_error:
            indigo.server.log(f"[{dev.name}] {msg}", type="Sky Mobile", isError=True)
            return
        # Get log level from device props
        props = dev.pluginProps
        if not props or not props.get("logLevel"):
            try:
                owner = dev.ownerProps
                if PLUGIN_ID in owner:
                    props = owner[PLUGIN_ID]
            except Exception:
                pass
        level = props.get("logLevel", "normal")
        if props.get("debugEnabled", False):
            level = "debug"

        if level == "error":
            return
        if level == "minimal" and not is_minimal:
            return
        if level == "normal" and is_debug:
            return

        log_type = "Sky Mobile Debug" if is_debug else "Sky Mobile"
        indigo.server.log(f"[{dev.name}] {msg}", type=log_type)

    ###########################################################################
    # Indigo lifecycle
    ###########################################################################

    def startup(self):
        indigo.server.log(f"Sky Mobile plugin v{PLUGIN_VERSION} starting up", type="Sky Mobile")

    def shutdown(self):
        for dev_id, timer in self._timers.items():
            timer.cancel()
        indigo.server.log("Sky Mobile plugin shut down", type="Sky Mobile")

    ###########################################################################
    # Device lifecycle
    ###########################################################################

    def deviceStartComm(self, dev):
        dev.stateListOrDisplayStateIdChanged()
        if dev.deviceTypeId == "skyAccount":
            self._start_account(dev)
        elif dev.deviceTypeId == "skyMobileSim":
            dev.stateListOrDisplayStateIdChanged()
            dev.updateStateOnServer("onOffState", False)
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOff)

    def deviceStopComm(self, dev):
        if dev.deviceTypeId == "skyAccount":
            self._cancel_timer(dev.id)
            with self._lock:
                self._clients.pop(dev.id, None)

    ###########################################################################
    # Account management
    ###########################################################################

    def _start_account(self, dev):
        with self._lock:
            client = SkyClient(self, dev)
            self._clients[dev.id] = client

        if not client._has_valid_session():
            # Check if 2FA mode is enabled — if so, don't attempt auto-login
            props = dev.pluginProps
            if not props or not props.get("twoFactorMode"):
                try:
                    owner = dev.ownerProps
                    if PLUGIN_ID in owner:
                        props = owner[PLUGIN_ID]
                except Exception:
                    pass
            if props.get("twoFactorMode", False):
                dev.updateStateOnServer("accountStatus", "2FA Mode — Update Cookies Manually")
                dev.updateStateOnServer("sessionValid", False)
                dev.updateStateOnServer("onOffState", False)
                dev.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
                indigo.server.log(
                    f"[{dev.name}] 2FA mode active — use Plugins > Sky Mobile > "
                    "Update Session Cookies Manually after logging in via browser.",
                    type="Sky Mobile"
                )
                return

            indigo.server.log(f"[{dev.name}] No session — attempting login...", type="Sky Mobile")
            if not client.login():
                dev.updateStateOnServer("accountStatus", "Login Failed — Check Credentials")
                dev.updateStateOnServer("sessionValid", False)
                dev.updateStateOnServer("onOffState", False)
                dev.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
                indigo.server.log(
                    f"[{dev.name}] Auto-login failed. "
                    "If 2FA is enabled on your Sky account, tick '2FA Mode' in the device config "
                    "and use Plugins > Sky Mobile > Update Session Cookies Manually instead.",
                    type="Sky Mobile"
                )
                return

        self._schedule_refresh(dev)

    def _get_client(self, dev_id):
        with self._lock:
            return self._clients.get(dev_id)

    def _cancel_timer(self, dev_id):
        timer = self._timers.pop(dev_id, None)
        if timer:
            timer.cancel()

    def _schedule_refresh(self, dev):
        """Schedule the next refresh based on updateFrequency prop."""
        self._cancel_timer(dev.id)
        # Do an immediate refresh first
        self._do_refresh(dev)

    def _schedule_next(self, dev):
        """Schedule the next timed refresh."""
        self._cancel_timer(dev.id)
        try:
            props = dev.pluginProps
            if not props or not props.get("updateFrequency"):
                try:
                    props = dev.ownerProps.get(PLUGIN_ID, {})
                except Exception:
                    pass
            freq_mins = int(props.get("updateFrequency", 15))
        except (ValueError, TypeError):
            freq_mins = 15
        freq_mins = max(1, freq_mins)

        timer = threading.Timer(
            freq_mins * 60,
            self._timer_fired,
            args=[dev.id],
        )
        timer.daemon = True
        timer.start()
        self._timers[dev.id] = timer

    def _timer_fired(self, dev_id):
        try:
            dev = indigo.devices[dev_id]
            self._do_refresh(dev)
        except Exception as e:
            indigo.server.log(f"Sky Mobile timer error for device {dev_id}: {e}", type="Sky Mobile", isError=True)

    def _do_refresh(self, dev):
        """Fetch fresh data from Sky and update all related devices."""
        client = self._get_client(dev.id)
        if not client:
            return

        try:
            self._log_for_dev(dev, "Refreshing Sky data...", is_debug=True)
            data = client.get_hub_data()

            if not data:
                dev.updateStateOnServer("accountStatus", "No Data")
                dev.updateStateOnServer("onOffState", False)
                dev.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
                self._schedule_next(dev)
                return

            self._log_for_dev(dev, f"Data keys: {list(data.keys()) if data else 'EMPTY'}", is_debug=True)
            self._update_account_device(dev, data)
            self._update_sim_devices(dev, data)

            # Mark session as valid after a successful call
            dev.updateStateOnServer("sessionValid", True)
            dev.updateStateOnServer("onOffState", True)
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)

        except Exception as e:
            import traceback
            indigo.server.log(f"[{dev.name}] Refresh error: {e}\n{traceback.format_exc()}", type="Sky Mobile", isError=True)
            dev.updateStateOnServer("accountStatus", f"Error: {str(e)[:60]}")
            dev.updateStateOnServer("onOffState", False)
            dev.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)

        finally:
            self._schedule_next(dev)

    ###########################################################################
    # State updaters
    ###########################################################################

    def _update_account_device(self, dev, data):
        """Push account-level states to the Sky Account device."""
        mobile = data.get("mobile") or {}
        me     = data.get("me") or {}

        account   = mobile.get("account") or {}
        piggybank = account.get("piggybank", {})
        personal  = me.get("personalDetails", {})
        billing_raw = me.get("billingAccount", {})
        # billingAccount may come back as a list or a dict
        billing = billing_raw[0] if isinstance(billing_raw, list) and billing_raw else billing_raw if isinstance(billing_raw, dict) else {}

        first_name = personal.get("firstName", "")
        STATUS_MAP = {
            "IS_ACTIVE":   "Active",
            "IS_INACTIVE": "Inactive",
            "SUSPENDED":   "Suspended",
            "UNKNOWN":     "Unknown",
        }
        raw_status = account.get("status", {}).get("primary", "UNKNOWN")
        acc_status = STATUS_MAP.get(raw_status, raw_status.replace("_", " ").title())
        piggy_bal  = piggybank.get("currentBalance", "0GB")
        piggy_roll = piggybank.get("hasEnoughDataToRoll", False)
        days_reset = account.get("daysUntilAllowancesReset", 0)

        # Billing
        bill_amount   = ""
        bill_due_date = ""
        predicted     = billing.get("predictedBills", []) if billing else []
        if predicted:
            bill_info     = predicted[0]
            raw_total     = bill_info.get("total", "")
            # total is in pence as a string — convert to pounds
            try:
                bill_amount = f"£{int(raw_total) / 100:.2f}"
            except (ValueError, TypeError):
                bill_amount = str(raw_total)
            raw_date      = bill_info.get("paymentDueDate", "")
            if raw_date:
                try:
                    dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                    bill_due_date = dt.strftime("%d %b %Y")
                except Exception:
                    bill_due_date = raw_date

        now = datetime.now().strftime("%d %b %Y %H:%M")

        combined_status = f"{acc_status} / {piggy_bal}"
        acc_id = account.get("id", "")
        dev.updateStateOnServer("accountId",       acc_id)
        dev.updateStateOnServer("firstName",       first_name)
        dev.updateStateOnServer("accountStatus",   combined_status)
        dev.updateStateOnServer("piggyBankBalance", piggy_bal)
        dev.updateStateOnServer("piggyBankHasData", piggy_roll)
        dev.updateStateOnServer("daysUntilReset",  int(days_reset) if days_reset else 0)
        dev.updateStateOnServer("billAmount",      bill_amount)
        dev.updateStateOnServer("billDueDate",     bill_due_date)
        dev.updateStateOnServer("lastUpdated",     now)

        # Cache plans in device props for SIM dropdown
        plans_data = [
            {
                "id": p.get("id", ""),
                "friendlyName": p.get("friendlyName", ""),
                "phoneNumber": p.get("phoneNumber", ""),
                "baseAllowance": (p.get("dataPlans") or [{}])[0].get("baseAllowance", "") if p.get("dataPlans") else "",
            }
            for p in mobile.get("plans", [])
        ]
        try:
            import json as _json
            # Store plans in plugin prefs keyed by account device ID
            # (device props get wiped on save, plugin prefs persist)
            prefs_key = f"cachedPlans_{dev.id}"
            self.pluginPrefs[prefs_key] = _json.dumps(plans_data)
            self._log_for_dev(dev, f"Cached {len(plans_data)} plans to plugin prefs", is_debug=True)
        except Exception as pe:
            indigo.server.log(f"[{dev.name}] Could not cache plans: {pe}", type="Sky Mobile", isError=True)

        client = self._get_client(dev.id)
        if client:
            client._log(
                f"{first_name} | Piggybank: {piggy_bal} | "
                f"Bill: {bill_amount} due {bill_due_date} | Reset in {days_reset} days",
                is_minimal=True
            )

    def _update_sim_devices(self, dev, data):
        """
        Find all Sky Mobile SIM devices linked to this account and update them.
        Matches on plan ID stored in the SIM device's pluginProps.
        """
        mobile = data.get("mobile") or {}
        plans  = mobile.get("plans") or []

        # Build a lookup of plan_id -> plan data
        plan_lookup = {p["id"]: p for p in plans}

        # Walk all SIM devices in Indigo and update matching ones
        for sim_dev in indigo.devices.iter("com.durosity.indigoplugin.skymobile.skyMobileSim"):
            sim_props   = sim_dev.pluginProps
            account_ref = str(sim_props.get("accountDeviceId", ""))
            plan_id     = sim_props.get("simPlanId", "").strip()

            if account_ref != str(dev.id):
                continue

            if not plan_id or plan_id == "none":
                # If no plan ID configured, log available plans to help user set up
                indigo.server.log(
                    f"[{sim_dev.name}] No Plan ID configured. Available plans:",
                    type="Sky Mobile"
                )
                for p in plans:
                    indigo.server.log(
                        f"  Name: {p.get('friendlyName')} | "
                        f"Number: {p.get('phoneNumber')} | "
                        f"ID: {p.get('id')}",
                        type="Sky Mobile"
                    )
                continue

            plan = plan_lookup.get(plan_id)
            if not plan:
                indigo.server.log(
                    f"[{sim_dev.name}] Plan ID '{plan_id}' not found in account. "
                    f"Check configuration.",
                    type="Sky Mobile", isError=True
                )
                sim_dev.updateStateOnServer("simStatus", "Plan Not Found")
                sim_dev.updateStateOnServer("onOffState", False)
                sim_dev.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
                continue

            self._push_sim_states(sim_dev, plan)

    def _push_sim_states(self, sim_dev, plan):
        """Update all states on a Sky Mobile SIM device from plan data."""
        status    = plan.get("status", {}).get("primary", "UNKNOWN")
        usage_raw = plan.get("usage", {})
        if isinstance(usage_raw, list):
            usage_raw = usage_raw[0] if usage_raw else {}
        usage     = usage_raw.get("data", {}) if isinstance(usage_raw, dict) else {}
        if isinstance(usage, list):
            usage = usage[0] if usage else {}
        flags     = plan.get("flags", {})
        data_plan = plan.get("dataPlans", [{}])[0] if plan.get("dataPlans") else {}

        friendly_name    = plan.get("friendlyName", "")
        phone_number     = plan.get("phoneNumber", "")
        base_allowance   = data_plan.get("baseAllowance", "")
        data_used        = usage.get("used", "")
        data_remaining   = usage.get("remaining", "")
        total_available  = usage.get("totalDataAvailable", "")
        pct_used         = usage.get("percentageUsed", 0)
        pct_remaining    = usage.get("percentageRemaining", 0)
        has_low_data     = flags.get("hasLowData", False)

        try:
            pct_used      = float(pct_used) if pct_used is not None else 0.0
            pct_remaining = float(pct_remaining) if pct_remaining is not None else 0.0
        except (ValueError, TypeError):
            pct_used      = 0.0
            pct_remaining = 0.0

        now = datetime.now().strftime("%d %b %Y %H:%M")

        data_remaining_mb = parse_data_to_mb(data_remaining)
        data_used_mb      = parse_data_to_mb(data_used)

        sim_dev.updateStateOnServer("friendlyName",       friendly_name)
        sim_dev.updateStateOnServer("phoneNumber",        phone_number)
        sim_dev.updateStateOnServer("baseAllowance",      base_allowance)
        sim_dev.updateStateOnServer("dataUsed",           data_used)
        sim_dev.updateStateOnServer("dataUsedMB",         data_used_mb)
        sim_dev.updateStateOnServer("dataRemaining",      data_remaining)
        sim_dev.updateStateOnServer("dataRemainingMB",    data_remaining_mb)
        sim_dev.updateStateOnServer("totalDataAvailable", total_available)
        sim_dev.updateStateOnServer("percentageUsed",     pct_used)
        sim_dev.updateStateOnServer("percentageRemaining", pct_remaining)
        sim_dev.updateStateOnServer("hasLowData",         has_low_data)
        sim_dev.updateStateOnServer("simStatus",          status)
        sim_dev.updateStateOnServer("lastUpdated",        now)
        sim_dev.updateStateOnServer("onOffState", status == "IS_ACTIVE")

        if status == "IS_ACTIVE":
            if has_low_data:
                sim_dev.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
            else:
                sim_dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)
        else:
            sim_dev.updateStateImageOnServer(indigo.kStateImageSel.SensorOff)
        sim_dev.stateListOrDisplayStateIdChanged()



        # Find the account device for this SIM to check log level
        try:
            account_dev_id = int(sim_dev.pluginProps.get("accountDeviceId") or
                                 sim_dev.ownerProps.get(PLUGIN_ID, {}).get("accountDeviceId", 0))
            account_dev = indigo.devices[account_dev_id]
            self._log_for_dev(account_dev,
                f"[{sim_dev.name}] {friendly_name} ({phone_number}) | "
                f"Remaining: {data_remaining} of {total_available} ({pct_remaining:.0f}%) | "
                f"{'!!! LOW DATA' if has_low_data else 'OK'}",
                is_minimal=True
            )
        except Exception:
            indigo.server.log(
                f"[{sim_dev.name}] {friendly_name} ({phone_number}) | "
                f"Remaining: {data_remaining} of {total_available} ({pct_remaining:.0f}%) | "
                f"{'!!! LOW DATA' if has_low_data else 'OK'}",
                type="Sky Mobile"
            )

    ###########################################################################
    # Actions
    ###########################################################################

    def refreshAccount(self, action):
        dev = indigo.devices[action.deviceId]
        self._do_refresh(dev)

    def rollDataToSim(self, action):
        account_dev    = indigo.devices[action.deviceId]
        client         = self._get_client(account_dev.id)
        if not client:
            indigo.server.log(f"[{account_dev.name}] No active client — cannot roll data", type="Sky Mobile", isError=True)
            return

        target_sim_id = int(action.props.get("targetSimDeviceId", 0))
        amount_gb     = int(action.props.get("amountGb", 1))

        if not target_sim_id:
            indigo.server.log("Roll Data: No target SIM device selected", type="Sky Mobile", isError=True)
            return

        try:
            target_sim = indigo.devices[target_sim_id]
        except Exception:
            indigo.server.log(f"Roll Data: Target SIM device {target_sim_id} not found", type="Sky Mobile", isError=True)
            return

        plan_id = target_sim.pluginProps.get("simPlanId", "").strip()
        if not plan_id:
            indigo.server.log(f"[{target_sim.name}] No Plan ID configured — cannot roll data", type="Sky Mobile", isError=True)
            return

        indigo.server.log(
            f"[{account_dev.name}] Rolling {amount_gb}GB to {target_sim.name} (plan {plan_id})",
            type="Sky Mobile"
        )

        try:
            account_number = account_dev.states.get("accountId", "")
            if not account_number:
                indigo.server.log(f"[{account_dev.name}] Account number not found — refresh account first", type="Sky Mobile", isError=True)
                return
            result = client.roll_data(plan_id, amount_gb, account_number)
            success = (result.get("mobile", {}) or {}).get("account", {})
            success = success.get("piggybank", {}).get("rollDataToPlan", {}).get("success", False) if success else False
            if success:
                self._log_for_dev(account_dev, f"Successfully rolled {amount_gb}GB to {target_sim.name}", is_minimal=True)
                # Wait a few seconds for Sky's backend to reflect the change
                import time
                time.sleep(5)
                self._do_refresh(account_dev)
            else:
                indigo.server.log(f"[{account_dev.name}] Roll data returned success=False", type="Sky Mobile", isError=True)
        except Exception as e:
            indigo.server.log(f"[{account_dev.name}] Roll data error: {e}", type="Sky Mobile", isError=True)

    ###########################################################################
    # Menu item handlers
    ###########################################################################

    def aboutPlugin(self, valuesDict=None, typeId=None):
        import webbrowser
        webbrowser.open("https://github.com/durosity/Indigo-Sky-Mobile")

    def installBrowser(self, valuesDict=None, typeId=None):
        """Menu item: download Chromium for headless login."""
        import subprocess
        import sys
        import threading

        def _do_install():
            import os
            indigo.server.log("Installing Chromium browser — this may take a minute...", type="Sky Mobile")
            try:
                # Playwright bundles its own Node.js runtime and CLI script
                # Use these directly — no PATH or system Python needed
                from playwright._impl._driver import compute_driver_executable
                node_exe, cli_js = compute_driver_executable()
                cmd = [node_exe, cli_js, "install", "chromium"]
                indigo.server.log(f"Running playwright via bundled Node.js", type="Sky Mobile")
                result = subprocess.run(
                    cmd,
                    capture_output=True, timeout=300,
                )
                result_stdout = result.stdout.decode("utf-8", errors="replace")
                result_stderr = result.stderr.decode("utf-8", errors="replace")
                if result.returncode == 0:
                    indigo.server.log(
                        "Chromium installed successfully. "
                        "Reload the plugin or re-enable your Sky Account device to trigger login.",
                        type="Sky Mobile"
                    )
                else:
                    indigo.server.log(
                        f"Chromium install failed: {result_stderr[:300]}",
                        type="Sky Mobile", isError=True
                    )
            except Exception as e:
                indigo.server.log(f"Chromium install error: {e}", type="Sky Mobile", isError=True)

        t = threading.Thread(target=_do_install, daemon=True)
        t.start()
        indigo.server.log("Chromium install started — watch the log for progress...", type="Sky Mobile")

    def updateCookies(self, valuesDict, typeId):
        """Menu item: paste cookie string to update session."""
        if not valuesDict:
            return True, valuesDict

        cookie_string = valuesDict.get("cookieString", "").strip()
        dev_id        = valuesDict.get("accountDeviceId", "")

        if not cookie_string:
            errors = indigo.Dict()
            errors["cookieString"] = "Please paste your Cookie header value"
            return False, valuesDict, errors

        if not dev_id:
            errors = indigo.Dict()
            errors["accountDeviceId"] = "Please select a Sky Account device"
            return False, valuesDict, errors

        try:
            dev    = indigo.devices[int(dev_id)]
            client = self._get_client(dev.id)
            if not client:
                # Device may not be started yet — start it
                client = SkyClient(self, dev)
                with self._lock:
                    self._clients[dev.id] = client

            count = client.inject_cookies_from_string(cookie_string)
            if count > 0:
                indigo.server.log(
                    f"[{dev.name}] Session cookies updated ({count} found). Refreshing...",
                    type="Sky Mobile"
                )
                self._schedule_refresh(dev)
            else:
                indigo.server.log(
                    f"[{dev.name}] No recognised session cookies found in pasted string. "
                    "Make sure you copied the full Cookie header value.",
                    type="Sky Mobile", isError=True
                )
        except Exception as e:
            indigo.server.log(f"Update cookies error: {e}", type="Sky Mobile", isError=True)

        return True, valuesDict

    def refreshAllAccounts(self, valuesDict=None, typeId=None):
        """Menu item: force refresh all Sky Account devices."""
        for dev in indigo.devices.iter("com.durosity.indigoplugin.skymobile.skyAccount"):
            self._do_refresh(dev)
        return True

    def getLogLevelList(self, filter="", values_dict=None, type_id="", target_id=0):
        return [
            ("error",   "Error — errors only"),
            ("minimal", "Minimal — refresh confirmed only"),
            ("normal",  "Normal — standard activity"),
            ("debug",   "Debug — verbose detail"),
        ]

    def getAccountDeviceList(self, filter="", values_dict=None, type_id="", target_id=0):
        """Populate account device dropdown in menu dialogs."""
        result = []
        for dev in indigo.devices.iter("com.durosity.indigoplugin.skymobile.skyAccount"):
            result.append((str(dev.id), dev.name))
        return result

    def getSimPlanList(self, filter="", values_dict=None, type_id="", target_id=0):
        """Populate SIM plan dropdown from the selected Sky Account's cached plans."""
        import json

        result = [("none", "— Select a SIM —")]

        # Determine account device ID from values_dict or target_id
        account_dev_id = ""
        if values_dict:
            account_dev_id = str(values_dict.get("accountDeviceId", "")).strip()
        if (not account_dev_id or account_dev_id == "none") and target_id:
            # Try to get account ID from the device being configured
            try:
                dev = indigo.devices[target_id]
                account_dev_id = str(
                    dev.pluginProps.get("accountDeviceId") or
                    dev.ownerProps.get(PLUGIN_ID, {}).get("accountDeviceId", "")
                ).strip()
            except Exception:
                pass

        if not account_dev_id or account_dev_id == "none":
            # Last resort — use the first account device found
            for dev in indigo.devices.iter("com.durosity.indigoplugin.skymobile.skyAccount"):
                account_dev_id = str(dev.id)
                break

        if not account_dev_id:
            return [("none", "— No Sky Account found —")]

        try:
            prefs_key = f"cachedPlans_{account_dev_id}"
            cached_plans = self.pluginPrefs.get(prefs_key, "")
            if cached_plans:
                plans = json.loads(cached_plans)
                for plan in plans:
                    label = f"{plan['friendlyName']} ({plan['phoneNumber']}) — {plan['baseAllowance']}"
                    result.append((plan['id'], label))
            else:
                result = [("none", "— Refresh account first —")]
        except Exception as e:
            result = [("none", f"— Error: {str(e)[:40]} —")]

        return result

        ###########################################################################
    # Config UI callbacks
    ###########################################################################

    def closedDeviceConfigUi(self, values_dict, user_cancelled, type_id, dev_id):
        """Trigger account refresh when a device config is saved."""
        if user_cancelled:
            return
        if type_id == "skyAccount":
            # Credentials may have changed — restart the account
            try:
                dev = indigo.devices[dev_id]
                self.deviceStopComm(dev)
                self.deviceStartComm(dev)
            except Exception as e:
                indigo.server.log(f"Error restarting account device: {e}", type="Sky Mobile", isError=True)
        elif type_id == "skyMobileSim":
            # Find the parent account and do a refresh to populate SIM states
            try:
                sim_dev = indigo.devices[dev_id]
                account_id = int(sim_dev.pluginProps.get("accountDeviceId") or
                                 sim_dev.ownerProps.get(PLUGIN_ID, {}).get("accountDeviceId", 0))
                if account_id:
                    account_dev = indigo.devices[account_id]
                    client = self._get_client(account_dev.id)
                    if client:
                        self._do_refresh(account_dev)
            except Exception as e:
                indigo.server.log(f"Error refreshing after SIM config: {e}", type="Sky Mobile", isError=True)

    def validateDeviceConfigUi(self, values_dict, type_id, dev_id):
        errors = indigo.Dict()
        if type_id == "skyAccount":
            if not values_dict.get("username", "").strip():
                errors["username"] = "Username / email is required"
            if not values_dict.get("password", "").strip():
                errors["password"] = "Password is required"
            try:
                freq = int(values_dict.get("updateFrequency", 15))
                if freq < 1:
                    errors["updateFrequency"] = "Must be at least 1 minute"
            except (ValueError, TypeError):
                errors["updateFrequency"] = "Must be a whole number"
            if values_dict.get("logLevel", "normal") not in ("error", "minimal", "normal", "debug"):
                errors["logLevel"] = "Please select a valid log level"
        elif type_id == "skyMobileSim":
            if not values_dict.get("accountDeviceId"):
                errors["accountDeviceId"] = "Please select a Sky Account device"
        return (len(errors) == 0), values_dict, errors

    def didDeviceCommPropertyChange(self, orig_dev, new_dev):
        """Restart comms if credentials or frequency changed."""
        if new_dev.deviceTypeId == "skyAccount":
            watch = ["username", "password", "updateFrequency", "logLevel"]
            for key in watch:
                if orig_dev.pluginProps.get(key) != new_dev.pluginProps.get(key):
                    return True
        return False
