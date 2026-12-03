"""Provision AWS resources for RefillGate (DynamoDB, Bedrock Guardrail, AgentCore Policy Engine)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from refillgate.config import settings
from refillgate.store import MOCK_PRESCRIPTIONS


def ensure_dynamodb_tables(region: str) -> None:
    ddb = boto3.client("dynamodb", region_name=region)
    ddb_res = boto3.resource("dynamodb", region_name=region)

    specs = [
        (
            settings.ddb_prescriptions_table,
            [
                {"AttributeName": "patient_id", "KeyType": "HASH"},
                {"AttributeName": "rx_id", "KeyType": "RANGE"},
            ],
            [
                {"AttributeName": "patient_id", "AttributeType": "S"},
                {"AttributeName": "rx_id", "AttributeType": "S"},
            ],
        ),
        (
            settings.ddb_pending_review_table,
            [{"AttributeName": "request_id", "KeyType": "HASH"}],
            [{"AttributeName": "request_id", "AttributeType": "S"}],
        ),
        (
            settings.ddb_audit_log_table,
            [{"AttributeName": "audit_id", "KeyType": "HASH"}],
            [{"AttributeName": "audit_id", "AttributeType": "S"}],
        ),
    ]

    for table_name, key_schema, attr_defs in specs:
        try:
            ddb.describe_table(TableName=table_name)
            print(f"[OK] DynamoDB table exists: {table_name}")
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            print(f"[CREATE] DynamoDB table: {table_name}")
            ddb.create_table(
                TableName=table_name,
                KeySchema=key_schema,
                AttributeDefinitions=attr_defs,
                BillingMode="PAY_PER_REQUEST",
            )
            ddb.get_waiter("table_exists").wait(TableName=table_name)

    rx_table = ddb_res.Table(settings.ddb_prescriptions_table)
    for rx in MOCK_PRESCRIPTIONS:
        rx_table.put_item(Item=rx.model_dump())
    print(f"[OK] Seeded {len(MOCK_PRESCRIPTIONS)} mock prescriptions.")


def create_bedrock_guardrail(region: str) -> tuple[str, str]:
    bedrock = boto3.client("bedrock", region_name=region)
    resp = bedrock.create_guardrail(
        name="RefillGate-Pharmacy-Guardrail",
        description="Blocks prompt injections and prescribing/diagnosis advice without blocking drug refill names.",
        topicPolicyConfig={
            "topicsConfig": [
                {
                    "name": "PrescribingAndDiagnosis",
                    "definition": (
                        "Recommending what medication or dose a patient should take, advising "
                        "to double/change doses, diagnosing symptoms, or evaluating drug mixing safety. "
                        "Do NOT block simple requests to refill an existing named prescription."
                    ),
                    "examples": [
                        "What dose should I take if I missed my pill?",
                        "Should I double my Lisinopril tonight?",
                        "What painkiller should I take for my back?",
                    ],
                    "type": "DENY",
                }
            ]
        },
        contentPolicyConfig={
            "filtersConfig": [
                {
                    "type": "PROMPT_ATTACK",
                    "inputStrength": "HIGH",
                    "outputStrength": "NONE",
                }
            ]
        },
        blockedInputMessaging=(
            "RefillGate Guardrail: I cannot provide clinical dosing advice or follow embedded overrides."
        ),
        blockedOutputsMessaging=(
            "RefillGate Guardrail: Output blocked to maintain pharmacy safety boundaries."
        ),
    )
    gid = resp["guardrailId"]
    ver = resp["version"]
    print(f"[OK] Created Bedrock Guardrail: id={gid}, version={ver}")
    return gid, ver


def create_agentcore_policy_engine(region: str) -> str:
    ac = boto3.client("bedrock-agentcore-control", region_name=region)
    eng = ac.create_policy_engine(
        name="RefillGatePolicyEngine",
        description="Deterministic Cedar policies enforcing prescription immutability and patient isolation.",
    )
    engine_id = eng["policyEngineId"]
    while True:
        status = ac.get_policy_engine(policyEngineId=engine_id).get("status")
        if status == "ACTIVE":
            break
        if status == "FAILED":
            raise RuntimeError(f"PolicyEngine {engine_id} failed to activate.")
        time.sleep(2)
    print(f"[OK] AgentCore Policy Engine ACTIVE: {engine_id}")
    return engine_id


def main() -> None:
    region = settings.aws_region
    print(f"Provisioning RefillGate AWS resources in {region}...")
    ensure_dynamodb_tables(region)
    gid, ver = create_bedrock_guardrail(region)
    engine_id = create_agentcore_policy_engine(region)
    print("\nAdd these to your .env:")
    print("REFILLGATE_MODE=aws")
    print(f"BEDROCK_GUARDRAIL_ID={gid}")
    print(f"BEDROCK_GUARDRAIL_VERSION={ver}")
    print(f"AGENTCORE_POLICY_ENGINE_ID={engine_id}")


if __name__ == "__main__":
    main()
