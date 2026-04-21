"""
Data Processor — handles PYTHON steps that need no ERP interaction.
Currently: Step 12 (Clean Multicurrency Data).
"""

import logging
import pandas as pd

log = logging.getLogger(__name__)


def clean_multicurrency_data(context: dict) -> dict:
    """
    Step 12 — Remove unaccounted transactions from the multicurrency report.
    Cross-references Step 10 (Sweep Report) to identify items swept to next period.
    """
    report_path = context["state"].get("step_results", {}).get("11", {}) \
                                  .get("data", {}).get("report_path")

    if not report_path:
        raise ValueError("Multicurrency report path not found in Step 11 results")

    log.info(f"  Loading multicurrency report from: {report_path}")
    df = pd.read_excel(report_path)

    original_count = len(df)

    # Remove unaccounted transactions (accounting_status not in final set)
    df = df[df["accounting_status"].isin(["ACCOUNTED", "PARTIALLY_ACCOUNTED"])]

    # Cross-reference sweep report — exclude transactions swept to next period
    sweep_data = context["state"].get("step_results", {}).get("10", {}).get("data", {})
    swept_ids = sweep_data.get("swept_transaction_ids", [])
    if swept_ids:
        df = df[~df["transaction_id"].isin(swept_ids)]

    cleaned_count = len(df)
    removed_count = original_count - cleaned_count
    log.info(f"  Removed {removed_count} unaccounted transactions. {cleaned_count} remaining.")

    # Save cleaned dataset
    output_path = report_path.replace(".xlsx", "_cleaned.xlsx")
    df.to_excel(output_path, index=False)

    return {
        "status": "SUCCESS",
        "data": {
            "cleaned_report_path": output_path,
            "original_count": original_count,
            "cleaned_count": cleaned_count,
            "removed_count": removed_count,
        },
        "error": None,
        "screenshots": [],
    }
