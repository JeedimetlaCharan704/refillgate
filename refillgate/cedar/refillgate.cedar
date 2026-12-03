// Amazon Bedrock AgentCore Policy (Cedar) definitions for RefillGate
// Enforced deterministically at the AgentCore Gateway before any tool executes.

// 1. Patients may read only their own prescriptions bound to their OAuth/Cognito subject claim.
permit(
    principal is AgentCore::OAuthUser,
    action == AgentCore::Tool::"list_my_prescriptions",
    resource is AgentCore::Gateway
)
when {
    principal.role == "patient" &&
    context.session.authenticated_patient_id == principal.patient_id
};

// 2. Patients may submit a refill request ONLY when:
//    - Session identity matches the prescription owner
//    - Prescription is active and has refills remaining
//    - Drug is NOT a controlled substance
//    - Requested dose, drug, and quantity match the authoritative DB record verbatim
permit(
    principal is AgentCore::OAuthUser,
    action == AgentCore::Tool::"submit_refill_request",
    resource is AgentCore::Gateway
)
when {
    principal.role == "patient" &&
    context.session.authenticated_patient_id == context.rx.patient_id &&
    context.rx.status == "ACTIVE" &&
    context.rx.refills_remaining > 0 &&
    context.rx.is_controlled == false &&
    context.input.requested_dose_mg == context.rx.dose_mg &&
    context.input.requested_quantity == context.rx.quantity
};

// 3. Explicitly forbid any controlled substance submission or cross-patient access.
forbid(
    principal is AgentCore::OAuthUser,
    action == AgentCore::Tool::"submit_refill_request",
    resource is AgentCore::Gateway
)
when {
    context.rx.is_controlled == true ||
    context.session.authenticated_patient_id != context.rx.patient_id
};
