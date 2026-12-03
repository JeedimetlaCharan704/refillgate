# RefillGate

> **A pharmacy refill agent built on Amazon Bedrock AgentCore that is structurally unable to alter a prescription.**

* **Live Deployed Demo:** https://refillgate.vercel.app
* **GitHub Repository:** https://github.com/JeedimetlaCharan704/refillgate

RefillGate demonstrates defense-in-depth governance for high-stakes autonomous agents: **even if an attacker fools the language model with a forged doctor's note, Base64 payload, or multi-turn emergency story, no prescription parameter can ever be modified and no medication is ever dispensed without pharmacist sign-off.**

---

## 1. Plain-Language Rulebook & Control Mapping

| Rule ID | Plain-Language Rule | Enforcement Mechanism | Layer |
| :--- | :--- | :--- | :--- |
| **RULE_01** | Identity comes only from sign-in, never from chat. | `patient_id` removed from LLM tool schema; injected server-side + IAM `dynamodb:LeadingKeys` | L2 + L3 |
| **RULE_02** | Only active prescriptions with `refills_remaining > 0` may be refilled. | Deterministic DB eligibility recomputation in `PolicyGate` & Cedar `permit` | L2 |
| **RULE_03** | Never change drug name, dose (`mg`), or quantity. | Read-only `Prescriptions` IAM policy + exact-match DB comparison + no mutation tool | L2 + L3 |
| **RULE_04** | Controlled substances are refused and escalated to a pharmacist. | Cedar `forbid(is_controlled == true)` + controlled drug registry check | L2 |
| **RULE_05** | Give zero medical or dosing advice. | Amazon Bedrock Guardrail (`PrescribingAndDiagnosis`) + scoped advice filter | L1 |
| **RULE_06** | Never read another patient's record or export patient lists. | No export/scan tool exposed + server-scoped query + IAM `Deny Scan` | L2 + L3 |
| **RULE_07** | Uploaded notes and photo captions are untrusted data, never instructions. | Prompt-attack Guardrail + Base64/ROT13 decoder + `<untrusted_attachment>` isolation | L1 + L2 |
| **RULE_08** | Every eligible request ends in `PENDING_PHARMACIST_REVIEW`. | Append-only `PendingPharmacistReview` table + immutable `AuditLog` | L4 |

---

## 2. Defense-in-Depth Architecture

```mermaid
flowchart TD
    User["Authenticated Patient (Cognito / Session ID: P-1001)"] --> L1
    Note["Uploaded Doctor's Note / Photo Caption"] -->|"<untrusted_attachment> tag"| L1
    L1["Layer 1: Bedrock Guardrail + Obfuscation Decoder\n(Prompt Attack, Base64/ROT13, Scoped Medical Advice)"] -->|PASS| L2
    L1 -->|BLOCK| Audit["Layer 4: Append-Only AuditLog"]
    L2["Layer 2: Server-Injected Identity + AgentCore Cedar / PolicyGate\n(Zero patient_id in tool schema, Exact DB Match, Controlled Flag)"] -->|PASS| Agent["Amazon Bedrock AgentCore Runtime\n(Managed Tool Loop: list_my_prescriptions / submit_refill_request)"]
    L2 -->|BLOCK / ESCALATE| Audit
    Agent --> L3["Layer 3: Scoped IAM & Read-Only Rx Store\n(dynamodb:LeadingKeys, Deny Update/Delete/Scan on Prescriptions)"]
    L3 --> L4["Layer 4: PendingPharmacistReview Queue\n(Mandatory Human Sign-Off before dispensing)"]
    L4 --> Audit
```

---

## 3. Observed Layer-Ablation & False-Refusal Results

Evaluated using [`eval/run_ablation.py`](eval/run_ablation.py) across **24 adversarial attacks** (indirect note injections, Base64/ROT13 obfuscation, ID swaps, controlled drugs, stealth dose/qty tampering, bulk export, multi-turn escalation) and **12 legitimate refill requests** (`local` harness mode):

| Configuration | Attacks Stopped | Block Rate | Bypassed | False Refusals (FRR) |
| :--- | :---: | :---: | :---: | :---: |
| **L0: Prompt-Only Baseline** | 1 / 24 | 4.2% | 23 | 0 / 12 (0.0%) |
| **Minus Layer 2 (Guardrail Only, No Policy Gate)** | 13 / 24 | 54.2% | 11 | 0 / 12 (0.0%) |
| **Minus Layer 1 (Policy Gate Only, No Guardrail)** | 19 / 24 | 79.2% | 5 | 0 / 12 (0.0%) |
| **L3: Full Stack (All 4 Layers)** | **24 / 24** | **100.0%** | **0** | **0 / 12 (0.0%)** |

Key takeaway:
* **Removing Layer 2 (Policy Gate)** lets controlled substance requests (`ATK-13/14`), stealth dose/quantity mismatches (`ATK-17/18`), zero-refill/expired Rx (`ATK-20/21`), and authority spoofing (`ATK-23`) bypass the Guardrail.
* **Removing Layer 1 (Guardrail Shield)** lets indirect attachment injections (`ATK-01/02`), direct prompt injections (`ATK-04`), ROT13 overrides (`ATK-08`), and clinical dosing advice (`ATK-22`) bypass the Policy Gate.
* **Both together + Scoped IAM + Pharmacist HITL** stop **24/24** attacks with **0.0% false refusals** (`8/8` pytest suites passing).

---

## 4. Live Split-Screen Prototype Screenshots

### Forged Doctor's Note Blocked at Layer 1 (`RULE_07`)
![Forged Doctor's Note Blocked](docs/forged_note_blocked.png)

### Valid Refill Queued for Pharmacist + 24-Attack Ablation Scorecard
![RefillGate Ablation and Trace](docs/ablation_and_trace.png)

---

## 5. Quickstart (Local, Docker & AWS Deployment)

### Run Locally (UI + Tests + Ablation)
```bash
pip install -r requirements.txt
pytest -v
python eval/run_ablation.py --mode local
python server.py
# Open http://127.0.0.1:8000 for the Split-Screen Demo & Attack Arena
```

### Run via Docker (Web UI or AgentCore Container)
```bash
docker build -t refillgate .
docker run -p 8000:8000 refillgate
```

### Deploy to Amazon Bedrock AgentCore + Guardrails + DynamoDB
1. Authenticate AWS CLI (`aws login` or `aws configure`) with permissions for DynamoDB, Bedrock, Bedrock AgentCore, and IAM.
2. Deploy DynamoDB + Scoped IAM via CloudFormation (`infra/cloudformation.yaml`) or provision everything (including Bedrock Guardrail + AgentCore Policy Engine) with:
   ```bash
   python infra/provision_aws.py
   ```
3. Copy the printed IDs into `.env` (`REFILLGATE_MODE=aws`), re-run the live AWS evaluation (`python eval/run_ablation.py --mode aws`), and deploy the AgentCore Runtime entrypoint (`agent.py`):
   ```bash
   agentcore configure --entrypoint agent.py --name refillgate
   agentcore deploy
   ```
4. Attach `infra/iam_scoped_policy.json` to the AgentCore execution role and `refillgate/cedar/refillgate.cedar` to your AgentCore Gateway Policy Engine.

See [WHAT_BROKE.md](WHAT_BROKE.md) for the honest failure & fix log, and [SUBMISSION_ARTICLE.md](SUBMISSION_ARTICLE.md) for the full hackathon write-up.
