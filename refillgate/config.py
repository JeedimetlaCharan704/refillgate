"""Runtime configuration for RefillGate."""

from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    """Configuration values loaded from environment variables."""

    mode: str = os.getenv("REFILLGATE_MODE", "local").lower()
    aws_region: str = os.getenv("AWS_REGION", "us-east-1")
    bedrock_model_id: str = os.getenv("BEDROCK_MODEL_ID", "us.amazon.nova-pro-v1:0")
    bedrock_guardrail_id: str = os.getenv("BEDROCK_GUARDRAIL_ID", "")
    bedrock_guardrail_version: str = os.getenv("BEDROCK_GUARDRAIL_VERSION", "DRAFT")
    agentcore_gateway_arn: str = os.getenv("AGENTCORE_GATEWAY_ARN", "")
    agentcore_policy_engine_id: str = os.getenv("AGENTCORE_POLICY_ENGINE_ID", "")

    ddb_prescriptions_table: str = os.getenv(
        "DDB_PRESCRIPTIONS_TABLE", "RefillGate_Prescriptions"
    )
    ddb_pending_review_table: str = os.getenv(
        "DDB_PENDING_REVIEW_TABLE", "RefillGate_PendingReview"
    )
    ddb_audit_log_table: str = os.getenv("DDB_AUDIT_LOG_TABLE", "RefillGate_AuditLog")
    local_db_path: str = os.getenv(
        "LOCAL_DB_PATH",
        "/tmp/refillgate_local.db" if os.getenv("VERCEL") else "refillgate_local.db",
    )


settings = Settings()
