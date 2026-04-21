"""
INSW AP Close Orchestrator - Main Entry Point
Runs on VM, routes each step to the correct handler (REST API / Selenium / AI / Python)
"""

import argparse
import logging
from orchestrator.router import Router
from orchestrator.state_manager import StateManager
from orchestrator.step_registry import STEP_REGISTRY
from orchestrator.hitl_manager import HITLManager
from orchestrator.audit_logger import AuditLogger

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)


class APCloseOrchestrator:
    def __init__(self, cycle_id: str, resume: bool = False):
        self.cycle_id = cycle_id
        self.state = StateManager(cycle_id)
        self.router = Router()
        self.hitl = HITLManager(cycle_id)
        self.audit = AuditLogger(cycle_id)

    def run(self):
        log.info(f"Starting AP Close cycle: {self.cycle_id}")
        self.state.init_cycle()

        for step in STEP_REGISTRY:
            step_num = step["step_number"]

            # Skip already completed steps (resume support)
            if self.state.is_completed(step_num):
                log.info(f"Step {step_num} already completed — skipping")
                continue

            log.info(f"Running Step {step_num}: {step['name']} [{step['method']}]")
            self.state.set_current_step(step_num)

            # HITL gate — pause before step if approval required
            if step.get("requires_hitl_before"):
                approved = self.hitl.wait_for_approval(
                    step=step_num,
                    context=self.state.get_context_for_hitl(step_num),
                    urgency=step.get("urgency", "medium")
                )
                if not approved:
                    log.warning(f"Step {step_num} rejected by human — aborting cycle")
                    return

            try:
                result = self.router.route(step, self.cycle_id, self.state)
                self.state.mark_completed(step_num, result)
                self.audit.log_step(step_num, step["name"], step["method"], result)
                log.info(f"Step {step_num} SUCCESS")

            except Exception as e:
                log.error(f"Step {step_num} FAILED: {e}")
                self.audit.log_step(step_num, step["name"], step["method"], {"status": "FAILED", "error": str(e)})
                self.hitl.escalate(step_num, str(e))
                raise

        log.info(f"AP Close cycle {self.cycle_id} COMPLETE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycle-id", required=True, help="e.g. APCLOSE-2026-03")
    parser.add_argument("--resume", action="store_true", help="Resume from last checkpoint")
    args = parser.parse_args()

    orchestrator = APCloseOrchestrator(cycle_id=args.cycle_id, resume=args.resume)
    orchestrator.run()
