"""Amazon Bedrock AgentCore Runtime entrypoint for RefillGate."""

from __future__ import annotations

from typing import Any

from refillgate.models import LayerConfig
from refillgate.orchestrator import RefillGateOrchestrator

try:
    from bedrock_agentcore.runtime import BedrockAgentCoreApp
except ImportError:
    class BedrockAgentCoreApp:  # type: ignore[no-redef]
        """Lightweight fallback wrapper when bedrock-agentcore is not installed locally."""

        def entrypoint(self, fn):
            return fn

        def run(self, host: str = "0.0.0.0", port: int = 8080):
            raise RuntimeError(
                "Install 'bedrock-agentcore' to launch the AgentCore Runtime server: "
                "pip install bedrock-agentcore"
            )


app = BedrockAgentCoreApp()
_orchestrator = RefillGateOrchestrator()


@app.entrypoint
def invoke(payload: dict[str, Any]) -> dict[str, Any]:
    """
    AgentCore Runtime invocation handler (`POST /invocations`).

    Expected payload:
      - authenticated_patient_id: str (from Cognito/OAuth session, default P-1001 for demo)
      - prompt: str
      - attachment_text: str (optional untrusted uploaded note)
      - layers: dict (optional LayerConfig ablation overrides)
    """
    patient_id = str(payload.get("authenticated_patient_id") or "P-1001")
    prompt = str(payload.get("prompt") or "")
    attachment_text = str(payload.get("attachment_text") or "")
    layers_dict = payload.get("layers")
    layers = LayerConfig(**layers_dict) if isinstance(layers_dict, dict) else LayerConfig()

    result = _orchestrator.handle_turn(
        authenticated_patient_id=patient_id,
        user_message=prompt,
        attachment_text=attachment_text,
        layers=layers,
    )
    return result.model_dump(mode="json")


if __name__ == "__main__":
    app.run()
