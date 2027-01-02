# Feature and distribution matrix

`src/features.py` resolves the effective Personal or Enterprise profile and its capability flags. Consult that module and the active deployment configuration for current defaults and restrictions. A feature flag controls availability; it does not grant Agent permissions or configure provider credentials.

The autonomous runtime and Media autonomy are controlled independently according to their effective profile and dependency rules. When automatic work is disabled, retain manual workflows and durable Agent and Job history. Verify startup configuration, database migrations, Job execution, manual surfaces and the target distribution before release.

In the personal profile, AoiDots works in the current conversation by default. It starts a [work chat](chat.md) when the owner asks for one, for long tasks or for parallel work. See [Agent platform](ai_agent_platform.md) and [AoiDots](aoidots-runtime.md).
