# OpenCode Go - AoiTalk onboarding

1. Set `OPENCODE_API_KEY` in the local ignored `.env`. You may create the key before subscribing; it is retained even while Go returns HTTP 403.
2. Subscribe to Go in https://opencode.ai/console when needed. AoiTalk does not purchase a subscription.
3. Set `OPENCODE_GO_AUTO_SETUP=true` in .env, then restart AoiTalk. On normal startup, the one-time atomic routing update adds Go to an explicit executor list and prepends the preferred Go models to any explicit code role, preserving existing routes. An inherited code role gets Go before existing fallbacks. Chat main model is unchanged.
4. Optional read-only check: `venv\Scripts\python.exe scripts\opencode_go_setup.py --status`. After subscribing, `--activate` enables routing without a usage request. No additional root launcher is needed.

The legacy environment variable `OPENCODE_GO_API_KEY` is supported as a fallback. Use the official `OPENCODE_API_KEY` name for new installations.

## API contract
- https://opencode.ai/docs/console/go/
- https://opencode.ai/docs/console/harnesses
- https://opencode.ai/docs/console/api/inference/
- Chat Completions: https://opencode.ai/inference/go/openai/v1/chat/completions
- Public catalog: https://opencode.ai/inference/go/v1/models
- Authenticated meters: https://opencode.ai/inference/go/v1/usage
- User-Agent identifies AoiTalk; x-opencode-session is stable per conversation (or Job step).
- Go has one shared allowance across models (5-hour, weekly and monthly). Displayed dollar figures are not independent budgets.
- Go is for coding-agent requests. Automatic ledger entries have coding scores only. No free-preview model restrictions are bypassed, and training-on-request contributor models are excluded.
- HTTP transport sends inference directly without a usage preflight. Optional meter reads are for display and diagnostics; the provider response decides entitlement/exhaustion.
- No authenticated live inference can be validated until a subscribed workspace key is available.

Catalog snapshot verified 2026-11-29: GLM-5.3 $200, DeepSeek V4.1 Flash 1017 $100, GLM-5.3 Flash $60 per month equivalent when used exclusively. Other listed models are from the live public catalog; availability and limits can change. GLM-5.3 was increased under Operation GLM and the current $200 limit has no published guarantee or end date as of 2026-11-29; use the live catalog for current amounts, not the snapshot.
