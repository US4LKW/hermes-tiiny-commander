# Tiiny Commander for Hermes Agent

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release: v2.0.0](https://img.shields.io/badge/Release-v2.0.0-3b82f6.svg)](https://github.com/US4LKW/hermes-tiiny-commander/releases/tag/v2.0.0)
[![Platform: Linux](https://img.shields.io/badge/Platform-Linux%20(systemd)-22c55e.svg)](#quick-install-linux)
[![Zero Core Patches](https://img.shields.io/badge/Hermes%20Core-Zero%20Patches-06b6d4.svg)](docs/ARCHITECTURE.md)

**Build your own local AI engineering team on [Tiiny Pocket Lab](https://tiiny.ai) powered by [NousResearch Hermes Agent](https://github.com/NousResearch/hermes-agent) — zero cloud APIs, zero hardcoded models, zero patches to Hermes core.**

---

<p align="center">
  <img src="assets/poster.jpg" alt="Tiiny Commander for Hermes Agent" width="100%" />
</p>

---

## Quick Install (Linux)

```bash
curl -fsSL https://raw.githubusercontent.com/US4LKW/hermes-tiiny-commander/main/install.sh | bash
```

Or clone and run locally (`./install.sh --console` or remote-safe `./install.sh --web`):

```bash
git clone https://github.com/US4LKW/hermes-tiiny-commander.git
cd hermes-tiiny-commander
./install.sh
```

> Everything works **out of the box** after installation: Tiiny Gateway (`127.0.0.1:8767`), native **Tiiny Lab** UI inside Hermes WebApp (`:9120/tiiny`), Auxiliary KV-cache protection, synchronous specialist delegation (`tiiny_delegate`), local image generation (`tiiny_image_generate`), and automatic Docker sandbox detection.

---

## Build Your Local AI Dev Team

Tiiny Commander turns a single local **Tiiny Pocket Lab** into a coordinated multi-model studio for building websites, apps, and tools autonomously:

- **What is built in today:**
  - **Autonomous Coding & Debugging** (with optional isolated Docker sandbox)
  - **Synchronous Multi-Model Expert Delegation (`tiiny_delegate`)** — call a dedicated coding specialist, independent auditor, or reviewer on the single NPU without eviction ping-pong
  - **Local Image Generation & Editing (`tiiny_image_generate`)** — dynamic model + prompt enhancer (`PE-T2I` / `PE-I2I`) selection with inline chat rendering
- **Future & Community Modalities:**
  - Specialized modalities such as **Video, Music, 3D, or Voice/ASR** are intentionally not wired yet so this release stays rock-solid on core daily development workflows. They may be added in future releases — or you can extend this MIT codebase directly for your own needs.

### How Everything Fits Together

```mermaid
flowchart LR
    U["You + Approved Plan"] --> H["Hermes WebApp :9120 / TUI"]
    H --> M["Main Chat Model<br/>(sees all installed models & think:* cold)"]
    M -->|Normal chat & tools| G["Tiiny Gateway :8767<br/>(Single-NPU FIFO Queue & Safe Swap)"]
    M -->|"tiiny_delegate (sync)"| D["Specialist Model<br/>(Coder / Auditor / Reviewer)"]
    M -->|"tiiny_image_generate"| I["Image Model + PE-T2I/I2I"]
    H -.->|"Background service calls<br/>(Approval, Compression, Review)"| A["Auxiliary Model<br/>(KV-Cache Shield, e.g. 9B)"]
    D --> G
    I --> G
    A --> G
    G --> T["Tiiny Pocket Lab NPU"]
```

---

## Start in 3 Simple Steps

1. **Download your model pack in Tiiny Model Store:**
   Pick the models for your workflow (e.g., a balanced main chat model, a coding/audit specialist, a lightweight 9B model for background service calls, and 1–2 image models). **No manual config needed** — Hermes and the active chat model immediately discover every installed model, its NPU %, context window, and `think:*` controls **cold** (without loading them into the NPU).
2. **Run `./install.sh`:**
   The installer sets up Hermes Agent, Tiiny Gateway, the auto-enabled **Tiiny Lab** WebApp UI (`:9120/tiiny`), Auxiliary KV-cache protection, `tiiny_delegate`, and safe tool timeouts automatically.
3. **Give Hermes a clear plan for autonomous work:**
   - Without a plan, the main model naturally tries to do everything alone and only calls an expert if it gets stuck.
   - For the best autonomous results, **write and approve a short plan** stating your acceptance criteria and *when* to call another expert (e.g., *"after 2 failed bugfix attempts, consult `role="coding"`; before finishing, run an independent audit via `tiiny_delegate`"*).
   - **Normal safety note:** Hermes **Smart Approval** may still pause and ask you to click **Run / Reject** on ambiguous or high-impact shell commands. Full unattended execution of risky commands is intentionally gated for safety — this is normal behavior, not an error.

---

## Key Features at a Glance

| Feature | What It Does |
|---|---|
| **Native Tiiny Lab (`:9120/tiiny`)** | Built directly into Hermes WebApp & Desktop (no separate dashboard port). Live statusbar pill **`Tiiny NPU <util>% · RAM <mem>%`** with rich multi-line tooltip. |
| **Cold Auto-Discovery** | Add or remove models in TiinyOS anytime — Gateway, Hermes `config.yaml`, and the active model's system prompt update automatically without loading idle models. |
| **Auxiliary KV-Cache Shield** | Routes Hermes's 6 background service slots (`approval`, `compression`, `title_generation`, `review`, `background_review`, `curator`) to a lightweight model so your main model's KV-cache stays **100% intact**. Includes automatic **Smart Fit-Guard** for >90% models (`Qwen3-Coder-Next`). |
| **Synchronous `tiiny_delegate`** | Single-NPU-safe specialist delegation: blocks until done (zero parallel NPU thrashing), forbids self-delegation, protects the `[aux]` model, scales token budgets dynamically to any model's context window, and auto-continues if reasoning exhausts `max_tokens`. |
| **Live Delegation Monitor** | Real-time SSE viewer in Tiiny Lab showing the specialist's task, **Thinking**, **Tool Activity**, and **Response** with live `~tok` & `tok/s` speed, scrollable/resizable sticky-autoscroll panels, one-click **Stop Delegation** (returns partial findings), and **Clear History**. |
| **Specialist Tools Mode** | Instant dropdown in Tiiny Lab: **`Consult Only`** (default — safe text review), **`Read-Only Tools`** (`read_file`, `list_dir`, `grep_files`), or **`Full Agent Tools`** (sandboxed `edit_file`, `write_file`, `run_command` inside the project folder with a full `files_created`/`files_modified`/`commands_run` report back to the main model). |
| **Per-Model Profiles & Limits** | Tune temperature, `top_p`, `min_p`, `top_k`, penalties, and Thinking per model (`Explicit > Profile > Device Default`). Switch `Multi-Model Fit` / `Single-Model Only`, NPU limits (`95% / 85%`), and timeouts (`1500s / 1800s`) live without restart. |

---

## Quick Usage Examples

`tiiny_delegate` is **optional** — use it whenever you want a second pair of eyes or specialist help:

- **Autonomous project build with mandatory independent audit:**
  > *"Create a plan to build the app and tests autonomously. If you get stuck on a bug after 2 attempts, consult a coding specialist via `tiiny_delegate`. Before finishing, run an independent code audit with another strong model via `tiiny_delegate` and fix all confirmed bugs."*
- **Fast targeted sanity check (Thinking OFF):**
  > *"Use `tiiny_delegate` with `Qwen/Qwen3.6-35B-A3B-Turbo` and `reasoning_effort="none"` for a quick sanity check of `server/parser.py`."*
- **Local image generation:**
  > *"Generate a 1K technical diagram with `tiiny_image_generate` (`enhance="true"`) and inspect the output before replying."*

---

## Essential CLI Commands

```bash
hermes tiiny status                          # Live Gateway health, NPU headroom & config audit
hermes tiiny models                          # Installed models, NPU %, context & Thinking modes
hermes tiiny default [MODEL_ID]              # Set default chat model (--reasoning, --remember on|off)
hermes tiiny auxiliary [MODEL_ID]            # Configure KV-cache shield (--enable|--disable --keep-resident on|off)
hermes tiiny mode multi_fit                  # Co-reside models while NPU headroom permits (default)
hermes tiiny mode single_model               # Keep only 1 model loaded in NPU for max speed
hermes tiiny limits --chat 95 --image 85     # Live NPU memory limits (no restart needed)
hermes tiiny timeouts --image 1500 --tool 1800  # Live image & tool timeouts (no restart needed)
hermes tiiny profile preset <MODEL_ID>       # Apply recommended preset (e.g. Qwen4 anti-loop)
./install.sh --mode update                   # Update Tiiny Commander safely
./install.sh --mode repair                   # Resume or repair an installation
./install.sh --mode uninstall                # Remove integration (or full Hermes; keeps Tiiny CLI)
```

> **Updating Hermes Agent:** Always prefer `hermes update` in your terminal. If you click **Update** inside WebApp (`:9120`), the browser may time out during the WebApp restart and show a false error even when the server update succeeded — wait 1–2 minutes and hard-refresh (`Ctrl+F5`).

---

## Full Documentation

- **[User Guide & Deep Manual](docs/USER_GUIDE.md)** — detailed walkthrough of cold discovery, KV-cache protection, `tiiny_delegate` modes, writing autonomous plans, Smart Approval, and extending Tiiny Commander
- **[Architecture Overview](docs/ARCHITECTURE.md)** — gateway queue, settlement receipts, and zero-core-patch plugin design
- **[Operations & Updates Guide](docs/OPERATIONS_AND_UPDATES.md)** — service management, upgrades, and backups
- **[Troubleshooting](docs/TROUBLESHOOTING.md)** — common issues and diagnostics

## License

Released under the [MIT License](LICENSE).
