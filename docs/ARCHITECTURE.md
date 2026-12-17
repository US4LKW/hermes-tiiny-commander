# Architecture Overview

<p align="center">
  <img src="../assets/architecture.jpg" alt="Tiiny Commander for Hermes Architecture" width="100%" />
</p>

## Design Principles

1. **Zero Core Patches (`A15` / `G11`):**
   - `~/.hermes/hermes-agent/` is never modified. All integration logic lives strictly in user plugins (`~/.hermes/plugins/tiiny-integration`, `~/.hermes/plugins/image_gen/tiiny`), user data (`~/.hermes/tiiny-model-profiles.json`), and the local Tiiny Gateway service (`tiiny-gateway.service`).
   - Upstream Hermes updates (`hermes update`) run cleanly with zero git conflicts, and our plugins survive updates untouched.
2. **Single-NPU Serialization:**
   - Tiiny Pocket Lab exposes a single unified NPU. The local gateway (`127.0.0.1:8767`) serializes inference requests via a FIFO lock, exposes `/health`, `/catalog`, `/v1/models`, `/v1/chat/completions`, `/v1/images/generations`, and maintains a durable SQLite v4 receipt journal.
3. **100% Live Dynamic Inventory:**
   - No model IDs are hardcoded. `DynamicRegistry` reads live `/catalog` + `/v1/models` declarations (installed status, residency, NPU %, declared context limits, supported Thinking modes, routes).
   - `prompt_section.py` injects a live cached summary into Hermes's system prompt via `ctx.register_system_prompt_section`, so Hermes always knows the exact installed models and roles.
4. **Strict Parameter Precedence:**
   - `Explicit Caller / User Choice > Saved Model Profile (~/.hermes/tiiny-model-profiles.json) > TiinyOS Default`
   - Enforced transparently on every chat, WebApp, CLI, TUI, and delegated subagent request via Hermes's official `llm_request` middleware.
5. **Security & Isolation:**
   - Official Tiiny CLI handles device enrollment and authentication (`Connected: True`, `Activated: True`); no user passwords are stored or transmitted over browser HTTP, no SSH to Tiiny, and no device firmware operations (`tiiny upgrade` is never called — only `tiiny cli check` / `tiiny cli upgrade`).
   - All key/profile/backup files use `0600` permissions and atomic `temp + fsync + os.replace()` writes.
   - Docker code sandboxing is **optional and live-detected**: when Docker is accessible, `prompt_section.py` instructs Hermes to use isolated container execution without exposing host credentials; when Docker is absent, Hermes is explicitly informed so it never assumes container sandboxing exists.
