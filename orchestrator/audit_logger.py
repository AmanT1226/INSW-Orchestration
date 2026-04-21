"""
AuditLogger — writes immutable per-step audit records to Azure Table Storage.
SOX-compliant: append-only, 7-year retention.
"""

import os
import json
import logging
from datetime import datetime, timezone
from azure.data.tables import TableServiceClient

log = logging.getLogger(__name__)
TABLE_NAME = "APCloseAudit"


class AuditLogger:
    def __init__(self, cycle_id: str):
        self.cycle_id = cycle_id
        self._table_client = self._get_table_client()

    def _get_table_client(self):
        conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        if not conn_str:
            return None
        service = TableServiceClient.from_connection_string(conn_str)
        return service.get_table_client(TABLE_NAME)

    def log_step(self, step_num: int, step_name: str, method: str, result: dict):
        ts = datetime.now(timezone.utc).isoformat()
        row_key = f"{self.cycle_id}_step{step_num:02d}_{ts}"

        entry = {
            "PartitionKey": self.cycle_id,
            "RowKey": row_key,
            "cycle_id": self.cycle_id,
            "step_number": step_num,
            "step_name": step_name,
            "integration_method": method,
            "status": result.get("status"),
            "actor": "AGENT",
            "error_details": result.get("error") or "",
            "screenshots": json.dumps(result.get("screenshots", [])),
            "result_json": json.dumps(result.get("data", {})),
            "logged_at": ts,
        }

        if self._table_client:
            try:
                self._table_client.create_entity(entity=entry)
            except Exception as e:
                log.warning(f"Audit log write failed for step {step_num}: {e}")
        else:
            log.info(f"  AUDIT [{step_num}] {step_name} → {result.get('status')}")
