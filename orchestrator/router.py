"""
Router — reads the step method and delegates to the correct handler.
All handlers must return: { status, data, error, screenshots }
"""

import logging

log = logging.getLogger(__name__)

VALID_METHODS = {"REST_API", "COMPUTER_USE", "AI_ANALYSIS", "PYTHON"}


class Router:
    def route(self, step: dict, cycle_id: str, state) -> dict:
        method = step.get("method")
        handler = step.get("handler")
        step_num = step.get("step_number")

        if method not in VALID_METHODS:
            raise ValueError(f"Unknown method '{method}' for step {step_num}")

        if not callable(handler):
            raise ValueError(f"No callable handler for step {step_num}")

        log.info(f"  Routing step {step_num} via {method}")

        # Build context payload for the handler
        context = {
            "cycle_id": cycle_id,
            "step_number": step_num,
            "step_name": step["name"],
            "state": state.get_state(),
        }

        result = handler(context)

        # Validate handler returned expected shape
        if not isinstance(result, dict) or "status" not in result:
            raise ValueError(f"Handler for step {step_num} returned invalid shape: {result}")

        return result
