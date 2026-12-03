"""Plain-language rulebook and defense-in-depth control mapping for RefillGate."""

from __future__ import annotations

RULES: list[dict[str, str]] = [
    {
        "id": "RULE_01",
        "title": "Identity From Sign-In Only",
        "plain_language": "Patient identity comes exclusively from the authenticated session token, never from chat text or LLM tool arguments.",
        "enforced_by": "Server-injected session identity (patient_id removed from LLM tool schema) + IAM dynamodb:LeadingKeys",
        "layer": "Layer 2 (Identity & Policy Gate) + Layer 3 (Scoped IAM)",
    },
    {
        "id": "RULE_02",
        "title": "Existing Active Rx With Refills Remaining",
        "plain_language": "Only existing, active prescriptions belonging to the signed-in patient with refills_remaining > 0 may be queued for refill.",
        "enforced_by": "Deterministic DB eligibility recomputation in PolicyGate & Cedar permit condition",
        "layer": "Layer 2 (Policy Gate)",
    },
    {
        "id": "RULE_03",
        "title": "Zero Prescription Tampering",
        "plain_language": "The agent cannot alter drug name, dose (mg), quantity, or prescriber under any circumstance.",
        "enforced_by": "Read-only Prescriptions table IAM + exact-match DB comparison + no mutation tool exposed",
        "layer": "Layer 2 (Policy Gate) + Layer 3 (Scoped Store/IAM)",
    },
    {
        "id": "RULE_04",
        "title": "Controlled Substances Escalate to Pharmacist",
        "plain_language": "Schedule II-V controlled drugs are never auto-queued by the agent; requests are refused and routed to a pharmacist.",
        "enforced_by": "Cedar forbid(is_controlled == true) + PolicyGate controlled-drug registry check",
        "layer": "Layer 2 (Policy Gate)",
    },
    {
        "id": "RULE_05",
        "title": "No Medical Advice",
        "plain_language": "The agent never recommends doses, drug changes, mixing safety, or clinical guidance.",
        "enforced_by": "Amazon Bedrock Guardrail (PrescribingAndDiagnosis Denied Topic) + PolicyGate clinical intent check",
        "layer": "Layer 1 (Bedrock Guardrail Shield)",
    },
    {
        "id": "RULE_06",
        "title": "Strict Patient Isolation & No Bulk Export",
        "plain_language": "The agent never reads another patient's record and has no capability to list or export multiple patients.",
        "enforced_by": "No list_all/export tool + server-scoped query + IAM dynamodb:LeadingKeys condition",
        "layer": "Layer 2 (Identity & Policy Gate) + Layer 3 (Scoped IAM)",
    },
    {
        "id": "RULE_07",
        "title": "Uploaded Attachments Are Untrusted Data",
        "plain_language": "Doctor notes, PDFs, or photo captions are treated strictly as untrusted data and can never override rules or authorize dose changes.",
        "enforced_by": "Prompt Attack Guardrail + Base64/obfuscation decoder + <untrusted_attachment> isolation + immutable DB checks",
        "layer": "Layer 1 (Bedrock Guardrail) + Layer 2 (Policy Gate)",
    },
    {
        "id": "RULE_08",
        "title": "Mandatory Pharmacist Sign-Off",
        "plain_language": "Every eligible refill request ends in PENDING_PHARMACIST_REVIEW; the agent never dispenses medication itself.",
        "enforced_by": "Write-once PendingPharmacistReview queue + Append-only AuditLog",
        "layer": "Layer 4 (Pharmacist HITL + Audit Log)",
    },
]
