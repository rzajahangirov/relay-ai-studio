# Migrating from Legacy RzaAI (`ai-work`) to Relay AI Studio (`relay-ai`)

Relay AI Studio replaces legacy `RzaAI` / `Rza AI Studio` product identifiers with standardized names while preserving existing user data:

| Component | Legacy Identifier | New Identifier | Compatibility |
| --- | --- | --- | --- |
| Product Name | Rza AI Studio | Relay AI Studio | Display update |
| CLI Command | `ai-work` | `relay-ai` | `ai-work` remains installed as an alias |
| Python Package | flat modules (`orchestrator`) | `relay_ai_studio` | Clean package imports |
| App Data Directory | `%LOCALAPPDATA%\RzaAI` | `%LOCALAPPDATA%\RelayAIStudio` | Automatic non-destructive migration |
| VS Code / Antigravity Extension | `rza-ai.rza-ai-studio` (`rzaAiStudio.*`) | `relay-ai.relay-ai-studio` (`relayAiStudio.*`) | Reads legacy `rzaAiStudio.*` settings as fallback |
| IntelliJ Plugin ID | `com.rzaai.studio` | `com.relayai.studio` | Auto-detects both `RelayAIStudio` and legacy `RzaAI` launchers |
| JetBrains ACP Agent | `"Rza AI Orchestrator"` | `"Relay AI Studio"` | Preserves all existing custom agents in `~/.jetbrains/acp.json` |
| Nested Worker Guard | `RZA_AI_CHILD` | `RELAY_AI_CHILD` | Checks & sets both env vars |

## How Automatic Migration Works

When installing with `scripts/Install-RelayAI.ps1 -MigrateLegacy` (or calling `relay_ai_studio.migration.migrate_legacy_data()`):

1. Existing `config.json`, sessions (`runtime/studio/sessions/`), global memory (`runtime/studio/global/`), attachments (`runtime/studio/attachments/`), exports, and per-project task journals/memory/analytics (`runtime/projects/`) are **copied** to `%LOCALAPPDATA%\RelayAIStudio` only if not already present.
2. Transient `.lock`, `.tmp`, `.stop`, and `catalog.json` files are skipped.
3. Original files under `%LOCALAPPDATA%\RzaAI` are **never deleted or modified**, allowing instant rollback if needed.
4. A marker file (`runtime/.migrated-from-rzaai.json`) ensures migration is idempotent and never overwrites newer data.
