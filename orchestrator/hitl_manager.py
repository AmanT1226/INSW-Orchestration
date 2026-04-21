"""
HITLManager — pauses the orchestrator, sends notifications,
and polls Azure Table Storage for human approval responses.
"""

import os
import time
import json
import logging
from datetime import datetime, timezone
from azure.data.tables import TableServiceClient

log = logging.getLogger(__name__)

POLL_INTERVAL = 60          # seconds between approval checks
SLA_WINDOWS = {
    "medium": 8 * 3600,
    "high": 4 * 3600,
    "critical": 2 * 3600,
}
ESCALATION_WINDOWS = {
    "medium": 12 * 3600,
    "high": 8 * 3600,
    "critical": 4 * 3600,
}
TABLE_NAME = "APCloseHITL"


class HITLManager:
    def __init__(self, cycle_id: str):
        self.cycle_id = cycle_id
        self._table_client = self._get_table_client()

    def _get_table_client(self):
        conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        if not conn_str:
            return None
        service = TableServiceClient.from_connection_string(conn_str)
        return service.get_table_client(TABLE_NAME)

    def wait_for_approval(self, step: int, context: dict, urgency: str = "medium") -> bool:
        """
        Pause the orchestrator and wait for human approval.
        Returns True (approved) or False (rejected).
        """
        row_key = f"{self.cycle_id}_step{step}"
        sla = SLA_WINDOWS.get(urgency, SLA_WINDOWS["medium"])
        escalation_after = ESCALATION_WINDOWS.get(urgency, ESCALATION_WINDOWS["medium"])
        deadline = time.time() + escalation_after

        log.info(f"  HITL PAUSE — Step {step} ({urgency}). Waiting for approval...")

        # Write pending record to Azure Table so Dashboard can show it
        self._write_hitl_record(row_key, step, context, urgency, "PENDING")

        # Send notification (email + Teams)
        self._send_notification(step, context, urgency, sla)

        escalated = False
        while time.time() < deadline:
            response = self._check_response(row_key)

            if response == "APPROVED":
                log.info(f"  Step {step} APPROVED by human")
                self._write_hitl_record(row_key, step, context, urgency, "APPROVED")
                return True

            if response == "REJECTED":
                log.warning(f"  Step {step} REJECTED by human")
                self._write_hitl_record(row_key, step, context, urgency, "REJECTED")
                return False

            # SLA breach — escalate once
            if not escalated and time.time() > (deadline - (escalation_after - sla)):
                log.warning(f"  SLA breached for step {step} — escalating")
                self._escalate(step, context, urgency)
                escalated = True

            time.sleep(POLL_INTERVAL)

        # Hard deadline hit
        log.error(f"  Step {step} escalation deadline exceeded — aborting")
        self._write_hitl_record(row_key, step, context, urgency, "TIMEOUT")
        return False

    def escalate(self, step: int, error: str):
        """Escalate a step failure to operations team."""
        log.error(f"  Escalating step {step} failure: {error}")
        self._send_notification(step, {"error": error}, "critical", SLA_WINDOWS["critical"])

    def _check_response(self, row_key: str) -> str | None:
        """Check Azure Table Storage for a human response record."""
        if not self._table_client:
            return None
        try:
            entity = self._table_client.get_entity("APClose", row_key)
            return entity.get("decision")
        except Exception:
            return None

    def _write_hitl_record(self, row_key: str, step: int, context: dict, urgency: str, status: str):
        if not self._table_client:
            return
        entity = {
            "PartitionKey": "APClose",
            "RowKey": row_key,
            "cycle_id": self.cycle_id,
            "step": step,
            "urgency": urgency,
            "status": status,
            "context_json": json.dumps(context),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._table_client.upsert_entity(entity)

    def _send_notification(self, step: int, context: dict, urgency: str, sla_seconds: int):
        """Send email + Teams notification via Microsoft Graph API."""
        import requests
        token_url = f"https://login.microsoftonline.com/{os.environ['MS_TENANT_ID']}/oauth2/v2.0/token"
        token_resp = requests.post(token_url, data={
            "client_id": os.environ["MS_CLIENT_ID"],
            "client_secret": os.environ["MS_CLIENT_SECRET"],
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        })
        token = token_resp.json().get("access_token")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        recipients = json.loads(os.environ.get("HITL_RECIPIENTS", '["ap-manager@insw.com"]'))
        sla_hours = sla_seconds // 3600

        email_body = {
            "message": {
                "subject": f"[{urgency.upper()}] AP Close Step {step} — Action Required",
                "body": {"contentType": "Text", "content": (
                    f"AP Close cycle {self.cycle_id} is paused at Step {step}.\n\n"
                    f"Urgency: {urgency.upper()} — Please respond within {sla_hours} hours.\n\n"
                    f"Context: {json.dumps(context, indent=2)}\n\n"
                    f"Respond via the Admin Dashboard or reply APPROVED / REJECTED."
                )},
                "toRecipients": [{"emailAddress": {"address": r}} for r in recipients],
            }
        }

        requests.post(
            "https://graph.microsoft.com/v1.0/me/sendMail",
            headers=headers,
            json=email_body,
        )
        log.info(f"  HITL notification sent to {recipients}")

    def _escalate(self, step: int, context: dict, urgency: str):
        escalation_recipients = json.loads(os.environ.get("ESCALATION_RECIPIENTS", '["ap-director@insw.com"]'))
        log.warning(f"  Escalating to: {escalation_recipients}")
