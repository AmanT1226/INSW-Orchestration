"""
StateManager — persists cycle state locally (JSON) and to Azure Table Storage.
Supports resume-from-checkpoint on restart.
"""

import json
import logging
import os
from datetime import datetime, timezone
from azure.data.tables import TableServiceClient

log = logging.getLogger(__name__)

STATE_DIR = "/var/insw/state"
TABLE_NAME = "APCloseState"


class StateManager:
    def __init__(self, cycle_id: str):
        self.cycle_id = cycle_id
        self.local_path = os.path.join(STATE_DIR, f"{cycle_id}.json")
        self._table_client = self._get_table_client()
        self._state = {}

    def _get_table_client(self):
        conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        if not conn_str:
            log.warning("No Azure Storage connection string — state will be local only")
            return None
        service = TableServiceClient.from_connection_string(conn_str)
        return service.get_table_client(TABLE_NAME)

    def init_cycle(self):
        """Initialise or load existing state for this cycle."""
        if os.path.exists(self.local_path):
            log.info(f"Resuming from checkpoint: {self.local_path}")
            with open(self.local_path) as f:
                self._state = json.load(f)
        else:
            os.makedirs(STATE_DIR, exist_ok=True)
            self._state = {
                "cycle_id": self.cycle_id,
                "current_step": None,
                "completed_steps": [],
                "step_results": {},
                "started_at": datetime.now(timezone.utc).isoformat(),
                "interfaces_disabled": [],   # Step 0 writes here; Step 18 reads it
            }
            self._persist()

    def is_completed(self, step_num: int) -> bool:
        return step_num in self._state.get("completed_steps", [])

    def set_current_step(self, step_num: int):
        self._state["current_step"] = step_num
        self._persist()

    def mark_completed(self, step_num: int, result: dict):
        self._state["completed_steps"].append(step_num)
        self._state["step_results"][str(step_num)] = result

        # Special case: Step 0 stores disabled interfaces for Step 18
        if step_num == 0 and "interfaces_disabled" in result.get("data", {}):
            self._state["interfaces_disabled"] = result["data"]["interfaces_disabled"]

        self._persist()

    def get_state(self) -> dict:
        return self._state

    def get_context_for_hitl(self, step_num: int) -> dict:
        """Return relevant prior step results as context for HITL notifications."""
        return {
            "cycle_id": self.cycle_id,
            "step_number": step_num,
            "prior_results": self._state.get("step_results", {}),
        }

    def _persist(self):
        """Write state to local file and Azure Table Storage."""
        with open(self.local_path, "w") as f:
            json.dump(self._state, f, indent=2)

        if self._table_client:
            try:
                entity = {
                    "PartitionKey": "APClose",
                    "RowKey": self.cycle_id,
                    "state_json": json.dumps(self._state),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                self._table_client.upsert_entity(entity)
            except Exception as e:
                log.warning(f"Azure Table Storage write failed (local state is safe): {e}")
