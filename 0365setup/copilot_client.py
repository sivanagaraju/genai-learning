"""
M365 Copilot API Client — No Azure Required
============================================
Uses Selenium to auto-refresh token + Microsoft Graph API for fast chat calls.

Features:
  ✅ Auto token refresh every 50 minutes (headless Chrome)
  ✅ Web search toggle per message
  ✅ Large text / inline context (up to ~128K tokens)
  ✅ Smart text chunking for very large inputs
  ✅ File upload via SharePoint URL
  ✅ Local file → OneDrive upload via Selenium
  ✅ Multi-turn conversation (context preserved)
  ✅ Retry logic with exponential backoff

Requirements:
    pip install selenium requests webdriver-manager
"""

import requests
import threading
import time
import os
import json
import math
import logging
from typing import Optional

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────

GRAPH_BASE       = "https://graph.microsoft.com/beta"
COPILOT_URL      = "https://m365.cloud.microsoft/chat"
SESSION_DIR      = "./copilot_session"          # Saves login — never login again
REFRESH_EVERY    = 50 * 60                      # Refresh token every 50 minutes
MAX_INLINE_CHARS = 400_000                      # ~128K tokens ≈ 400K characters
CHUNK_SIZE       = 380_000                      # Chunk size for very large texts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger("CopilotClient")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN CLIENT CLASS
# ─────────────────────────────────────────────────────────────────────────────

class CopilotClient:
    """
    Drop-in M365 Copilot client — works purely with your M365 login.
    No Azure app registration or API keys needed.
    """

    def __init__(self, headless: bool = True):
        """
        Args:
            headless: Run Chrome in background (True = no browser window).
                      Set False on FIRST run so you can log in manually.
        """
        self.token: Optional[str] = None
        self.driver = None
        self.headless = headless
        self._lock = threading.Lock()

        log.info("🚀 Starting CopilotClient...")
        self._init_driver()
        self._refresh_token()

        # Auto-refresh token in background
        self._start_auto_refresh()

    # ─────────────────────────────────────────────
    # BROWSER + TOKEN MANAGEMENT
    # ─────────────────────────────────────────────

    def _init_driver(self):
        options = Options()
        if self.headless:
            options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1280,900")
        # ★ KEY: Saves your login session permanently
        options.add_argument(f"--user-data-dir={os.path.abspath(SESSION_DIR)}")

        service = Service(ChromeDriverManager().install())
        self.driver = webdriver.Chrome(service=service, options=options)
        self.wait = WebDriverWait(self.driver, 60)
        log.info("✅ Chrome driver initialized")

    def _refresh_token(self):
        """Navigate to Copilot and extract Bearer token from localStorage."""
        with self._lock:
            try:
                log.info("🔄 Refreshing token...")
                self.driver.get(COPILOT_URL)

                # If not logged in, wait for manual login (first time only)
                if self._needs_login():
                    log.warning("⚠️  Not logged in! Opening browser for manual login...")
                    log.warning("    Please log in and press Enter here when done.")
                    # Temporarily show window if headless
                    input("   → Press ENTER after logging in...")

                # Wait for page to fully load
                time.sleep(4)

                # Extract token from localStorage
                token = self.driver.execute_script("""
                    const keys = Object.keys(localStorage);
                    for (const key of keys) {
                        if (key.toLowerCase().includes('accesstoken')) {
                            try {
                                const val = JSON.parse(localStorage[key]);
                                if (val.secret && val.secret.startsWith('eyJ')) {
                                    return val.secret;
                                }
                            } catch(e) {}
                        }
                    }
                    // Fallback: check sessionStorage
                    const sKeys = Object.keys(sessionStorage);
                    for (const key of sKeys) {
                        if (key.toLowerCase().includes('accesstoken')) {
                            try {
                                const val = JSON.parse(sessionStorage[key]);
                                if (val.secret && val.secret.startsWith('eyJ')) {
                                    return val.secret;
                                }
                            } catch(e) {}
                        }
                    }
                    return null;
                """)

                if token:
                    self.token = token
                    log.info(f"✅ Token refreshed! (starts: {token[:30]}...)")
                else:
                    log.error("❌ Could not find token. Are you logged in?")
            except Exception as e:
                log.error(f"❌ Token refresh error: {e}")

    def _needs_login(self) -> bool:
        """Check if login page is showing."""
        try:
            return "login.microsoftonline.com" in self.driver.current_url or \
                   "login.live.com" in self.driver.current_url
        except:
            return False

    def _start_auto_refresh(self):
        """Refresh token every 50 minutes in background thread."""
        def loop():
            while True:
                time.sleep(REFRESH_EVERY)
                log.info("⏰ Auto-refreshing token...")
                self._refresh_token()

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        log.info(f"⏱️  Auto-refresh scheduled every {REFRESH_EVERY//60} minutes")

    @property
    def _headers(self) -> dict:
        if not self.token:
            raise RuntimeError("No token available. Did the login succeed?")
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    # ─────────────────────────────────────────────
    # CONVERSATION MANAGEMENT
    # ─────────────────────────────────────────────

    def new_conversation(self) -> str:
        """Start a new Copilot conversation. Returns conversation ID."""
        resp = self._post(f"{GRAPH_BASE}/copilot/conversations", json={})
        conv_id = resp["id"]
        log.info(f"💬 New conversation: {conv_id}")
        return conv_id

    # ─────────────────────────────────────────────
    # CORE ASK METHOD
    # ─────────────────────────────────────────────

    def ask(
        self,
        question: str,
        conv_id: Optional[str] = None,
        web_search: bool = True,
        context: Optional[str] = None,
        sharepoint_file_url: Optional[str] = None,
    ) -> dict:
        """
        Send a message to Copilot and get a reply.

        Args:
            question:            Your question / prompt
            conv_id:             Conversation ID (None = new conversation each time)
            web_search:          Enable Bing web grounding (default: True)
            context:             Extra text pasted inline as grounding context.
                                 Handles large text automatically via smart chunking.
            sharepoint_file_url: URL of a file in SharePoint/OneDrive to ground on.
                                 e.g. "https://yourcompany.sharepoint.com/..."

        Returns:
            dict with keys: reply, conv_id, turn_count, attributions
        """
        if not conv_id:
            conv_id = self.new_conversation()

        # Handle large context — chunk if needed
        if context and len(context) > MAX_INLINE_CHARS:
            return self._ask_chunked(question, context, conv_id, web_search)

        payload = self._build_payload(question, web_search, context, sharepoint_file_url)
        data = self._post(f"{GRAPH_BASE}/copilot/conversations/{conv_id}/chat", json=payload)

        return self._parse_response(data, conv_id)

    def _build_payload(
        self,
        question: str,
        web_search: bool,
        context: Optional[str],
        sharepoint_url: Optional[str],
    ) -> dict:
        """Build the Graph API request payload."""
        payload = {
            "message": {"text": question},
            "contextualResources": {
                "webContext": {
                    "isWebEnabled": web_search
                }
            },
        }

        # ── Inline text context ────────────────────────────────────────────
        # Pass up to ~128K tokens of text directly — no file upload needed!
        # Great for: pasting report content, code, logs, articles, etc.
        if context:
            payload["additionalContext"] = [{"text": context}]
            log.info(f"📄 Context added: {len(context):,} chars (~{len(context)//4:,} tokens)")

        # ── SharePoint / OneDrive file ─────────────────────────────────────
        if sharepoint_url:
            payload["contextualResources"]["sharePointResources"] = [
                {"sharePointFileUrl": sharepoint_url}
            ]
            log.info(f"📎 SharePoint file: {sharepoint_url}")

        return payload

    def _parse_response(self, data: dict, conv_id: str) -> dict:
        """Parse Graph API response into a clean dict."""
        messages = data.get("messages", [])
        # Last message = Copilot's reply (first = echo of your question)
        reply_msg = messages[-1] if messages else {}

        return {
            "reply":        reply_msg.get("text", "No response"),
            "conv_id":      conv_id,
            "turn_count":   data.get("turnCount", 0),
            "attributions": reply_msg.get("attributions", []),
            "created_at":   reply_msg.get("createdDateTime", ""),
        }

    # ─────────────────────────────────────────────
    # LARGE TEXT HANDLING
    # ─────────────────────────────────────────────

    def _ask_chunked(
        self,
        question: str,
        large_text: str,
        conv_id: str,
        web_search: bool,
    ) -> dict:
        """
        Handle text larger than 128K tokens by:
        1. Splitting into chunks
        2. Feeding each chunk as context in the SAME conversation
        3. Asking the question only at the end

        This exploits multi-turn conversation to build up context.
        """
        total_chunks = math.ceil(len(large_text) / CHUNK_SIZE)
        log.info(f"📚 Large text: {len(large_text):,} chars → splitting into {total_chunks} chunks")

        last_result = None

        for i in range(total_chunks):
            chunk = large_text[i * CHUNK_SIZE: (i + 1) * CHUNK_SIZE]
            is_last = (i == total_chunks - 1)

            if is_last:
                # Last chunk: include the actual question
                msg = f"[Context part {i+1}/{total_chunks} - FINAL]\n\n{chunk}\n\n---\nNow answer: {question}"
            else:
                # Earlier chunks: just load context, tell Copilot to wait
                msg = (
                    f"[Context part {i+1}/{total_chunks}]\n\n{chunk}\n\n"
                    f"This is part {i+1} of {total_chunks}. "
                    f"Just acknowledge receipt. Do NOT answer yet."
                )

            log.info(f"  📤 Sending chunk {i+1}/{total_chunks} ({len(chunk):,} chars)...")
            payload = self._build_payload(msg, web_search=False, context=None, sharepoint_url=None)
            data = self._post(f"{GRAPH_BASE}/copilot/conversations/{conv_id}/chat", json=payload)
            last_result = self._parse_response(data, conv_id)
            time.sleep(1)  # Small delay between chunks

        return last_result

    # ─────────────────────────────────────────────
    # FILE UPLOAD VIA SELENIUM (Local files)
    # ─────────────────────────────────────────────

    def upload_local_file_and_ask(
        self,
        file_path: str,
        question: str,
        web_search: bool = False,
    ) -> str:
        """
        Upload a local file (PDF, DOCX, XLSX, etc.) via Selenium UI
        and ask a question about it.

        Returns the text response from Copilot.
        """
        abs_path = os.path.abspath(file_path)
        if not os.path.exists(abs_path):
            raise FileNotFoundError(f"File not found: {abs_path}")

        log.info(f"📁 Uploading local file: {abs_path}")

        # Navigate to Copilot
        if COPILOT_URL not in self.driver.current_url:
            self.driver.get(COPILOT_URL)
            time.sleep(3)

        try:
            # ── Toggle web search ──────────────────────────────────────────
            self._selenium_toggle_web_search(web_search)

            # ── Click attach / "+" button ──────────────────────────────────
            attach_btn = self.wait.until(EC.element_to_be_clickable((
                By.XPATH,
                "//button[contains(@aria-label,'ttach') or contains(@aria-label,'Add file') "
                "or contains(@aria-label,'upload') or @data-testid='attach-button']"
            )))
            attach_btn.click()
            time.sleep(1)

            # ── Find hidden file input and send file path ──────────────────
            file_input = self.wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "input[type='file']")
            ))
            file_input.send_keys(abs_path)
            log.info("  ✅ File path sent to input")
            time.sleep(3)  # Wait for upload to process

            # ── Type question ──────────────────────────────────────────────
            chat_box = self.wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "textarea, div[contenteditable='true'][role='textbox']")
            ))
            chat_box.click()
            chat_box.send_keys(question)
            chat_box.send_keys(Keys.RETURN)
            log.info(f"  📤 Question sent: {question[:60]}...")

            # ── Wait for response ──────────────────────────────────────────
            response_text = self._wait_for_selenium_response()
            return response_text

        except Exception as e:
            log.error(f"❌ Selenium file upload failed: {e}")
            raise

    def _selenium_toggle_web_search(self, enable: bool):
        """Toggle web search button in Selenium UI."""
        try:
            toggle = self.driver.find_element(
                By.XPATH,
                "//button[contains(@aria-label,'earch') or contains(@aria-label,'web')]"
            )
            is_active = toggle.get_attribute("aria-pressed") == "true" or \
                        "active" in (toggle.get_attribute("class") or "")

            if enable and not is_active:
                toggle.click()
                log.info("  🌐 Web search enabled")
            elif not enable and is_active:
                toggle.click()
                log.info("  🌐 Web search disabled")
        except:
            pass  # Toggle may not be visible

    def _wait_for_selenium_response(self, timeout: int = 60) -> str:
        """Wait for Copilot to finish responding and return the last message text."""
        # Wait for loading indicator to disappear
        try:
            self.wait.until(EC.invisibility_of_element_located(
                (By.CSS_SELECTOR, "[data-testid='loading-indicator'], .loading, [class*='spinner']")
            ))
        except:
            time.sleep(8)  # Fallback

        time.sleep(2)  # Small buffer

        # Try multiple selectors to find the response
        selectors = [
            "[data-testid='chat-message']:last-child",
            "[class*='copilot-message']:last-child",
            "[class*='assistant-message']:last-child",
            "[class*='response-message']:last-child",
            ".ms-Stack [class*='message']:last-child",
        ]

        for selector in selectors:
            try:
                elements = self.driver.find_elements(By.CSS_SELECTOR, selector)
                if elements:
                    return elements[-1].text
            except:
                continue

        # Last resort: get all visible messages and return the last one
        all_msgs = self.driver.find_elements(
            By.XPATH,
            "//*[contains(@class,'message') or contains(@class,'response')]"
        )
        return all_msgs[-1].text if all_msgs else "Could not extract response"

    # ─────────────────────────────────────────────
    # HTTP HELPER WITH RETRY
    # ─────────────────────────────────────────────

    def _post(self, url: str, json: dict, retries: int = 3) -> dict:
        """POST to Graph API with retry + token refresh on 401."""
        for attempt in range(retries):
            try:
                resp = requests.post(url, headers=self._headers, json=json, timeout=60)

                if resp.status_code == 401:
                    log.warning("⚠️  401 Unauthorized — refreshing token...")
                    self._refresh_token()
                    continue

                if resp.status_code == 429:
                    wait = int(resp.headers.get("Retry-After", 10))
                    log.warning(f"⚠️  Rate limited — waiting {wait}s...")
                    time.sleep(wait)
                    continue

                resp.raise_for_status()
                return resp.json()

            except requests.exceptions.Timeout:
                log.warning(f"⏱️  Timeout on attempt {attempt+1}, retrying...")
                time.sleep(2 ** attempt)

            except Exception as e:
                if attempt == retries - 1:
                    raise
                log.warning(f"⚠️  Attempt {attempt+1} failed: {e}")
                time.sleep(2 ** attempt)

        raise RuntimeError(f"All {retries} attempts failed for POST {url}")

    # ─────────────────────────────────────────────
    # CLEANUP
    # ─────────────────────────────────────────────

    def close(self):
        """Shut down the browser."""
        if self.driver:
            self.driver.quit()
            log.info("🛑 Browser closed")


# ─────────────────────────────────────────────────────────────────────────────
# USAGE EXAMPLES
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":

    # ── 1. Initialize (set headless=False on FIRST run to login manually) ───
    copilot = CopilotClient(headless=False)

    print("\n" + "="*60)
    print("  M365 COPILOT API CLIENT — Demo")
    print("="*60)

    # ── 2. Simple question with web search ──────────────────────────────────
    print("\n📌 Example 1: Simple question with web search")
    result = copilot.ask(
        question="What are the latest AI releases this week?",
        web_search=True
    )
    print(f"🤖 Reply: {result['reply'][:300]}...")
    print(f"   Turn: {result['turn_count']} | Sources: {len(result['attributions'])}")

    # ── 3. Multi-turn conversation ───────────────────────────────────────────
    print("\n📌 Example 2: Multi-turn conversation (context preserved)")
    conv_id = copilot.new_conversation()

    r1 = copilot.ask("My name is Siva. Remember this.", conv_id=conv_id, web_search=False)
    print(f"Turn 1: {r1['reply'][:200]}")

    r2 = copilot.ask("What is my name?", conv_id=conv_id, web_search=False)
    print(f"Turn 2: {r2['reply'][:200]}")   # Should say "Siva"

    # ── 4. Inline context (paste large text) ────────────────────────────────
    print("\n📌 Example 3: Inline context (large text)")
    my_document = """
    Q3 Financial Report — Acme Corp
    Revenue: $4.2M (+18% YoY)
    Expenses: $3.1M
    Net Profit: $1.1M

    Key highlights:
    - Product A contributed 60% of revenue
    - Headcount grew from 45 to 62
    - Opened new office in Hyderabad
    - Customer churn reduced to 3.2%
    - Pipeline for Q4: $6.8M
    """ * 10  # Simulate a larger document

    result = copilot.ask(
        question="What was the net profit and what are the key highlights?",
        web_search=False,
        context=my_document          # ← Text pasted directly — no file needed!
    )
    print(f"🤖 Reply: {result['reply'][:400]}")

    # ── 5. SharePoint file as context ────────────────────────────────────────
    print("\n📌 Example 4: SharePoint file as context")
    result = copilot.ask(
        question="Summarize the key points in this document",
        web_search=False,
        sharepoint_file_url="https://yourcompany.sharepoint.com/sites/HR/Docs/policy.pdf"
        # Replace with your actual SharePoint file URL
    )
    print(f"🤖 Reply: {result['reply'][:400]}")

    # ── 6. Local file upload via Selenium ────────────────────────────────────
    print("\n📌 Example 5: Local file upload")
    reply = copilot.upload_local_file_and_ask(
        file_path="./report.pdf",          # Path to your local file
        question="What are the main conclusions in this report?",
        web_search=False
    )
    print(f"🤖 Reply: {reply[:400]}")

    # ── 7. Interactive CLI chat ───────────────────────────────────────────────
    print("\n📌 Example 6: Interactive multi-turn chat")
    print("Type 'exit' to quit, 'new' to start fresh conversation\n")
    conv_id = copilot.new_conversation()

    while True:
        user_input = input("👤 You: ").strip()
        if not user_input:
            continue
        if user_input.lower() == "exit":
            break
        if user_input.lower() == "new":
            conv_id = copilot.new_conversation()
            print("🔄 New conversation started\n")
            continue

        result = copilot.ask(user_input, conv_id=conv_id, web_search=True)
        print(f"\n🤖 Copilot: {result['reply']}\n")

    copilot.close()
