# INSW AP Close Orchestrator

VM-hosted Python orchestrator for automating the INSW Accounts Payable Close process.

## Project Structure

```
insw_orchestrator/
│
├── orchestrator/
│   ├── main.py             # Entry point — runs the 18-step state machine
│   ├── router.py           # Routes each step to the correct handler
│   ├── step_registry.py    # Defines all 18 steps with method + handler
│   ├── state_manager.py    # Checkpoint persistence (local JSON + Azure Table)
│   ├── hitl_manager.py     # Pause / notify / wait for human approval
│   └── audit_logger.py     # Immutable SOX-compliant audit trail
│
├── agents/
│   ├── api_client.py       # All REST_API step handlers (Oracle ESS, BI Publisher, etc.)
│   ├── selenium_agent.py   # All COMPUTER_USE step handlers (Selenium + GPT-4o)
│   ├── nav_planner.py      # GPT-4o navigation planner + error recovery
│   ├── ai_engine.py        # All AI_ANALYSIS step handlers (OCR, error classifier, variance)
│   └── data_processor.py   # All PYTHON step handlers (Pandas cleanup)
│
├── dashboard/
│   └── api.py              # FastAPI dashboard backend (cycle control, HITL, config)
│
├── prompts/
│   ├── invoice_validation.txt   # System prompt for Step 4D
│   ├── error_classification.txt # System prompt for Step 7
│   └── variance_investigation.txt # System prompt for Step 14
│
├── requirements.txt
└── .env.template
```

## Routing Logic

Each step in `step_registry.py` declares its `method`:

| Method         | Handler module       | Used for                              |
|----------------|----------------------|---------------------------------------|
| `REST_API`     | `api_client.py`      | ESS jobs, BI Publisher, invoice PATCH |
| `COMPUTER_USE` | `selenium_agent.py`  | Interface control, period open/close  |
| `AI_ANALYSIS`  | `ai_engine.py`       | Invoice OCR, error classify, variance |
| `PYTHON`       | `data_processor.py`  | Multicurrency data cleanup            |

## Running

```bash
# Install dependencies
pip install -r requirements.txt

# Copy and fill in environment variables
cp .env.template .env

# Start a new cycle
python -m orchestrator.main --cycle-id APCLOSE-2026-03

# Resume after a crash
python -m orchestrator.main --cycle-id APCLOSE-2026-03 --resume

# Start the dashboard backend
uvicorn dashboard.api:app --host 0.0.0.0 --port 8000
```

## Key Design Decisions

- **Single VM process** — orchestrator, Selenium session, and API calls all run on the VM
- **Shared Selenium session** — one ChromeDriver instance across all Computer Use steps (Steps 0, 8, 17, 18)
- **Resume-from-checkpoint** — crash recovery via local JSON + Azure Table Storage
- **HITL via Azure Table polling** — orchestrator polls every 60s; dashboard writes approval records
- **All thresholds externalised** — in Azure App Configuration, editable via dashboard without code changes
