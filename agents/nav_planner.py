"""
NavigationPlanner — uses GPT-4o to generate Selenium action plans
and recover from unexpected UI states via screenshot analysis.
"""

import os
import json
import logging
import base64
from openai import AzureOpenAI

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an Oracle Fusion Payables UI navigation expert.
Given a high-level task, return a JSON array of Selenium actions to execute.

Each action must be one of:
  { "type": "navigate", "url": "..." }
  { "type": "click", "selector": "CSS_SELECTOR" }
  { "type": "input", "selector": "CSS_SELECTOR", "value": "..." }
  { "type": "wait", "seconds": N }
  { "type": "screenshot", "label": "..." }

Selector priority:
1. data-adf-* attributes  (e.g. [data-adf-comp-id='pt1:r1:0:ap1'])
2. ARIA roles + label      (e.g. [role='button'][aria-label='Close Period'])
3. ADF component IDs       (e.g. #pt1_mainForm_cb1)
4. CSS class (scoped)      (e.g. #payablesForm .af_commandButton)
5. XPath text (last resort)

Return ONLY valid JSON. No explanations, no markdown.
"""

RECOVERY_PROMPT = """You are an Oracle Fusion UI recovery expert.
The Selenium agent encountered an unexpected state. 
Given the screenshot (base64) and error description, return a revised JSON action plan.
Return ONLY valid JSON array. No explanations."""


class NavigationPlanner:
    def __init__(self):
        self.client = AzureOpenAI(
            azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
            api_key=os.environ["AZURE_OPENAI_KEY"],
            api_version="2024-02-01",
        )
        self.model = os.environ.get("OPENAI_MODEL", "gpt-4o")

    def plan(self, task: str) -> list:
        """Generate a Selenium action plan for a high-level task."""
        log.info(f"  Generating navigation plan for: {task}")
        response = self.client.chat.completions.create(
            model=self.model,
            max_tokens=1000,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Task: {task}"},
            ],
        )
        raw = response.choices[0].message.content.strip()
        return json.loads(raw)

    def recover(self, screenshot_bytes: bytes, error: str) -> list:
        """Generate a recovery plan given a screenshot and error description."""
        log.info(f"  Requesting recovery plan for: {error}")
        b64 = base64.b64encode(screenshot_bytes).decode()
        response = self.client.chat.completions.create(
            model=self.model,
            max_tokens=1500,
            messages=[
                {"role": "system", "content": RECOVERY_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Error: {error}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                },
            ],
        )
        raw = response.choices[0].message.content.strip()
        return json.loads(raw)
