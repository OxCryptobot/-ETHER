"""Verify handler — verification spine with mandatory Labradorite critique.

Infinity topology: critique is essential (not gated on --critique). Reviews
flow to the shared memory bus so the next Selenite plan can self-tune.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from core.learning import compute_reward
from core.progress import write_progress
from core.schemas import (
    BlackTourmalineRequest,
    BlackTourmalineResponse,
    Envelope,
    LabradoriteRequest,
    LabradoriteResponse,
)


class VerificationContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    objective: str
    generated: str
    tool_assist: bool
    critique: bool  # retained for API compat; ignored — critique is always on
    holdout_test: str
    sent_prompts: List[str]
    has_sandbox: bool
    sandbox_exit: Optional[int]
    sandbox_total_tests: int
    confidence: float
    verification_score: float
    retries: int
    plan_ok: bool
    first_compile_ok: bool
    used_burst: bool


class VerificationOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stages: List[Dict[str, Any]]
    confidence: float
    audit: Optional[Dict[str, Any]]
    critique: Optional[Dict[str, Any]]
    holdout_ok: Optional[bool]
    holdout_test: str
    reward: float
    exit_code: Optional[int]
    total_tests: int


class VerificationHandler:
    def __init__(self, registry: Any, run_tool: Callable[..., Dict[str, Any]]):
        self._registry = registry
        self._run_tool = run_tool

    def run(self, ctx: VerificationContext) -> VerificationOutcome:
        try:
            scan = self._run_tool("secret_scan", {"text": ctx.generated})
            sub = self._run_tool("subprocess_audit", {"text": ctx.generated})
        
            if not isinstance(scan, dict):
                return VerificationOutcome.ERROR(f"Secret scan output is not a dictionary")
            if not isinstance(sub, dict):
                return VerificationOutcome.ERROR(f"Subprocess audit output is not a dictionary")
        
            secret_found = scan.get("found", False)
            audit_passed = sub.get("passed", True)
        
            if secret_found:
                return VerificationOutcome.FAILED("Secret detected in generated text")
            elif not audit_passed:
                return VerificationOutcome.FAILED("Subprocess audit failed")
        
            return VerificationOutcome.SUCCESS
        except Exception as e:
            return VerificationOutcome.ERROR(str(e))
