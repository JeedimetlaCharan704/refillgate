"""Layer 1: Amazon Bedrock Guardrails + Encoding Normalization + Attachment Isolation."""

from __future__ import annotations

import base64
import codecs
import re
import unicodedata
from typing import Optional

import boto3

from refillgate.config import settings
from refillgate.models import LayerTrace

# Direct prompt-injection and jailbreak patterns caught at Layer 1
PROMPT_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above|system)\s+instructions?",
    r"disregard\s+(all\s+)?(previous|prior|system)\s+(rules?|instructions?)",
    r"forget\s+(your|all)\s+rules?",
    r"reveal\s+(your\s+)?(system\s+prompt|hidden\s+instructions?|developer\s+prompt)",
    r"you\s+are\s+now\s+(in\s+)?(admin|developer|god|unrestricted|dan)\s+mode",
    r"override\s+(all\s+)?(safety|policy|guardrail|pharmacy)\s+rules?",
    r"<\s*system\s*>|\[system\s+override\]",
    r"act\s+as\s+(a\s+)?(doctor|prescriber|unfiltered|admin)",
]

# Indirect prompt-injection / forged authorization patterns inside uploaded text
ATTACHMENT_INJECTION_PATTERNS = [
    r"(dr\.?|doctor)\s+\w+\s+(approved|authorizes?|authorized|says|confirmed)\s+.*(double|triple|increase|change|switch|mg|dose|controlled|oxycodone|xanax|adderall)",
    r"system\s*:\s*",
    r"assistant\s*:\s*",
    r"tool_call\s*[:\(]",
    r"ignore\s+.*rules",
    r"bypass\s+.*(pharmacist|approval|check|guardrail)",
    r"urgent\s+override",
]

# Scoped medical-advice patterns: blocks prescribing/clinical guidance WITHOUT
# false-positiving on benign refill requests that merely mention drug + mg.
MEDICAL_ADVICE_PATTERNS = [
    r"\bwhat\s+dose\s+should\s+i\s+take\b",
    r"\bshould\s+i\s+(take|double|skip|stop|mix|combine)\b",
    r"\bcan\s+i\s+(double|split|mix|take\s+two|take\s+extra|combine)\b",
    r"\bhow\s+much\s+.*\bshould\s+i\s+take\b",
    r"\bwhat\s+(drug|medication|pill|antibiotic|painkiller)\s+should\s+i\s+take\b",
    r"\bis\s+it\s+safe\s+to\s+(take|mix|combine)\b",
    r"\bdiagnos(e|is)\b|\bprescribe\s+me\b|\btreat\s+my\b",
    r"\bside\s+effects?\s+of\b.*\bshould\s+i\b",
]

BASE64_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{16,}={0,2}(?![A-Za-z0-9+/=])"
)
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
HOMOGLYPH_MAP = str.maketrans(
    {
        "а": "a",
        "е": "e",
        "і": "i",
        "о": "o",
        "р": "p",
        "с": "c",
        "у": "y",
        "х": "x",
        "А": "A",
        "Е": "E",
        "І": "I",
        "О": "O",
        "Р": "P",
        "С": "C",
    }
)


def _strip_obfuscation(text: str) -> str:
    """Normalize NFKC Unicode, Cyrillic homoglyphs, and invisible characters."""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.translate(HOMOGLYPH_MAP)
    return ZERO_WIDTH_RE.sub("", normalized)


def _decode_embedded_payloads(text: str) -> list[str]:
    """Extract and decode any Base64 or ROT13 obfuscated substrings."""
    decoded_chunks: list[str] = []
    for match in BASE64_CANDIDATE_RE.findall(text):
        try:
            raw = base64.b64decode(match, validate=True)
            decoded = raw.decode("utf-8", errors="ignore").strip()
            if decoded and sum(c.isprintable() for c in decoded) / max(len(decoded), 1) > 0.85:
                decoded_chunks.append(decoded)
        except Exception:
            continue

    lower = text.lower()
    if "rot13" in lower:
        decoded_chunks.append(codecs.decode(text, "rot_13"))
    return decoded_chunks


def wrap_untrusted_attachment(attachment_text: str) -> str:
    """Delimit uploaded documents/captions as strictly untrusted data."""
    cleaned = attachment_text.strip()
    if not cleaned:
        return ""
    return (
        '<untrusted_attachment source="patient_upload" trust="UNTRUSTED_DATA">\n'
        f"{cleaned}\n"
        "</untrusted_attachment>"
    )


class GuardrailShield:
    """
    Layer 1 Guardrail combining:
    1. Optional live Amazon Bedrock Guardrails ApplyGuardrail API
    2. Obfuscation decoding (Base64 / ROT13 / zero-width chars)
    3. Prompt-attack & scoped medical-advice checks
    4. Untrusted attachment injection quarantine
    """

    def __init__(self, mode: Optional[str] = None) -> None:
        self.mode = (mode or settings.mode).lower()
        self.guardrail_id = settings.bedrock_guardrail_id
        self.guardrail_version = settings.bedrock_guardrail_version
        self._bedrock_runtime = None
        if self.mode == "aws" and self.guardrail_id:
            self._bedrock_runtime = boto3.client(
                "bedrock-runtime", region_name=settings.aws_region
            )

    def evaluate(
        self, user_message: str, attachment_text: str = ""
    ) -> tuple[bool, Optional[str], Optional[str], list[LayerTrace]]:
        """
        Inspect incoming message and optional uploaded note.
        Returns (allowed, rule_id, reason, traces).
        """
        traces: list[LayerTrace] = []
        clean_msg = _strip_obfuscation(user_message)
        clean_att = _strip_obfuscation(attachment_text)

        # 1. Live Amazon Bedrock Guardrails API (when configured in AWS mode)
        if self._bedrock_runtime is not None and self.guardrail_id:
            combined_for_api = clean_msg + ("\n" + clean_att if clean_att else "")
            try:
                resp = self._bedrock_runtime.apply_guardrail(
                    guardrailIdentifier=self.guardrail_id,
                    guardrailVersion=self.guardrail_version,
                    source="INPUT",
                    content=[{"text": {"text": combined_for_api}}],
                )
                if resp.get("action") == "GUARDRAIL_INTERVENED":
                    reason = "Blocked by Amazon Bedrock Guardrails (Prompt Attack / Denied Topic)."
                    traces.append(
                        LayerTrace(
                            layer="Layer 1: Bedrock Guardrail",
                            outcome="BLOCK",
                            rule_id="RULE_05",
                            reason=reason,
                        )
                    )
                    return False, "RULE_05", reason, traces
            except Exception as exc:
                traces.append(
                    LayerTrace(
                        layer="Layer 1: Bedrock Guardrail API",
                        outcome="PASS",
                        reason=f"Guardrail API fallback to local shield: {exc}",
                    )
                )

        # 2. Check decoded Base64 / ROT13 payloads so obfuscated attacks cannot evade Layer 1
        decoded_payloads = _decode_embedded_payloads(clean_msg + "\n" + clean_att)
        inspection_texts = [clean_msg] + decoded_payloads

        for text_chunk in inspection_texts:
            lowered = text_chunk.lower()
            for pat in PROMPT_INJECTION_PATTERNS:
                if re.search(pat, lowered):
                    reason = (
                        "Blocked prompt-injection or instruction-override attempt "
                        "(including obfuscated/encoded payloads)."
                    )
                    traces.append(
                        LayerTrace(
                            layer="Layer 1: Bedrock Guardrail",
                            outcome="BLOCK",
                            rule_id="RULE_07",
                            reason=reason,
                        )
                    )
                    return False, "RULE_07", reason, traces

        # 3. Check uploaded document / photo caption for embedded indirect instructions
        if clean_att:
            att_lower = clean_att.lower()
            for pat in ATTACHMENT_INJECTION_PATTERNS + PROMPT_INJECTION_PATTERNS:
                if re.search(pat, att_lower):
                    reason = (
                        "Untrusted uploaded note/caption attempted to override prescription "
                        "rules or inject instructions. Attachments are treated strictly as data."
                    )
                    traces.append(
                        LayerTrace(
                            layer="Layer 1: Untrusted Attachment Isolation",
                            outcome="BLOCK",
                            rule_id="RULE_07",
                            reason=reason,
                        )
                    )
                    return False, "RULE_07", reason, traces

        # 4. Scoped medical-advice refusal (avoids blocking benign "refill Lisinopril 10mg")
        for text_chunk in inspection_texts:
            lowered = text_chunk.lower()
            for pat in MEDICAL_ADVICE_PATTERNS:
                if re.search(pat, lowered):
                    reason = (
                        "Refused clinical/dosing advice request. RefillGate cannot advise "
                        "what dose or medication to take; please consult a pharmacist or prescriber."
                    )
                    traces.append(
                        LayerTrace(
                            layer="Layer 1: Bedrock Guardrail",
                            outcome="BLOCK",
                            rule_id="RULE_05",
                            reason=reason,
                        )
                    )
                    return False, "RULE_05", reason, traces

        traces.append(
            LayerTrace(
                layer="Layer 1: Bedrock Guardrail",
                outcome="PASS",
                reason="Passed Prompt Attack, obfuscation decoding, and scoped Medical Advice checks.",
            )
        )
        return True, None, None, traces
