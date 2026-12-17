# `tiiny-integration` — Unified Tiiny Pocket Lab Plugin for Hermes Agent

Zero-core-patch, update-independent Hermes Agent plugin (`requires_hermes: ">=1.0.0"`).

## Capabilities
- **Tools (`toolset: tiiny`):**
  - `tiiny_status` — Live Gateway health, resident NPU models, v4 receipt contract, and dry-run `config.yaml` dead-model audit.
  - `tiiny_models` — Live installed Tiiny models with residency, modalities, declared context limits, and Thinking modes.
  - `tiiny_sync_models` — Two-read confirmed dead-model audit and optional self-heal (`apply=true`) for `model.default` and `advanced-delegation` `model_map` under `config.yaml.lock` with `0600` backups.
- **Native Hook (`G07`):**
  - `transform_api_error_classification` — Prevents misleading fallback/model-change prompts on Tiiny busy, no-eviction, transition, or context-budget stops.
- **Commands:**
  - Slash command: `/tiiny [status | models [modality] [--resident] | sync [--apply]]`
  - CLI subcommand: `hermes tiiny [status | models | sync [--apply]] [--json]`

## Mutual Update Independence (`A15` / `G11`)
- Zero patches to upstream `hermes-agent` core.
- Zero imports or SHA-256 pins of private Hermes internal files.
- Communicates with Tiiny Gateway strictly over local HTTP (`http://127.0.0.1:8767`).
