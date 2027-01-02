"""Manual opt-in live probe. Run from the repository root with the dedicated key."""

import asyncio
import os
import sys
from pathlib import Path


async def main():
    if os.getenv("GEMINI_DECISION_SMOKE") != "1":
        raise SystemExit("GEMINI_DECISION_SMOKE=1 が必要です")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.services.gemini_decision_service import (
        GeminiDecisionError,
        GeminiDecisionService,
    )
    from src.services.outbound_privacy_service import OutboundPrivacyGateway

    service = GeminiDecisionService(
        OutboundPrivacyGateway({}), config={}, purpose="smoke"
    )
    try:
        decision = await service.evaluate(
            "blue",
            {
                "blue": {
                    "type": "noul",
                    "instructions": "Does the input name a color?",
                    "criteria": {
                        "true": "Names a color",
                        "false": "Does not name a color",
                    },
                }
            },
        )
    except GeminiDecisionError as exc:
        raise SystemExit(exc.code) from None
    print(decision.model, decision.input_tokens, decision.answers["blue"]["noul"])


if __name__ == "__main__":
    asyncio.run(main())
