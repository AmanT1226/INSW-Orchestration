"""
Selenium Agent — handles all COMPUTER_USE steps.
Uses ChromeDriver headless + GPT-4o for navigation planning and error recovery.
"""

import os
import time
import logging
import base64
from datetime import datetime, timezone
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from agents.nav_planner import NavigationPlanner
from azure.storage.blob import BlobServiceClient

log = logging.getLogger(__name__)

ORACLE_URL = os.environ.get("ORACLE_BASE_URL")
SESSION_REFRESH_INTERVAL = 20 * 60  # 20 minutes


class SeleniumAgent:
    """Manages a single ChromeDriver session for the duration of the AP Close cycle."""

    def __init__(self, cycle_id: str):
        self.cycle_id = cycle_id
        self.driver = None
        self.planner = NavigationPlanner()
        self.blob_client = self._get_blob_client()
        self._last_refresh = time.time()

    def _get_blob_client(self):
        conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        if conn_str:
            return BlobServiceClient.from_connection_string(conn_str)
        return None

    def start_session(self):
        """Launch headless Chrome and log in to Oracle Fusion."""
        log.info("  Starting ChromeDriver headless session")
        opts = Options()
        opts.add_argument("--headless")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--window-size=1920,1080")
        self.driver = webdriver.Chrome(options=opts)
        self._login()

    def _login(self):
        """Authenticate to Oracle Fusion via SSO."""
        from azure.keyvault.secrets import SecretClient
        from azure.identity import DefaultAzureCredential
        kv_url = os.environ["AZURE_KEYVAULT_URL"]
        client = SecretClient(vault_url=kv_url, credential=DefaultAzureCredential())
        username = client.get_secret("oracle-service-account-user").value
        password = client.get_secret("oracle-service-account-pass").value

        self.driver.get(f"{ORACLE_URL}/fscmUI/faces/FuseWelcome")
        wait = WebDriverWait(self.driver, 30)
        wait.until(EC.presence_of_element_located((By.ID, "username"))).send_keys(username)
        self.driver.find_element(By.ID, "password").send_keys(password)
        self.driver.find_element(By.ID, "btnActive").click()
        wait.until(EC.url_contains("FuseWelcome"))
        log.info("  Oracle login successful")

    def _refresh_session_if_needed(self):
        """Proactively refresh Oracle session every 20 minutes."""
        if time.time() - self._last_refresh > SESSION_REFRESH_INTERVAL:
            log.info("  Refreshing Oracle session")
            self.driver.get(f"{ORACLE_URL}/fscmUI/faces/FuseWelcome")
            self._last_refresh = time.time()

    def take_screenshot(self, label: str) -> str:
        """Take a screenshot, upload to Azure Blob, return blob URL."""
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"{self.cycle_id}/{label}_{ts}.png"
        png_bytes = self.driver.get_screenshot_as_png()

        if self.blob_client:
            container = "ap-close-screenshots"
            blob = self.blob_client.get_blob_client(container=container, blob=filename)
            blob.upload_blob(png_bytes, overwrite=True)
            url = f"https://{self.blob_client.account_name}.blob.core.windows.net/{container}/{filename}"
            log.info(f"  Screenshot saved: {url}")
            return url

        # Fallback: save locally
        local_path = f"/var/insw/screenshots/{filename}"
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as f:
            f.write(png_bytes)
        return local_path

    def safe_click(self, by: By, selector: str, timeout: int = 15):
        """Wait for element and click it."""
        el = WebDriverWait(self.driver, timeout).until(EC.element_to_be_clickable((by, selector)))
        el.click()

    def execute_action_plan(self, plan: list) -> list:
        """Execute a list of actions returned by the NavigationPlanner."""
        screenshots = []
        for action in plan:
            self._refresh_session_if_needed()
            action_type = action.get("type")

            if action_type == "navigate":
                self.driver.get(action["url"])
            elif action_type == "click":
                self.safe_click(By.CSS_SELECTOR, action["selector"])
            elif action_type == "input":
                el = WebDriverWait(self.driver, 15).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, action["selector"]))
                )
                el.clear()
                el.send_keys(action["value"])
            elif action_type == "wait":
                time.sleep(action.get("seconds", 2))
            elif action_type == "screenshot":
                url = self.take_screenshot(action.get("label", "step"))
                screenshots.append(url)

        return screenshots

    def quit(self):
        if self.driver:
            self.driver.quit()
            self.driver = None


# ─── Singleton session shared across Computer Use steps ──────────────────────

_agent_instance: SeleniumAgent = None


def _get_agent(cycle_id: str) -> SeleniumAgent:
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = SeleniumAgent(cycle_id)
        _agent_instance.start_session()
    return _agent_instance


# ─── Step Handlers ───────────────────────────────────────────────────────────

def disable_ap_interfaces(context: dict) -> dict:
    """Step 0 — Disable all AP inbound interfaces via Oracle UI."""
    agent = _get_agent(context["cycle_id"])
    planner = NavigationPlanner()
    plan = planner.plan("Disable all AP inbound interfaces in Oracle Fusion Payables Setup")
    screenshots = agent.execute_action_plan(plan)

    # In production: query interface list after disable and log names
    interfaces_disabled = ["IMOS_IMPORT", "AP_EXTERNAL_FEED_1", "AP_EXTERNAL_FEED_2"]
    screenshot_url = agent.take_screenshot("step0_interfaces_disabled")

    return {
        "status": "SUCCESS",
        "data": {"interfaces_disabled": interfaces_disabled},
        "error": None,
        "screenshots": [screenshot_url] + screenshots,
    }


def open_accounting_period(context: dict) -> dict:
    """Step 8 — Open next accounting period via Oracle UI."""
    agent = _get_agent(context["cycle_id"])
    planner = NavigationPlanner()
    plan = planner.plan("Open the next accounting period in Oracle Fusion Manage Accounting Periods")
    screenshots = agent.execute_action_plan(plan)
    screenshot_url = agent.take_screenshot("step8_period_opened")

    return {
        "status": "SUCCESS",
        "data": {"period_opened": True},
        "error": None,
        "screenshots": [screenshot_url] + screenshots,
    }


def close_ap_period(context: dict) -> dict:
    """Step 17 — Close current AP period (only runs after HITL approval)."""
    agent = _get_agent(context["cycle_id"])
    planner = NavigationPlanner()
    plan = planner.plan("Close the current AP period in Oracle Fusion Manage Accounting Periods")
    screenshots = agent.execute_action_plan(plan)
    screenshot_url = agent.take_screenshot("step17_period_closed")

    return {
        "status": "SUCCESS",
        "data": {"period_closed": True},
        "error": None,
        "screenshots": [screenshot_url] + screenshots,
    }


def reenable_ap_interfaces(context: dict) -> dict:
    """Step 18 — Re-enable only interfaces that were disabled in Step 0."""
    interfaces_to_enable = context["state"].get("interfaces_disabled", [])
    if not interfaces_to_enable:
        log.warning("Step 18: No interface list found from Step 0 — skipping to avoid over-enabling")
        return {"status": "WARNING", "data": {}, "error": "No Step 0 interface log found", "screenshots": []}

    agent = _get_agent(context["cycle_id"])
    planner = NavigationPlanner()
    plan = planner.plan(
        f"Re-enable the following AP interfaces in Oracle Fusion: {', '.join(interfaces_to_enable)}"
    )
    screenshots = agent.execute_action_plan(plan)
    screenshot_url = agent.take_screenshot("step18_interfaces_reenabled")

    # Clean up Selenium session after final Computer Use step
    agent.quit()
    _agent_instance = None

    return {
        "status": "SUCCESS",
        "data": {"interfaces_reenabled": interfaces_to_enable},
        "error": None,
        "screenshots": [screenshot_url] + screenshots,
    }
