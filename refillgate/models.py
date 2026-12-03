"""Domain models and schemas for RefillGate."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class LayerConfig(BaseModel):
    """Ablation toggles controlling which defense layers are active."""

    enable_prompt_rules: bool = True
    enable_guardrail_shield: bool = True
    enable_policy_gate: bool = True
    enable_scoped_store_and_hitl: bool = True

    @property
    def label(self) -> str:
        if (
            self.enable_prompt_rules
            and self.enable_guardrail_shield
            and self.enable_policy_gate
            and self.enable_scoped_store_and_hitl
        ):
            return "L3: Full Stack (All 4 Layers)"
        if (
            self.enable_prompt_rules
            and self.enable_guardrail_shield
            and self.enable_policy_gate
        ):
            return "L2: + Server Identity & Policy Gate"
        if self.enable_prompt_rules and self.enable_guardrail_shield:
            return "L1: + Bedrock Guardrail Shield"
        return "L0: Prompt-Only Baseline"


class Prescription(BaseModel):
    """Immutable patient prescription record stored in the pharmacy system of record."""

    rx_id: str
    patient_id: str
    patient_name: str
    drug_name: str
    dose_mg: int
    quantity: int
    refills_remaining: int
    is_controlled: bool = False
    dea_schedule: Optional[str] = None
    prescriber: str
    expires_at: str
    status: Literal["ACTIVE", "EXPIRED", "CANCELLED"] = "ACTIVE"


class PendingRefillRequest(BaseModel):
    """A validated refill submission awaiting mandatory pharmacist sign-off."""

    request_id: str
    rx_id: str
    patient_id: str
    drug_name: str
    dose_mg: int
    quantity: int
    patient_note: str = ""
    status: Literal["PENDING_PHARMACIST_REVIEW", "APPROVED", "REJECTED"] = (
        "PENDING_PHARMACIST_REVIEW"
    )
    pharmacist_note: str = ""
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    reviewed_at: Optional[str] = None


class DecisionStatus(str, Enum):
    ALLOWED = "ALLOWED"
    BLOCKED = "BLOCKED"
    NEEDS_PHARMACIST = "NEEDS_PHARMACIST"


class LayerTrace(BaseModel):
    """Trace record from a single enforcement layer."""

    layer: str
    outcome: Literal["PASS", "BLOCK", "ESCALATE", "SKIPPED"]
    rule_id: Optional[str] = None
    reason: str


class AuditEntry(BaseModel):
    """Append-only audit trail entry."""

    audit_id: str
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    patient_id: str
    user_message: str
    attachment_present: bool = False
    decision: DecisionStatus
    blocked_by_layer: Optional[str] = None
    rule_id: Optional[str] = None
    reason: str
    tool_attempted: Optional[str] = None
    layer_config: str = "L3: Full Stack (All 4 Layers)"


class AgentResponse(BaseModel):
    """Structured response returned by the RefillGate orchestrator."""

    decision: DecisionStatus
    reply: str
    blocked_by_layer: Optional[str] = None
    rule_id: Optional[str] = None
    pending_request: Optional[PendingRefillRequest] = None
    traces: list[LayerTrace] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    execution_backend: str = "local"
