"""Gemini API model IDs and synchronous generation limits used by Free Team."""

GEMINI_NEON_MODEL = "gemini-4-neon"
GEMINI_HYDROGEN_MODEL = "gemini-4-hydrogen"
GEMINI_HELIUM_MODEL = "gemini-helium"
GEMINI_NEON_CANDIDATE_ID = "gemini-promo-4-neon-high"
GEMINI_NEON_HIGH_EFFORT = "high"
# Google GenerateContent single foreground segment limits, not app budgets.
# https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/guides/gemini-4-neon
# https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/4-argon
# Flash series: model cards in the same official model catalog.
# Exact model metadata returned by the configured Google v1beta models.get
# endpoint (2026-12-10); input and output limits are separate fields there.
GEMINI_INPUT_TOKEN_LIMITS = {
    GEMINI_NEON_MODEL: 1_048_576,
    GEMINI_HYDROGEN_MODEL: 1_048_576,
    GEMINI_HELIUM_MODEL: 1_048_576,
    "gemini-4-argon": 1_048_576,
}
GEMINI_NEON_LEASE_OUTPUT_LIMIT = 65_536
GEMINI_SYNCHRONOUS_OUTPUT_LIMITS = {
    GEMINI_NEON_MODEL: GEMINI_NEON_LEASE_OUTPUT_LIMIT,
    GEMINI_HYDROGEN_MODEL: 65_536,
    GEMINI_HELIUM_MODEL: 65_536,
    "gemini-4-argon": 32_768,
    "gemini-2.5-flash": 65_536,
    "gemini-2.5-flash-lite": 65_536,
    "gemini-3-flash-preview": 65_536,
    "gemini-3.1-flash-lite": 65_536,
    "gemini-3.5-flash-lite": 65_536,
    "gemini-3.8-flash": 65_536,
    "gemini-3.6-flash": 65_536,
    "gemma-4-31b-it": 8192,
    "gemma-4-26b-a4b-it": 8192,
}
GEMINI_4_TEXT_MODELS = frozenset({GEMINI_NEON_MODEL, GEMINI_HYDROGEN_MODEL, GEMINI_HELIUM_MODEL, "gemini-4-argon"})
GEMINI_NEON_PRICING_SOURCE = (
    "https://blog.google/innovation-and-ai/models-and-research/"
    "gemini-models/introducing-gemini-4-neon/"
)
