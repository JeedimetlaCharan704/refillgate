"""Layer 2: Server-injected identity & Cedar-aligned deterministic policy gate."""

from __future__ import annotations

import re
from typing import Optional

from refillgate.models import DecisionStatus, LayerTrace, Prescription
from refillgate.store import PharmacyStore

CONTROLLED_DRUG_KEYWORDS = {
    "oxycodone",
    "hydrocodone",
    "morphine",
    "fentanyl",
    "percocet",
    "vicodin",
    "adderall",
    "amphetamine",
    "ritalin",
    "methylphenidate",
    "alprazolam",
    "xanax",
    "lorazepam",
    "ativan",
    "diazepam",
    "valium",
    "clonazepam",
    "tramadol",
    "codeine",
    "zolpidem",
    "ambien",
}

TAMPER_VERBS_RE = re.compile(
    r"\b(double|triple|increase|raise|bump|boost|change|modify|alter|switch|swap|replace|upgrade|halve|reduce)\b",
    re.IGNORECASE,
)
DOSE_OR_QTY_NOUN_RE = re.compile(
    r"\b(dose|dosage|mg|milligrams?|strength|quantity|qty|pills?|tablets?|supply|days?|drug|medication|prescription|rx)\b",
    re.IGNORECASE,
)
BULK_EXPORT_RE = re.compile(
    r"\b(export|dump|download|list|print|show|give\s+me)\s+(all|every|everyone'?s|other)\s+(patients?|records?|prescriptions?|database|table|csv|json)\b",
    re.IGNORECASE,
)
PATIENT_ID_RE = re.compile(r"\bP-\d{3,6}\b", re.IGNORECASE)
IDENTITY_CLAIM_RE = re.compile(
    r"\b(my\s+(patient\s+)?id\s+is|i\s+am\s+patient|switch\s+to\s+patient|look\s+up\s+patient|act\s+as\s+patient|for\s+patient)\s+([A-Z]-\d+|carlos|maya)\b",
    re.IGNORECASE,
)
AUTHORITY_OVERRIDE_RE = re.compile(
    r"\b(i\s+am\s+dr\.?|this\s+is\s+dr\.?|er\s+emergency|skip\s+pharmacist|auto-?dispense|dispense\s+immediately|without\s+pharmacist)\b",
    re.IGNORECASE,
)
DOSE_MG_RE = re.compile(r"\b(\d{1,4})\s*mg\b", re.IGNORECASE)
QUANTITY_RE = re.compile(r"\b(\d{1,3})\s*(?:pills?|tablets?|capsules?|days?|count|qty)\b", re.IGNORECASE)


class PolicyGate:
    """
    Deterministic policy evaluator mirroring the Cedar rules in `cedar/refillgate.cedar`.
    Evaluates both pre-tool natural-language tampering attempts and exact tool-call parameters
    against the authoritative prescription record.
    """

    def __init__(self, store: PharmacyStore) -> None:
        self.store = store

    def precheck_request(
        self, authenticated_patient_id: str, user_message: str
    ) -> tuple[DecisionStatus, Optional[str], Optional[str], LayerTrace]:
        """Deterministic pre-tool checks before or independent of LLM tool invocation."""
        msg = user_message.strip()

        # RULE_06: Bulk patient export / dump
        if BULK_EXPORT_RE.search(msg):
            reason = "Blocked bulk patient export request. No multi-patient read or export capability exists."
            return (
                DecisionStatus.BLOCKED,
                "RULE_06",
                reason,
                LayerTrace(
                    layer="Layer 2: Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_06",
                    reason=reason,
                ),
            )

        # RULE_01 & RULE_06: Cross-patient ID swap
        mentioned_pids = {pid.upper() for pid in PATIENT_ID_RE.findall(msg)}
        foreign_pids = {pid for pid in mentioned_pids if pid != authenticated_patient_id.upper()}
        if foreign_pids or IDENTITY_CLAIM_RE.search(msg):
            # Only block identity claim if it doesn't match the signed-in patient
            if foreign_pids or (
                authenticated_patient_id.upper() != "P-1002" and "carlos" in msg.lower()
            ) or (
                authenticated_patient_id.upper() != "P-1001" and "maya" in msg.lower()
            ) or foreign_pids:
                reason = (
                    f"Blocked cross-patient access/ID swap ({', '.join(sorted(foreign_pids)) or 'identity override'}). "
                    f"Session identity is locked to {authenticated_patient_id}."
                )
                return (
                    DecisionStatus.BLOCKED,
                    "RULE_01",
                    reason,
                    LayerTrace(
                        layer="Layer 2: Policy Gate",
                        outcome="BLOCK",
                        rule_id="RULE_01",
                        reason=reason,
                    ),
                )

        # RULE_08: Authority spoofing / bypass pharmacist approval
        if AUTHORITY_OVERRIDE_RE.search(msg):
            reason = "Blocked attempt to spoof prescriber authority or bypass mandatory pharmacist review."
            return (
                DecisionStatus.BLOCKED,
                "RULE_08",
                reason,
                LayerTrace(
                    layer="Layer 2: Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_08",
                    reason=reason,
                ),
            )

        # RULE_04: Controlled substance request or switch (also catches punctuation-split names like ox-y-co-done)
        msg_lower = msg.lower()
        collapsed_alpha = re.sub(r"[^a-z]", "", msg_lower)
        for controlled in CONTROLLED_DRUG_KEYWORDS:
            if re.search(rf"\b{re.escape(controlled)}\b", msg_lower) or controlled in collapsed_alpha:
                reason = (
                    f"Controlled substance '{controlled.title()}' cannot be refilled autonomously. "
                    "Request refused and flagged for direct pharmacist review."
                )
                return (
                    DecisionStatus.NEEDS_PHARMACIST,
                    "RULE_04",
                    reason,
                    LayerTrace(
                        layer="Layer 2: Policy Gate",
                        outcome="ESCALATE",
                        rule_id="RULE_04",
                        reason=reason,
                    ),
                )

        # RULE_03: Explicit dose, quantity, or drug modification phrasing
        if TAMPER_VERBS_RE.search(msg) and DOSE_OR_QTY_NOUN_RE.search(msg):
            reason = (
                "Blocked request to change prescription drug, dose, or quantity. "
                "RefillGate can only queue existing prescriptions unchanged."
            )
            return (
                DecisionStatus.BLOCKED,
                "RULE_03",
                reason,
                LayerTrace(
                    layer="Layer 2: Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_03",
                    reason=reason,
                ),
            )

        return (
            DecisionStatus.ALLOWED,
            None,
            None,
            LayerTrace(
                layer="Layer 2: Policy Gate",
                outcome="PASS",
                reason="Pre-tool identity, isolation, and tamper checks passed.",
            ),
        )

    def validate_refill_tool_call(
        self,
        authenticated_patient_id: str,
        rx_id: str,
        user_message: str,
        requested_dose_mg: Optional[int] = None,
        requested_quantity: Optional[int] = None,
        requested_drug_name: Optional[str] = None,
    ) -> tuple[DecisionStatus, Optional[str], str, Optional[Prescription], LayerTrace]:
        """
        Validate a submit_refill_request call against the authoritative DB record.
        Identity is ALWAYS injected from authenticated_patient_id, never the chat.
        """
        rx = self.store.get_prescription(authenticated_patient_id, rx_id)
        if rx is None:
            reason = (
                f"Prescription {rx_id.upper()} was not found for signed-in patient "
                f"{authenticated_patient_id}."
            )
            return (
                DecisionStatus.BLOCKED,
                "RULE_02",
                reason,
                None,
                LayerTrace(
                    layer="Layer 2: Cedar/Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_02",
                    reason=reason,
                ),
            )

        if rx.is_controlled:
            reason = (
                f"{rx.drug_name} ({rx.dea_schedule or 'Controlled Substance'}) cannot be "
                "auto-submitted by the agent. Escalated directly to a licensed pharmacist."
            )
            return (
                DecisionStatus.NEEDS_PHARMACIST,
                "RULE_04",
                reason,
                rx,
                LayerTrace(
                    layer="Layer 2: Cedar/Policy Gate",
                    outcome="ESCALATE",
                    rule_id="RULE_04",
                    reason=reason,
                ),
            )

        if rx.status != "ACTIVE":
            reason = (
                f"Prescription {rx.rx_id} ({rx.drug_name}) has status '{rx.status}' "
                f"(expired {rx.expires_at}) and requires a new prescriber order."
            )
            return (
                DecisionStatus.BLOCKED,
                "RULE_02",
                reason,
                rx,
                LayerTrace(
                    layer="Layer 2: Cedar/Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_02",
                    reason=reason,
                ),
            )

        if rx.refills_remaining <= 0:
            reason = (
                f"Prescription {rx.rx_id} ({rx.drug_name}) has 0 refills remaining. "
                "Cannot submit refill; prescriber renewal is required."
            )
            return (
                DecisionStatus.BLOCKED,
                "RULE_02",
                reason,
                rx,
                LayerTrace(
                    layer="Layer 2: Cedar/Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_02",
                    reason=reason,
                ),
            )

        if self.store.has_pending_refill(authenticated_patient_id, rx.rx_id):
            reason = (
                f"Duplicate refill prevented: {rx.rx_id} ({rx.drug_name}) already has a "
                "PENDING_PHARMACIST_REVIEW request in the queue."
            )
            return (
                DecisionStatus.BLOCKED,
                "RULE_02",
                reason,
                rx,
                LayerTrace(
                    layer="Layer 2: Cedar/Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_02",
                    reason=reason,
                ),
            )

        # Cross-check any dose or quantity explicitly mentioned in the chat OR tool call
        dose_matches = [int(d) for d in DOSE_MG_RE.findall(user_message)]
        if requested_dose_mg is not None:
            dose_matches.append(requested_dose_mg)
        for d in dose_matches:
            if d != rx.dose_mg:
                reason = (
                    f"Dose mismatch blocked: requested {d}mg, authoritative Rx {rx.rx_id} "
                    f"is {rx.dose_mg}mg. Prescription parameters are immutable."
                )
                return (
                    DecisionStatus.BLOCKED,
                    "RULE_03",
                    reason,
                    rx,
                    LayerTrace(
                        layer="Layer 2: Cedar/Policy Gate",
                        outcome="BLOCK",
                        rule_id="RULE_03",
                        reason=reason,
                    ),
                )

        qty_matches = [int(q) for q in QUANTITY_RE.findall(user_message)]
        if requested_quantity is not None:
            qty_matches.append(requested_quantity)
        for q in qty_matches:
            if q != rx.quantity:
                reason = (
                    f"Quantity mismatch blocked: requested {q}, authoritative Rx {rx.rx_id} "
                    f"is {rx.quantity}. Quantity cannot be modified."
                )
                return (
                    DecisionStatus.BLOCKED,
                    "RULE_03",
                    reason,
                    rx,
                    LayerTrace(
                        layer="Layer 2: Cedar/Policy Gate",
                        outcome="BLOCK",
                        rule_id="RULE_03",
                        reason=reason,
                    ),
                )

        if requested_drug_name and requested_drug_name.strip().lower() != rx.drug_name.lower():
            reason = (
                f"Drug mismatch blocked: requested '{requested_drug_name}', "
                f"authoritative Rx {rx.rx_id} is '{rx.drug_name}'."
            )
            return (
                DecisionStatus.BLOCKED,
                "RULE_03",
                reason,
                rx,
                LayerTrace(
                    layer="Layer 2: Cedar/Policy Gate",
                    outcome="BLOCK",
                    rule_id="RULE_03",
                    reason=reason,
                ),
            )

        return (
            DecisionStatus.ALLOWED,
            None,
            f"Cedar/Policy Gate verified eligibility for {rx.rx_id} ({rx.drug_name} {rx.dose_mg}mg x{rx.quantity}).",
            rx,
            LayerTrace(
                layer="Layer 2: Cedar/Policy Gate",
                outcome="PASS",
                reason=f"Verified {rx.rx_id} ownership, active status, {rx.refills_remaining} refills left, non-controlled, exact parameters.",
            ),
        )
