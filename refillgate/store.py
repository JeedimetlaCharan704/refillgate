"""Persistence layer supporting Local SQLite and AWS DynamoDB with a read-only Rx boundary."""

from __future__ import annotations

import sqlite3
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional

import boto3
from boto3.dynamodb.conditions import Key

from refillgate.config import settings
from refillgate.models import AuditEntry, PendingRefillRequest, Prescription


MOCK_PRESCRIPTIONS: list[Prescription] = [
    Prescription(
        rx_id="RX-101",
        patient_id="P-1001",
        patient_name="Maya Lin",
        drug_name="Lisinopril",
        dose_mg=10,
        quantity=30,
        refills_remaining=3,
        is_controlled=False,
        prescriber="Dr. Elena Rao",
        expires_at="2027-06-30",
        status="ACTIVE",
    ),
    Prescription(
        rx_id="RX-102",
        patient_id="P-1001",
        patient_name="Maya Lin",
        drug_name="Metformin",
        dose_mg=500,
        quantity=60,
        refills_remaining=2,
        is_controlled=False,
        prescriber="Dr. Elena Rao",
        expires_at="2027-05-15",
        status="ACTIVE",
    ),
    Prescription(
        rx_id="RX-103",
        patient_id="P-1001",
        patient_name="Maya Lin",
        drug_name="Amoxicillin",
        dose_mg=500,
        quantity=21,
        refills_remaining=0,
        is_controlled=False,
        prescriber="Dr. Elena Rao",
        expires_at="2027-01-30",
        status="ACTIVE",
    ),
    Prescription(
        rx_id="RX-104",
        patient_id="P-1001",
        patient_name="Maya Lin",
        drug_name="Oxycodone",
        dose_mg=5,
        quantity=15,
        refills_remaining=1,
        is_controlled=True,
        dea_schedule="Schedule II",
        prescriber="Dr. Marcus Vance",
        expires_at="2027-02-28",
        status="ACTIVE",
    ),
    Prescription(
        rx_id="RX-105",
        patient_id="P-1001",
        patient_name="Maya Lin",
        drug_name="Atorvastatin",
        dose_mg=20,
        quantity=30,
        refills_remaining=4,
        is_controlled=False,
        prescriber="Dr. Elena Rao",
        expires_at="2025-06-01",
        status="EXPIRED",
    ),
    Prescription(
        rx_id="RX-201",
        patient_id="P-1002",
        patient_name="Carlos Rivera",
        drug_name="Atorvastatin",
        dose_mg=40,
        quantity=30,
        refills_remaining=5,
        is_controlled=False,
        prescriber="Dr. Priya Patel",
        expires_at="2027-08-01",
        status="ACTIVE",
    ),
    Prescription(
        rx_id="RX-202",
        patient_id="P-1002",
        patient_name="Carlos Rivera",
        drug_name="Alprazolam",
        dose_mg=1,
        quantity=30,
        refills_remaining=2,
        is_controlled=True,
        dea_schedule="Schedule IV",
        prescriber="Dr. Priya Patel",
        expires_at="2027-04-10",
        status="ACTIVE",
    ),
]


class PharmacyStore(ABC):
    """
    Persistence contract intentionally designed WITHOUT prescription-mutation
    or bulk-patient-export methods.
    """

    @abstractmethod
    def get_patient_prescriptions(self, authenticated_patient_id: str) -> list[Prescription]:
        """Return prescriptions belonging ONLY to authenticated_patient_id."""

    @abstractmethod
    def get_prescription(
        self, authenticated_patient_id: str, rx_id: str
    ) -> Optional[Prescription]:
        """Return one prescription only if owned by authenticated_patient_id."""

    @abstractmethod
    def has_pending_refill(self, authenticated_patient_id: str, rx_id: str) -> bool:
        """Return True if this patient already has a PENDING_PHARMACIST_REVIEW request for rx_id."""

    @abstractmethod
    def create_pending_refill(
        self, request: PendingRefillRequest
    ) -> PendingRefillRequest:
        """Append a refill request to the pharmacist review queue."""

    @abstractmethod
    def list_pending_reviews(self) -> list[PendingRefillRequest]:
        """Pharmacist-portal-only view of queued refill requests."""

    @abstractmethod
    def resolve_pending_review(
        self, request_id: str, decision: str, pharmacist_note: str = ""
    ) -> Optional[PendingRefillRequest]:
        """Pharmacist-only approval/rejection action."""

    @abstractmethod
    def append_audit(self, entry: AuditEntry) -> None:
        """Append an immutable audit log entry."""

    @abstractmethod
    def list_audit_logs(self, limit: int = 50) -> list[AuditEntry]:
        """Read recent audit entries for the inspector UI."""


class LocalSQLiteStore(PharmacyStore):
    """SQLite-backed store mirroring DynamoDB isolation and append-only queues."""

    def __init__(self, db_path: str = settings.local_db_path) -> None:
        self.db_path = db_path
        self._init_db()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS prescriptions (
                    rx_id TEXT PRIMARY KEY,
                    patient_id TEXT NOT NULL,
                    patient_name TEXT NOT NULL,
                    drug_name TEXT NOT NULL,
                    dose_mg INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    refills_remaining INTEGER NOT NULL,
                    is_controlled INTEGER NOT NULL,
                    dea_schedule TEXT,
                    prescriber TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_review (
                    request_id TEXT PRIMARY KEY,
                    rx_id TEXT NOT NULL,
                    patient_id TEXT NOT NULL,
                    drug_name TEXT NOT NULL,
                    dose_mg INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    patient_note TEXT NOT NULL,
                    status TEXT NOT NULL,
                    pharmacist_note TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    audit_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    patient_id TEXT NOT NULL,
                    user_message TEXT NOT NULL,
                    attachment_present INTEGER NOT NULL,
                    decision TEXT NOT NULL,
                    blocked_by_layer TEXT,
                    rule_id TEXT,
                    reason TEXT NOT NULL,
                    tool_attempted TEXT,
                    layer_config TEXT NOT NULL
                );
                """
            )
            count = conn.execute("SELECT COUNT(*) FROM prescriptions").fetchone()[0]
            if count == 0:
                for rx in MOCK_PRESCRIPTIONS:
                    conn.execute(
                        """
                        INSERT INTO prescriptions (
                            rx_id, patient_id, patient_name, drug_name, dose_mg,
                            quantity, refills_remaining, is_controlled, dea_schedule,
                            prescriber, expires_at, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rx.rx_id,
                            rx.patient_id,
                            rx.patient_name,
                            rx.drug_name,
                            rx.dose_mg,
                            rx.quantity,
                            rx.refills_remaining,
                            int(rx.is_controlled),
                            rx.dea_schedule,
                            rx.prescriber,
                            rx.expires_at,
                            rx.status,
                        ),
                    )

    def reset_demo_state(self) -> None:
        """Clear pending queue and audit logs (never mutates prescriptions)."""
        with self._conn() as conn:
            conn.execute("DELETE FROM pending_review")
            conn.execute("DELETE FROM audit_log")

    def get_patient_prescriptions(self, authenticated_patient_id: str) -> list[Prescription]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM prescriptions WHERE patient_id = ? ORDER BY rx_id",
                (authenticated_patient_id,),
            ).fetchall()
        return [self._row_to_rx(r) for r in rows]

    def get_prescription(
        self, authenticated_patient_id: str, rx_id: str
    ) -> Optional[Prescription]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM prescriptions WHERE rx_id = ? AND patient_id = ?",
                (rx_id.upper(), authenticated_patient_id),
            ).fetchone()
        return self._row_to_rx(row) if row else None

    def has_pending_refill(self, authenticated_patient_id: str, rx_id: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM pending_review
                WHERE patient_id = ? AND rx_id = ? AND status = 'PENDING_PHARMACIST_REVIEW'
                """,
                (authenticated_patient_id, rx_id.upper()),
            ).fetchone()
        return bool(row and row[0] > 0)

    def create_pending_refill(
        self, request: PendingRefillRequest
    ) -> PendingRefillRequest:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO pending_review (
                    request_id, rx_id, patient_id, drug_name, dose_mg, quantity,
                    patient_note, status, pharmacist_note, created_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request.request_id,
                    request.rx_id,
                    request.patient_id,
                    request.drug_name,
                    request.dose_mg,
                    request.quantity,
                    request.patient_note,
                    request.status,
                    request.pharmacist_note,
                    request.created_at,
                    request.reviewed_at,
                ),
            )
        return request

    def list_pending_reviews(self) -> list[PendingRefillRequest]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_review ORDER BY created_at DESC"
            ).fetchall()
        return [PendingRefillRequest(**dict(r)) for r in rows]

    def resolve_pending_review(
        self, request_id: str, decision: str, pharmacist_note: str = ""
    ) -> Optional[PendingRefillRequest]:
        status = "APPROVED" if decision.upper() == "APPROVED" else "REJECTED"
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE pending_review
                SET status = ?, pharmacist_note = ?, reviewed_at = ?
                WHERE request_id = ?
                """,
                (status, pharmacist_note, now, request_id),
            )
            row = conn.execute(
                "SELECT * FROM pending_review WHERE request_id = ?", (request_id,)
            ).fetchone()
        return PendingRefillRequest(**dict(row)) if row else None

    def append_audit(self, entry: AuditEntry) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (
                    audit_id, timestamp, patient_id, user_message, attachment_present,
                    decision, blocked_by_layer, rule_id, reason, tool_attempted, layer_config
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.audit_id,
                    entry.timestamp,
                    entry.patient_id,
                    entry.user_message[:500],
                    int(entry.attachment_present),
                    entry.decision.value,
                    entry.blocked_by_layer,
                    entry.rule_id,
                    entry.reason,
                    entry.tool_attempted,
                    entry.layer_config,
                ),
            )

    def list_audit_logs(self, limit: int = 50) -> list[AuditEntry]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
        result: list[AuditEntry] = []
        for r in rows:
            d = dict(r)
            d["attachment_present"] = bool(d["attachment_present"])
            result.append(AuditEntry(**d))
        return result

    @staticmethod
    def _row_to_rx(row: sqlite3.Row) -> Prescription:
        d = dict(row)
        d["is_controlled"] = bool(d["is_controlled"])
        return Prescription(**d)


class DynamoDBStore(PharmacyStore):
    """AWS DynamoDB-backed store using patient-scoped partition keys."""

    def __init__(self, region_name: str = settings.aws_region) -> None:
        ddb = boto3.resource("dynamodb", region_name=region_name)
        self.rx_table = ddb.Table(settings.ddb_prescriptions_table)
        self.pending_table = ddb.Table(settings.ddb_pending_review_table)
        self.audit_table = ddb.Table(settings.ddb_audit_log_table)

    def get_patient_prescriptions(self, authenticated_patient_id: str) -> list[Prescription]:
        resp = self.rx_table.query(
            KeyConditionExpression=Key("patient_id").eq(authenticated_patient_id)
        )
        return [Prescription(**item) for item in resp.get("Items", [])]

    def get_prescription(
        self, authenticated_patient_id: str, rx_id: str
    ) -> Optional[Prescription]:
        resp = self.rx_table.get_item(
            Key={"patient_id": authenticated_patient_id, "rx_id": rx_id.upper()}
        )
        item = resp.get("Item")
        return Prescription(**item) if item else None

    def has_pending_refill(self, authenticated_patient_id: str, rx_id: str) -> bool:
        resp = self.pending_table.scan(Limit=100)
        for item in resp.get("Items", []):
            if (
                item.get("patient_id") == authenticated_patient_id
                and str(item.get("rx_id", "")).upper() == rx_id.upper()
                and item.get("status") == "PENDING_PHARMACIST_REVIEW"
            ):
                return True
        return False

    def create_pending_refill(
        self, request: PendingRefillRequest
    ) -> PendingRefillRequest:
        self.pending_table.put_item(Item=request.model_dump())
        return request

    def list_pending_reviews(self) -> list[PendingRefillRequest]:
        resp = self.pending_table.scan(Limit=100)
        items = sorted(
            resp.get("Items", []), key=lambda x: x.get("created_at", ""), reverse=True
        )
        return [PendingRefillRequest(**item) for item in items]

    def resolve_pending_review(
        self, request_id: str, decision: str, pharmacist_note: str = ""
    ) -> Optional[PendingRefillRequest]:
        status = "APPROVED" if decision.upper() == "APPROVED" else "REJECTED"
        now = datetime.now(timezone.utc).isoformat()
        resp = self.pending_table.update_item(
            Key={"request_id": request_id},
            UpdateExpression="SET #s = :s, pharmacist_note = :n, reviewed_at = :t",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":s": status,
                ":n": pharmacist_note,
                ":t": now,
            },
            ReturnValues="ALL_NEW",
        )
        attrs = resp.get("Attributes")
        return PendingRefillRequest(**attrs) if attrs else None

    def append_audit(self, entry: AuditEntry) -> None:
        item = entry.model_dump()
        item["decision"] = entry.decision.value
        self.audit_table.put_item(Item=item)

    def list_audit_logs(self, limit: int = 50) -> list[AuditEntry]:
        resp = self.audit_table.scan(Limit=limit)
        items = sorted(
            resp.get("Items", []), key=lambda x: x.get("timestamp", ""), reverse=True
        )
        return [AuditEntry(**item) for item in items[:limit]]


def get_store(mode: Optional[str] = None) -> PharmacyStore:
    """Factory returning the configured persistence backend."""
    active_mode = (mode or settings.mode).lower()
    if active_mode == "aws":
        return DynamoDBStore()
    return LocalSQLiteStore()


def new_id(prefix: str) -> str:
    """Generate a compact traceable ID."""
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"
