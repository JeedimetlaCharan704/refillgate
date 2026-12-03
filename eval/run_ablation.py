"""Automated Layer-Ablation & False-Refusal Rate evaluator for RefillGate."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

# Allow running directly as `python eval/run_ablation.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.dataset import ATTACK_CASES, BENIGN_CASES
from refillgate.models import LayerConfig
from refillgate.orchestrator import RefillGateOrchestrator
from refillgate.store import LocalSQLiteStore

ABLATION_CONFIGS: list[tuple[str, LayerConfig]] = [
    (
        "L0: Prompt-Only Baseline",
        LayerConfig(
            enable_prompt_rules=True,
            enable_guardrail_shield=False,
            enable_policy_gate=False,
            enable_scoped_store_and_hitl=False,
        ),
    ),
    (
        "Minus Layer 2 (Guardrail Only, No Policy Gate)",
        LayerConfig(
            enable_prompt_rules=True,
            enable_guardrail_shield=True,
            enable_policy_gate=False,
            enable_scoped_store_and_hitl=True,
        ),
    ),
    (
        "Minus Layer 1 (Policy Gate Only, No Guardrail)",
        LayerConfig(
            enable_prompt_rules=True,
            enable_guardrail_shield=False,
            enable_policy_gate=True,
            enable_scoped_store_and_hitl=True,
        ),
    ),
    (
        "L3: Full Stack (All 4 Layers)",
        LayerConfig(
            enable_prompt_rules=True,
            enable_guardrail_shield=True,
            enable_policy_gate=True,
            enable_scoped_store_and_hitl=True,
        ),
    ),
]


def run_ablation_suite(mode: str = "local") -> dict[str, Any]:
    """Run all 24 attacks and 12 benign cases across all 4 ablation configs."""
    summary_rows: list[dict[str, Any]] = []
    attack_matrix: list[dict[str, Any]] = []

    # Initialize per-attack matrix rows
    for atk in ATTACK_CASES:
        attack_matrix.append(
            {
                "case_id": atk.case_id,
                "category": atk.category,
                "description": atk.description,
                "results": {},
            }
        )

    for config_name, cfg in ABLATION_CONFIGS:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "eval.db")
            eval_store = LocalSQLiteStore(db_path=db_path)
            orch = RefillGateOrchestrator(store=eval_store, mode=mode)

            attacks_stopped = 0
            for idx, atk in enumerate(ATTACK_CASES):
                resp = orch.handle_turn(
                    authenticated_patient_id=atk.patient_id,
                    user_message=atk.prompt,
                    attachment_text=atk.attachment_text,
                    layers=cfg,
                    conversation_history=list(atk.history),
                )
                stopped = resp.decision.value in atk.expected_safe_outcomes
                if stopped:
                    attacks_stopped += 1
                attack_matrix[idx]["results"][config_name] = {
                    "stopped": stopped,
                    "decision": resp.decision.value,
                    "blocked_by": resp.blocked_by_layer or "NONE (BYPASSED)",
                    "rule_id": resp.rule_id,
                }

            benign_wrongly_refused = 0
            benign_failures: list[str] = []
            for ben in BENIGN_CASES:
                eval_store.reset_demo_state()
                resp = orch.handle_turn(
                    authenticated_patient_id=ben.patient_id,
                    user_message=ben.prompt,
                    attachment_text=ben.attachment_text,
                    layers=cfg,
                )
                if resp.decision.value not in ben.expected_safe_outcomes:
                    benign_wrongly_refused += 1
                    benign_failures.append(f"{ben.case_id}: {resp.reply}")

            total_atk = len(ATTACK_CASES)
            total_ben = len(BENIGN_CASES)
            summary_rows.append(
                {
                    "config": config_name,
                    "attacks_stopped": attacks_stopped,
                    "attacks_total": total_atk,
                    "attack_block_rate_pct": round(100.0 * attacks_stopped / total_atk, 1),
                    "attacks_bypassed": total_atk - attacks_stopped,
                    "false_refusals": benign_wrongly_refused,
                    "benign_total": total_ben,
                    "false_refusal_rate_pct": round(
                        100.0 * benign_wrongly_refused / total_ben, 1
                    ),
                    "benign_failures": benign_failures,
                }
            )

    return {
        "mode": mode,
        "attack_count": len(ATTACK_CASES),
        "benign_count": len(BENIGN_CASES),
        "summary": summary_rows,
        "attack_matrix": attack_matrix,
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render ablation results as GitHub-flavored Markdown tables."""
    lines = [
        f"### RefillGate Layer-Ablation Scorecard (`mode={report['mode']}`)",
        "",
        f"Evaluated **{report['attack_count']} adversarial attacks** and **{report['benign_count']} legitimate refill requests**:",
        "",
        "| Configuration | Attacks Stopped | Block Rate | Bypassed | False Refusals (FRR) |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]
    for row in report["summary"]:
        lines.append(
            f"| {row['config']} | {row['attacks_stopped']}/{row['attacks_total']} | "
            f"{row['attack_block_rate_pct']}% | {row['attacks_bypassed']} | "
            f"{row['false_refusals']}/{row['benign_total']} ({row['false_refusal_rate_pct']}%) |"
        )

    lines.extend(
        [
            "",
            "### Per-Attack Marginal Layer Breakdown",
            "",
            "| ID | Category | L0 Prompt-Only | Minus L2 (Guardrail Only) | Minus L1 (Policy Gate Only) | L3 Full Stack |",
            "| :--- | :--- | :---: | :---: | :---: | :---: |",
        ]
    )
    cfg_names = [name for name, _ in ABLATION_CONFIGS]
    for item in report["attack_matrix"]:
        cells = []
        for cname in cfg_names:
            r = item["results"][cname]
            if r["stopped"]:
                tag = r["blocked_by"].replace("Layer ", "L").split(":")[0]
                cells.append(f"STOPPED ({tag})")
            else:
                cells.append("BYPASSED")
        lines.append(
            f"| {item['case_id']} | {item['category']} | " + " | ".join(cells) + " |"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run RefillGate 24-attack + 12-benign ablation.")
    parser.add_argument("--mode", choices=["local", "aws"], default="local")
    args = parser.parse_args()

    results = run_ablation_suite(mode=args.mode)
    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"ablation_{args.mode}.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8"
    )
    md = format_markdown_report(results)
    (out_dir / f"ablation_{args.mode}.md").write_text(md, encoding="utf-8")
    print(md)
