"""
AI Engine — handles all AI_ANALYSIS steps.
Covers: Invoice OCR validation (Step 4), Error root cause (Step 7), Variance investigation (Step 14).
"""

import os
import json
import logging
from openai import AzureOpenAI
from azure.ai.formrecognizer import DocumentAnalysisClient
from azure.core.credentials import AzureKeyCredential

log = logging.getLogger(__name__)


def _get_openai_client():
    return AzureOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_KEY"],
        api_version="2024-02-01",
    )


def _load_prompt(name: str) -> str:
    """Load a versioned system prompt from /prompts directory."""
    path = os.path.join(os.path.dirname(__file__), f"../prompts/{name}.txt")
    with open(path) as f:
        return f.read()


# ─── Step 4: Invoice OCR + AI Validation ─────────────────────────────────────

def run_invoice_ocr_validation(context: dict) -> dict:
    """
    Step 4 — Full pipeline: REST query → Selenium retrieval → OCR → GPT-4o cross-validation.
    Invoices < $100 are auto-validated. Invoices >= $100 go through OCR + AI.
    """
    from agents.api_client import validate_invoices_below_threshold, _api_call
    import os

    threshold = int(os.environ.get("INVOICE_VALIDATION_THRESHOLD", 100))
    hitl_threshold = int(os.environ.get("AI_RISK_SCORE_HITL_THRESHOLD", 40))

    # 4A: Auto-validate below threshold
    validate_invoices_below_threshold(context)

    # 4B-4D: Process invoices at or above threshold
    oracle_url = os.environ.get("ORACLE_BASE_URL")
    result = _api_call("get", f"{oracle_url}/fscmRestApi/resources/latest/invoices",
                       params={"q": f"ValidationStatus=NOT_VALIDATED;InvoiceAmount>={threshold}"})
    invoices = result.get("items", [])
    log.info(f"  {len(invoices)} invoices require OCR + AI validation")

    hitl_required = []
    auto_approved = []

    for inv in invoices:
        invoice_id = inv["InvoiceId"]
        ocr_data = _run_ocr(invoice_id)                           # 4C
        ai_result = _cross_validate(inv, ocr_data)                # 4D
        risk_score = ai_result["risk_score"]

        if risk_score < hitl_threshold and not any(f["severity"] == "HIGH" for f in ai_result["risk_flags"]):
            # Auto-approve
            _api_call("patch", f"{oracle_url}/fscmRestApi/resources/latest/invoices/{invoice_id}",
                      json={"ValidationStatus": "VALIDATED"})
            auto_approved.append(invoice_id)
            log.info(f"  Invoice {invoice_id} AUTO-APPROVED (risk_score={risk_score})")
        else:
            hitl_required.append({"invoice_id": invoice_id, "risk_score": risk_score, "ai_result": ai_result})
            log.info(f"  Invoice {invoice_id} HOLD FOR REVIEW (risk_score={risk_score})")

    return {
        "status": "HITL_REQUIRED" if hitl_required else "SUCCESS",
        "data": {
            "auto_approved": auto_approved,
            "hitl_required": hitl_required,
        },
        "error": None,
        "screenshots": [],
    }


def _run_ocr(invoice_id: str) -> dict:
    """Run Azure Document Intelligence on the invoice attachment."""
    endpoint = os.environ["AZURE_DOC_INTELLIGENCE_ENDPOINT"]
    key = os.environ["AZURE_DOC_INTELLIGENCE_KEY"]
    confidence_threshold = float(os.environ.get("OCR_CONFIDENCE_THRESHOLD", 0.80))

    client = DocumentAnalysisClient(endpoint, AzureKeyCredential(key))

    # In production: Selenium downloads the file to a temp path first
    blob_url = f"https://storage.blob.core.windows.net/invoices/{invoice_id}.pdf"

    poller = client.begin_analyze_document_from_url("prebuilt-invoice", blob_url)
    result = poller.result()

    doc = result.documents[0] if result.documents else None
    if not doc:
        return {"error": "No document extracted"}

    def get_field(name):
        field = doc.fields.get(name)
        if field:
            return {"value": field.value, "confidence": field.confidence}
        return {"value": None, "confidence": 0.0}

    extracted = {
        "vendor_name": get_field("VendorName"),
        "invoice_number": get_field("InvoiceId"),
        "invoice_date": get_field("InvoiceDate"),
        "grand_total": get_field("InvoiceTotal"),
        "currency": get_field("CurrencyCode"),
    }

    low_confidence_fields = [k for k, v in extracted.items() if v["confidence"] < confidence_threshold]

    return {
        **{k: v["value"] for k, v in extracted.items()},
        "ocr_confidence_avg": sum(v["confidence"] for v in extracted.values()) / len(extracted),
        "low_confidence_fields": low_confidence_fields,
    }


def _cross_validate(erp_data: dict, ocr_data: dict) -> dict:
    """Run GPT-4o cross-validation of OCR data vs ERP metadata."""
    client = _get_openai_client()
    model = os.environ.get("OPENAI_MODEL", "gpt-4o")

    system_prompt = _load_prompt("invoice_validation")
    user_payload = json.dumps({"erp_data": erp_data, "ocr_data": ocr_data})

    response = client.chat.completions.create(
        model=model,
        max_tokens=2000,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_payload},
        ],
    )
    return json.loads(response.choices[0].message.content)


# ─── Step 7: Accounting Error Root Cause ─────────────────────────────────────

def investigate_accounting_errors(context: dict) -> dict:
    """Step 7 — Classify Create Accounting errors and suggest corrective actions."""
    errors = context["state"].get("step_results", {}).get("6", {}).get("data", {}).get("failures", [])
    if not errors:
        return {"status": "SUCCESS", "data": {"message": "No errors to investigate"}, "error": None, "screenshots": []}

    client = _get_openai_client()
    system_prompt = _load_prompt("error_classification")

    response = client.chat.completions.create(
        model=os.environ.get("OPENAI_MODEL", "gpt-4o"),
        max_tokens=2000,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps({"errors": errors})},
        ],
    )

    classification = json.loads(response.choices[0].message.content)
    return {
        "status": "HITL_REQUIRED",
        "data": {"classification": classification},
        "error": None,
        "screenshots": [],
    }


# ─── Step 14: Variance Investigation ─────────────────────────────────────────

def investigate_variances(context: dict) -> dict:
    """Step 14 — Investigate AP vs GL variances and rank probable causes."""
    step_results = context["state"].get("step_results", {})
    ap_data = step_results.get("12", {}).get("data", {})
    gl_data = step_results.get("13", {}).get("data", {})
    sweep_data = step_results.get("10", {}).get("data", {})

    client = _get_openai_client()
    system_prompt = _load_prompt("variance_investigation")

    payload = json.dumps({"ap_data": ap_data, "gl_data": gl_data, "sweep_data": sweep_data})

    response = client.chat.completions.create(
        model=os.environ.get("OPENAI_MODEL", "gpt-4o"),
        max_tokens=2000,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": payload},
        ],
    )

    investigation = json.loads(response.choices[0].message.content)
    return {
        "status": "HITL_REQUIRED",
        "data": {"investigation": investigation},
        "error": None,
        "screenshots": [],
    }
