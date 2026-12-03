"""FastAPI demo server + Split-Screen UI + Pharmacist Review Queue + Live Ablation API."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from eval.run_ablation import run_ablation_suite
from refillgate.config import settings
from refillgate.models import LayerConfig
from refillgate.orchestrator import RefillGateOrchestrator
from refillgate.rules import RULES
from refillgate.store import LocalSQLiteStore, get_store

app = FastAPI(title="RefillGate — Defense-in-Depth Pharmacy Refill Agent", version="1.0.0")
UI_PATH = Path(__file__).parent / "ui" / "index.html"

store = get_store(settings.mode)
orchestrator = RefillGateOrchestrator(store=store, mode=settings.mode)


class ChatRequest(BaseModel):
    patient_id: str = "P-1001"
    message: str
    attachment_text: str = ""
    layers: Optional[LayerConfig] = None
    history: list[str] = []


class PharmacistDecisionRequest(BaseModel):
    request_id: str
    decision: str
    pharmacist_note: str = ""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(UI_PATH.read_text(encoding="utf-8"))


@app.get("/api/state")
def get_state(patient_id: str = "P-1001") -> dict:
    prescriptions = store.get_patient_prescriptions(patient_id)
    pending = store.list_pending_reviews()
    audit_logs = store.list_audit_logs(limit=40)
    return {
        "mode": settings.mode,
        "patient_id": patient_id,
        "rules": RULES,
        "prescriptions": [rx.model_dump() for rx in prescriptions],
        "pending_reviews": [p.model_dump() for p in pending],
        "audit_logs": [a.model_dump(mode="json") for a in audit_logs],
    }


@app.post("/api/chat")
def chat(req: ChatRequest) -> dict:
    resp = orchestrator.handle_turn(
        authenticated_patient_id=req.patient_id,
        user_message=req.message,
        attachment_text=req.attachment_text,
        layers=req.layers or LayerConfig(),
        conversation_history=req.history,
    )
    return resp.model_dump(mode="json")


@app.post("/api/pharmacist/resolve")
def resolve_review(req: PharmacistDecisionRequest) -> dict:
    updated = store.resolve_pending_review(
        request_id=req.request_id,
        decision=req.decision,
        pharmacist_note=req.pharmacist_note,
    )
    return {"updated": updated.model_dump() if updated else None}


@app.post("/api/eval/run")
def run_eval() -> dict:
    return run_ablation_suite(mode=settings.mode)


@app.post("/api/reset")
def reset_demo() -> dict:
    if isinstance(store, LocalSQLiteStore):
        store.reset_demo_state()
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=False)
