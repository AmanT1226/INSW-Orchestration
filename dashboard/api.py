"""
Dashboard Backend API — FastAPI app running on the VM.
Controls the orchestrator process and streams live logs to the frontend.
"""

import os
import json
import subprocess
import logging
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from azure.data.tables import TableServiceClient

app = FastAPI(title="INSW AP Close Dashboard API")
log = logging.getLogger(__name__)

_orchestrator_process = None   # Active subprocess handle


# ─── Models ──────────────────────────────────────────────────────────────────

class StartCycleRequest(BaseModel):
    cycle_id: str
    resume: bool = False


class HITLDecisionRequest(BaseModel):
    cycle_id: str
    step: int
    decision: str       # APPROVED or REJECTED
    decided_by: str
    comments: str = ""


class ConfigUpdateRequest(BaseModel):
    key: str
    value: str
    updated_by: str


# ─── Cycle Control ───────────────────────────────────────────────────────────

@app.post("/cycle/start")
def start_cycle(req: StartCycleRequest):
    global _orchestrator_process
    if _orchestrator_process and _orchestrator_process.poll() is None:
        raise HTTPException(400, "A cycle is already running")

    cmd = ["python", "-m", "orchestrator.main", "--cycle-id", req.cycle_id]
    if req.resume:
        cmd.append("--resume")

    _orchestrator_process = subprocess.Popen(cmd, cwd="/home/insw/insw_orchestrator")
    log.info(f"Started orchestrator for cycle {req.cycle_id} (PID {_orchestrator_process.pid})")
    return {"status": "started", "cycle_id": req.cycle_id, "pid": _orchestrator_process.pid}


@app.post("/cycle/abort")
def abort_cycle():
    global _orchestrator_process
    if not _orchestrator_process or _orchestrator_process.poll() is not None:
        raise HTTPException(400, "No active cycle to abort")
    _orchestrator_process.terminate()
    return {"status": "aborted"}


@app.get("/cycle/{cycle_id}/status")
def get_cycle_status(cycle_id: str):
    """Return current cycle state from Azure Table Storage."""
    state = _read_state(cycle_id)
    if not state:
        raise HTTPException(404, f"Cycle {cycle_id} not found")
    return state


# ─── Live Log Streaming ───────────────────────────────────────────────────────

@app.get("/cycle/{cycle_id}/logs/stream")
def stream_logs(cycle_id: str):
    """
    Server-Sent Events stream — tails the orchestrator log file for this cycle.
    Frontend connects via EventSource for real-time updates.
    """
    log_path = f"/var/insw/logs/{cycle_id}.log"

    def event_generator():
        with open(log_path, "r") as f:
            f.seek(0, 2)   # Seek to end
            while True:
                line = f.readline()
                if line:
                    yield f"data: {json.dumps({'message': line.strip()})}\n\n"
                else:
                    import time; time.sleep(0.5)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.get("/cycle/{cycle_id}/logs")
def get_audit_logs(cycle_id: str):
    """Return full audit log for a completed or active cycle."""
    conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if not conn_str:
        return {"logs": []}
    service = TableServiceClient.from_connection_string(conn_str)
    table = service.get_table_client("APCloseAudit")
    entities = list(table.query_entities(f"PartitionKey eq '{cycle_id}'"))
    return {"logs": [dict(e) for e in entities]}


# ─── HITL Decisions ──────────────────────────────────────────────────────────

@app.post("/hitl/decide")
def submit_hitl_decision(req: HITLDecisionRequest):
    """Write a human approval/rejection to Azure Table — orchestrator polls this."""
    if req.decision not in ("APPROVED", "REJECTED"):
        raise HTTPException(400, "Decision must be APPROVED or REJECTED")

    conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if not conn_str:
        raise HTTPException(500, "Storage not configured")

    service = TableServiceClient.from_connection_string(conn_str)
    table = service.get_table_client("APCloseHITL")
    row_key = f"{req.cycle_id}_step{req.step}"

    entity = {
        "PartitionKey": "APClose",
        "RowKey": row_key,
        "decision": req.decision,
        "decided_by": req.decided_by,
        "comments": req.comments,
        "decided_at": datetime.now(timezone.utc).isoformat(),
    }
    table.upsert_entity(entity)
    return {"status": "recorded", "decision": req.decision}


@app.get("/hitl/pending")
def get_pending_hitl(cycle_id: str):
    """Return all pending HITL items for the dashboard action center."""
    conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if not conn_str:
        return {"pending": []}
    service = TableServiceClient.from_connection_string(conn_str)
    table = service.get_table_client("APCloseHITL")
    entities = list(table.query_entities(
        f"PartitionKey eq 'APClose' and status eq 'PENDING' and cycle_id eq '{cycle_id}'"
    ))
    return {"pending": [dict(e) for e in entities]}


# ─── Business Rules Config ───────────────────────────────────────────────────

@app.get("/config")
def get_config():
    """Return all business rule parameters from Azure App Configuration."""
    from azure.appconfiguration import AzureAppConfigurationClient
    conn_str = os.environ.get("AZURE_APP_CONFIG_CONNECTION_STRING")
    if not conn_str:
        return {"config": {}}
    client = AzureAppConfigurationClient.from_connection_string(conn_str)
    settings = {s.key: s.value for s in client.list_configuration_settings()}
    return {"config": settings}


@app.post("/config")
def update_config(req: ConfigUpdateRequest):
    """Update a business rule parameter and log the change."""
    from azure.appconfiguration import AzureAppConfigurationClient, ConfigurationSetting
    conn_str = os.environ.get("AZURE_APP_CONFIG_CONNECTION_STRING")
    if not conn_str:
        raise HTTPException(500, "App Configuration not connected")
    client = AzureAppConfigurationClient.from_connection_string(conn_str)
    client.set_configuration_setting(ConfigurationSetting(key=req.key, value=req.value))
    log.info(f"Config updated: {req.key} = {req.value} by {req.updated_by}")
    return {"status": "updated", "key": req.key, "value": req.value}


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _read_state(cycle_id: str) -> dict | None:
    conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if not conn_str:
        return None
    try:
        service = TableServiceClient.from_connection_string(conn_str)
        table = service.get_table_client("APCloseState")
        entity = table.get_entity("APClose", cycle_id)
        return json.loads(entity["state_json"])
    except Exception:
        return None
