# Mistral Pro / AoiTalk (2026-11-29)

Two independent provider routes:
- Mistral Vibe CLI: official account-authenticated CLI, no Studio key inherited. AoiTalk's existing text tool loop executes authorized Job tools and MCP bridges. Chat factory, Free Team shared concurrency pool, Job executor and ledger registered.
- Mistral Studio API: existing MISTRAL_API_KEY; optional MISTRAL_INCLUDED_API_ENABLED=true after confirming the included API allowance and PAYG off. Official MCP get_usage_limits remains a read-only setup/display diagnostic; inference is sent directly after explicit account activation with PAYG off. Provider responses decide exhaustion.

Neither route is activated just by a Studio API key. No $300/$30 amount or calendar reset is hardcoded. No contract or live inference has been performed. The exact account model entitlement, MCP quota response shape, and real Vibe execution must be confirmed after sign-in/subscription.

## Activate after subscription
1. Contract from your regular browser; confirm the included budgets and PAYG off in Admin > Subscription.
2. Run from AoiTalk: `venv\Scripts\python.exe scripts\mistral_vibe_setup.py`. Choose Launch browser. Sign in; confirm enablement only after checking PAYG is off. VIBE_HOME is separate from Studio API key and ordinary Vibe settings. Restart AoiTalk. Existing Job executor list and Free Team pools receive the new route once on setup.
3. For the optional API lane, `venv\Scripts\python.exe scripts\mistral_pro_preflight.py --usage` reads the existing .env key and provider observations without inference. Set MISTRAL_INCLUDED_API_ENABLED=true only after the API allowance is verified. Restart.
4. Run a tiny Chat and Job task with a granted tool; inspect provider-side usage and real output. Adjust model aliases or billing parsing if the actual account differs.
5. Vibe Work browser/remote tunnel connector is not required for the local CLI path. Its separate remote execution integration is not implemented.

References: https://docs.mistral.ai/vibe/code/cli/work-with-cli
https://docs.mistral.ai/vibe/code/cli/configuration
https://docs.mistral.ai/vibe/code/cli/api-keys-profiles
https://docs.mistral.ai/admin/billing-usage/subscriptions
