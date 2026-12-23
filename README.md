# Tiiny Commander for Hermes Agent

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Linux](https://img.shields.io/badge/Platform-Linux%20(systemd)-22c55e.svg)](#prerequisites)
[![Zero Core Patches](https://img.shields.io/badge/Hermes%20Core-Zero%20Patches-06b6d4.svg)](docs/ARCHITECTURE.md)

**Intelligent local NPU coordination, dynamic model registry, per-model tuning control panel, and dual-mode universal Linux installer for connecting [NousResearch Hermes Agent](https://github.com/NousResearch/hermes-agent) to [Tiiny Pocket Lab](https://tiiny.ai).**

Zero hardcoded models. Zero patches to Hermes core. Survives `hermes update` cleanly.

---

## Quick Install (Linux — Latest Release `v2.0.0`)

### One-Line Remote Install (`v2.0.0` — Unified Hermes WebApp & Desktop)
```bash
curl -fsSL https://raw.githubusercontent.com/US4LKW/hermes-tiiny-commander/main/install.sh | bash
```

### Or Clone and Run Locally
```bash
git clone https://github.com/US4LKW/hermes-tiiny-commander.git
cd hermes-tiiny-commander
./install.sh
```

> At startup, choose between **Console Mode** (`./install.sh --console`) or **Remote-Safe Web Installer Mode** (`./install.sh --web`, which prints both `http://<hostname>.local:8787/?token=...` and `http://<lan-ip>:8787/?token=...` without ever trying to open a browser on a headless server).

---

<p align="center">
  <img src="assets/poster.jpg" alt="Tiiny Commander for Hermes Agent" width="100%" />
</p>

---

## Release History: `v2.0.0` vs Legacy `v1.0.0`

- **Latest (`v2.0.0`, default above — Recommended for Hermes `v1.0.7+`):**
  - **Native Tiiny Lab inside Hermes WebApp (`:9120`) & Hermes Desktop:** Tiiny Lab is now a first-class native WebApp/Desktop plugin (`~/.hermes/desktop-plugins/tiiny-integration/plugin.js`, auto-enabled out of the box) accessible directly from the WebApp sidebar, Command Palette, live NPU status-bar pill, or `http://<host>:9120/tiiny` — **one single web URL** for everything.
  - **Live Hardware Telemetry Pill & Rich Tooltip:** The WebApp status bar polls TiinyOS hardware telemetry (`/api/v1/npu/status`, 0% NPU overhead) to display live **`Tiiny NPU <util>% · RAM <mem>%`** with a structured multi-line tooltip (NPU compute load, NPU RAM in GB/%, device CPU/RAM, resident models, Default & Auxiliary models).
  - **Auxiliary Service Model & KV-Cache Protection (Major Performance Breakthrough):** On Tiiny Pocket Lab, each loaded model maintains its own independent KV-cache in RAM-NPU. Sending Hermes service calls (`approval` / Smart Approval, `compression`, `title_generation`, `review`, `background_review` with `defer: auto`, `curator`) to the *same* main model wipes its KV-cache and triggers multi-minute 50K-token re-prefills. In `Multi-Model Fit` mode, `v2.0.0` automatically routes those service calls to a configurable lightweight **Auxiliary Model** (e.g., `Qwen3.5-9B-Turbo`, 24% NPU) — keeping your primary model's KV-cache **100% intact** (verified: 0.45s cache hit vs 6.3s cold re-prefill, saving minutes per turn on long sessions). Includes:
    - **ON / OFF** switch + model selector (with `% NPU` badges & non-blocking fit warning) + dynamic **Auxiliary Reasoning** selector (defaults to `Off` / lowest available effort for fast service calls) right in Tiiny Lab;
    - **Keep Auxiliary Resident: ON / OFF** switch (keep warm for instant ~0.3s service calls with automatic Gateway LRU eviction, or unload immediately after each service call to free NPU RAM);
    - **Automatic Smart Fit-Guard:** when chatting with a >90% model (e.g. `Qwen3-Coder-Next`, 94% NPU), automatically routes service calls to the already-resident model instead of triggering eviction thrashing;
    - **Auto-pause in `Single-Model Only`** mode + built-in **KV-cache-stable system prompt** (no volatile `phase` prefix changes, recommends `/tmp/` script files over inline `-e`/`-c`).
  - **Synchronous Single-NPU Delegation (`tiiny_delegate`) & Live Delegation Monitor:** Replaces cloud-parallel `delegate_task` (`agent.disabled_toolsets: [delegation]`) with a single-NPU-safe synchronous specialist tool that never causes eviction ping-pong, forbids self-delegation, protects the reserved Auxiliary service model, exposes per-model `think:*` capabilities in the system prompt, dynamically scales input & output token budgets to the chosen model's real context window, and auto-continues if a reasoning model exhausts `max_tokens` inside `<think>`. Includes:
    - **Live Delegation Monitor** in Tiiny Lab (`:9120/tiiny`) & bottom statusbar pill: real-time SSE streaming of the specialist's task, Thinking, tool activity, and response inside scrollable, resizable sticky-autoscroll boxes, plus one-click **Stop Delegation** (returns partial findings cleanly) and **Clear History**;
    - **Specialist Tools Mode dropdown** in Tiiny Lab (instant, no restart): **`Consult Only`** (default — safe text review only), **`Read-Only Tools`** (`read_file`, `list_dir`, `grep_files`), or **`Full Agent Tools`** (sandboxed `edit_file`, `write_file`, `run_command` inside the project folder, returning an exact `files_created` / `files_modified` / `commands_run` audit trail to the main model).
  - **Retires Deprecated Web Dashboard (`:9119`):** Following Hermes Agent's deprecation of the standalone Web Dashboard, `v2.0.0` no longer installs `hermes-dashboard.service` (and cleanly retires it on upgrade). Only **2 background services** run: `tiiny-gateway.service` and `hermes-gateway.service`.
  - **What keeps working identically:** Interactive terminal **TUI (`hermes`)**, all CLI commands (`hermes tiiny status|models|default|auxiliary|mode|limits|timeouts|sync|profile`), in-chat `/tiiny ...` commands, `llm_request` middleware, dynamic image generation, and zero-core-patch upgrades.
  - **Control Panel features:** Top **Default Chat Model** + dynamic **Default Reasoning** selectors, per-card **`Set as Default`** button, independent **Remember Last Chat** and **Remember Reasoning** toggle switches (with two-read auto-heal if a default model is deleted), **Auxiliary Model (KV-Cache Protection)** + **Auxiliary Reasoning** controls, switchable **Multi-Model Fit / Single-Model Only** NPU mode, live **NPU limits** (`95% / 85%`), live **Image & Hermes Tool timeouts** (`1500s / 1800s`), and per-model sampling/Thinking profiles.
- **Legacy (`v1.0.0`, frozen — Deprecated Standalone Web Dashboard `:9119/tiiny`):**
  - Preserved untouched in [Release v1.0.0](https://github.com/US4LKW/hermes-tiiny-commander/releases/tag/v1.0.0) for users who still want the legacy standalone `hermes-dashboard.service` on `:9119/tiiny`:
  ```bash
  curl -fsSL https://github.com/US4LKW/hermes-tiiny-commander/releases/download/v1.0.0/hermes-tiiny-commander-v1.0.0.tar.gz | tar -xzf -
  cd hermes-tiiny-commander-v1.0.0 && ./install.sh
  ```

---

## What Tiiny Commander Does

Tiiny Commander is a lightweight, zero-core-patch add-on suite that gives **Hermes Agent** full awareness and safe control over every AI model installed on your local **Tiiny Pocket Lab**:

- **Live Dynamic Model Registry & System Prompt Awareness:** Automatically discovers all currently downloaded chat, coding, reasoning, image-generation, and prompt-enhancer models on your Tiiny device and injects a live NPU-aware summary into Hermes's system prompt. Download or delete models in TiinyOS at any time — Hermes adapts automatically.
- **Active `llm_request` Middleware & Per-Model Profiles:** Tune all 10 Tiiny/OpenAI generation parameters (`default_thinking`, `temperature`, `top_p`, `min_p`, `top_k`, `presence_penalty`, `frequency_penalty`, `repetition_penalty`, `max_tokens`, `seed`) per model with strict precedence (`Explicit User Choice > Saved Profile > TiinyOS Default`), including automatic `Off` translation (`enable_thinking=false`) and community-verified anti-loop presets (e.g., for Qwen4).
- **Switchable NPU Residency Modes:**
  - **Multi-Model Fit (Default):** Keeps multiple models co-resident while NPU headroom permits (`<= 95%`), automatically evicting idle models only when a heavier specialist is needed.
  - **Single-Model Only:** Safely unloads idle other models before running the target model for maximum single-model inference speed.
- **Dynamic Local Image & Prompt-Enhancer Provider (`image_gen/tiiny`):** Translates non-English prompts on the already-resident chat model (zero extra swap), supports explicit prompt enhancers (such as `Qwen-Image-2.1-PE-T2I`), and generates images on any installed Tiiny image model.
- **Native Tiiny Lab WebApp/Desktop Control Panel + CLI + Slash Commands:** Manage models, Default Chat Model, Remember Last Chat toggle, NPU residency mode, live NPU limits, live image/tool timeouts, profiles, and safe dead-model `config.yaml` sync natively inside **Hermes WebApp (`:9120/tiiny`) & Hermes Desktop**, CLI (`hermes tiiny ...`), or in-chat (`/tiiny ...`).
- **Safe Single-NPU Queue & Optional Docker Code Sandbox:** Local Tiiny Gateway (`127.0.0.1:8767`) serializes NPU calls via FIFO with durable SQLite v4 receipts. If Docker is installed, Hermes uses an isolated container sandbox for autonomous coding & tests without exposing host credentials; if Docker is skipped, Hermes dynamically adapts and never assumes a Docker sandbox exists.

---

## Architecture & How It Works

<p align="center">
  <img src="assets/architecture.jpg" alt="Tiiny Commander for Hermes Architecture" width="100%" />
</p>

1. **User & Hermes Agent (`WebApp :9120` · `TUI` · `CLI`):** You interact with Hermes natively. Hermes Core (`~/.hermes/hermes-agent`) is never modified.
2. **Tiiny Commander Add-On (`~/.hermes/plugins/tiiny-integration` & `image_gen/tiiny`):**
   - Uses exclusively official public Hermes plugin APIs (`register_tool`, `register_hook`, `register_middleware`, `register_system_prompt_section`, `register_image_gen_provider`, `register_command`, `register_cli_command`, and Dashboard extensions).
   - Feeds live inventory & NPU headroom to Hermes for smart delegation (`fast`, `general`, `coding`, `deep_coding`) and injects per-model sampling/Thinking rules on every request.
3. **Local Tiiny Gateway (`127.0.0.1:8767`, `tiiny-gateway.service`):** Serializes inference requests over the single Tiiny Pocket Lab NPU, enforces placement contracts, tracks durable SQLite v4 settlement receipts, and proxies directly to your enrolled Tiiny Pocket Lab REST/OpenAI API.

For deep technical details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Universal Linux Installer: Modes & Step-by-Step Flow

### Prerequisites
- Debian 12/13, Ubuntu 22.04/24.04+, or compatible systemd Linux host (`x86_64` / `arm64`)
- Python 3.10+, `curl`, `tar`, `git` (zero extra `pip` packages needed to start)
- A Tiiny Pocket Lab connected to your local network

### Choose Your Interface
| Interface | Command | Best For |
|---|---|---|
| **Console Mode** | `./install.sh --console` | Fast interactive terminal wizard directly over SSH |
| **Web Installer Mode** | `./install.sh --web` (or `--port 8787`) | Visual browser wizard from another PC on your LAN. Token-protected (`?token=...`), **never auto-opens a browser on the server**, prints clickable OSC 8 links for **both** `http://<hostname>.local:<port>/?token=...` and `http://<lan-ip>:<port>/?token=...`, offers 1-key SSH clipboard copy (`[1]`/`[2]` via OSC 52), and includes a double-`Ctrl+C` guard so copying a URL never kills the installer. |

### Supported Operations (State-Aware in Both Console & Web UI)
Unavailable actions are automatically disabled/hidden based on your host's real detected state (e.g., on a fresh machine only `Install` is enabled):
- **`Install`** — Fresh end-to-end installation from scratch (or add-on install if Hermes is already installed).
- **`Update`** — Updates Tiiny CLI (`tiiny cli upgrade`), Hermes Agent (`hermes update`), Tiiny Gateway, and both plugins while preserving `config.yaml`, `tiiny-model-profiles.json`, `.env`, and user sessions.
- **`Repair / Reinstall`** — Audits every component, recovers interrupted/failed installations, validates plugins, and heals dead models in `config.yaml`.
- **`Uninstall`** — Gives you explicit, safe layered choices (and **NEVER removes Official Tiiny CLI** in any mode):
  1. **Remove Integration Only *(Recommended)*:** Removes `hermes-tiiny-commander` plugins & portable gateway while preserving Hermes Agent, chats, and Official Tiiny CLI.
  2. **Full Removal *(requires typing `DELETE ALL`)*:** Removes `hermes-tiiny-commander` **and** Hermes Agent (`~/.hermes`), keeping Official Tiiny CLI untouched.
  3. **Optional Docker Sandbox Cleanup:** Safely clean up **only** Hermes/Tiiny sandbox containers & base image (keeping Docker Engine and all your other containers), OR opt into system-wide Docker Engine removal (protected by origin detection, container count warning, double confirmation `REMOVE DOCKER`, and launching-terminal `sudo`).

### What Happens During Installation
1. **Preflight & State Journal:** Checks OS dependencies (`python3`, `curl`, `tar`, `git`), `systemd --user`, `loginctl` linger, and live `docker info` status; creates a crash-safe state journal (`~/.local/state/hermes-tiiny-installer/state.json`).
2. **Mandatory Official Tiiny CLI, Activation Gate & Zero-Browser-Password Login:**
   - Official Tiiny CLI is mandatory for device discovery, authentication, and automatic connection recovery.
   - **Zero passwords over HTTP:** Neither TiinyOS passwords (`tiiny login`) nor optional `sudo` passwords are ever entered in the browser or transmitted over HTTP — all credential prompts run directly in the launching terminal (`/dev/tty`).
   - If Tiiny CLI is missing, the installer pauses and recommends stopping with copyable manual commands (including activation via **TiinyOS** or `tiiny init`) OR lets you install it directly here.
   - If already installed, safely checks & updates the CLI via `tiiny cli check` / `tiiny cli upgrade` (never device firmware `tiiny upgrade`) and reuses any existing `Connected: True` / `Activated: True` enrollment automatically.
   - Runs `tiiny scan`; if mDNS discovery finds no device, prompts for your device's IP (**`TiinyOS -> Settings -> Network`**) and connects directly without looping scan.
   - **Strict Activation Check:** If the connected Tiiny device reports `Activated: False`, setup stops cleanly and instructs you to activate it via **TiinyOS** or `tiiny init` before re-running the installer.
3. **Optional Isolated Docker Code Sandbox:**
   - Optional — chat, reasoning, image generation, and Tiiny Lab work without Docker. If Docker is not installed or accessible, both Web and Console installers let you either skip it (Hermes automatically knows no Docker sandbox exists) or install/enable it via safe `sudo` in the launching terminal.
4. **Downloaded Models Preview & Confirmation (Stage 2.5):**
   - Displays all models currently downloaded on your Tiiny device (Chat + NPU % + auto-optimization badges, Image models, Prompt Enhancers, and Other models).
   - Recommends downloading all models you plan to use in TiinyOS beforehand so optimal defaults & anti-loop profiles apply automatically, and lets you **Continue** or **Exit & Download More Models First**.
5. **Official Hermes Agent + Unified WebApp + TUI:** Installs Hermes if missing or updates it via `hermes update`, ensures `hermes-gateway.service` (serving both Hermes WebApp and native Tiiny Lab on `:9120`) and TUI are ready, and retires any deprecated `hermes-dashboard.service` (`:9119`).
6. **Local Tiiny Gateway & Plugins:** Preserves an existing healthy `tiiny-gateway.service` (or installs the clean portable gateway), atomically installs `tiiny-integration`, `image_gen/tiiny`, and the auto-enabled native WebApp/Desktop UI (`~/.hermes/desktop-plugins/tiiny-integration/plugin.js`), and verifies with `hermes plugins validate` and `hermes plugins doctor`.
7. **Dynamic Configuration & Live Verification:** Safely updates `config.yaml` under `config.yaml.lock` (with `0600` backup), selects the optimal live default Tiiny model on fresh setups, syncs live models, auto-applies Qwen4 anti-loop settings if Qwen4 is installed, verifies all services & zero core patches, and atomically commits `COMMITTED_COMPLETE`.
8. **Copyable Reference Card & `Ctrl+C` Safety:** Displays your unified **Hermes WebApp & Tiiny Lab** URL (`.local` and LAN IP), a 1-click Copy button in Web UI (and `[c]` clipboard copy in Console Mode), and waits for explicit confirmation (**Finish & Stop Installer**). Pressing `Ctrl+C` after commit safely stops only the installer without affecting the running system; pressing `Ctrl+C` mid-install records the exact step for automatic `--mode repair` recovery.

---

## Web & Terminal Interfaces After Installation

- **Hermes WebApp & Native Tiiny Lab (Single Unified URL):**
  - `http://<hostname>.local:9120` or `http://<lan-ip>:9120`
  - Open **Tiiny Lab** directly from the WebApp sidebar, status bar (`Tiiny NPU ...%`), Command Palette, or `http://<hostname>.local:9120/tiiny`
- **Hermes TUI (Terminal UI):**
  - Run `hermes` directly in your terminal (unaffected by Web Dashboard deprecation)

---

## Important Note About Future Hermes Updates

Always prefer updating Hermes from your terminal:

```bash
hermes update
```

> **WebApp Update Button Timeout Notice:** If you click **Update** inside Hermes WebApp (`:9120`), the browser UI may time out while the server rebuilds the Webapp renderer and display *"Backend update failed."* even though the server update actually succeeded. **Do NOT click "Try again"** — wait 1–2 minutes and hard-refresh (`Ctrl+F5`), or prefer running `hermes update` in the terminal.

---

## Using Synchronous Delegation (`tiiny_delegate`) & Tiiny Lab Features

`tiiny_delegate` is **completely optional** — your main model handles normal work on its own, and calls a second local specialist model only when needed (or when you ask for it in a prompt).

### Prompt Examples (In-Chat)
- **Independent review during autonomous work:**
  > *"Build the backend and tests autonomously. Before finishing, ask another strong specialist model via `tiiny_delegate` to audit the code for bugs and edge cases, then fix any confirmed issues."*
- **Targeted specialist & Thinking control:**
  > *"Delegate a quick sanity check of `server/parser.py` to `Qwen/Qwen3.6-35B-A3B-Turbo` with `reasoning_effort="none"` (fast, no thinking), or send this stubborn algorithm bug to `role="coding"`."*
- **Local image generation / editing:**
  > *"Generate a 1K technical diagram using `flux-3-image-klein` with `enhance="true"`, then inspect the result."*

### Specialist Tools Mode (Tiiny Lab Dropdown — Instant, No Restart)
Open **Tiiny Lab** (`:9120/tiiny`) → **Live Delegation Monitor** → **Specialist Tools Mode**:
- **`Consult Only` (Default):** Safe text-only advice and code review (zero disk writes).
- **`Read-Only Tools`:** Specialist can autonomously call `read_file`, `list_dir`, and `grep_files` to verify symbols and cross-file references without editing anything.
- **`Full Agent Tools`:** Specialist can read, edit/create files (`edit_file`, `write_file`), and run verification commands (`run_command`, 60s timeout) strictly sandboxed inside the project folder. An exact audit trail (`files_created`, `files_modified`, `commands_run`) is returned to the main model so it always knows what changed.

### Live Delegation Monitor & Controls
- Watch real-time **Specialist Thinking**, **Specialist Tool Activity**, and **Specialist Response** with live token counts & speed (`tok/s`), scrollable/resizable sticky-autoscroll panels, **Stop Delegation** (returns partial findings cleanly and frees the NPU in ~1s), and **Clear History**.
- All input/output budgets automatically scale to the chosen model's real `declared_input_limit` (safe even for compact 16K–32K models).

---

## Useful CLI Commands

```bash
hermes tiiny status                          # Live Gateway health, NPU headroom & config audit
hermes tiiny models                          # List live installed models, NPU %, Thinking modes
hermes tiiny default [MODEL_ID]              # Show or set default chat model (--remember on|off)
hermes tiiny auxiliary [MODEL_ID]            # Configure lightweight auxiliary model for KV-cache protection (--enable|--disable --keep-resident on|off)
hermes tiiny mode multi_fit                  # Default: co-reside models while NPU headroom permits
hermes tiiny mode single_model               # Keep only 1 model in NPU for maximum speed
hermes tiiny limits --chat 95 --image 85     # Live NPU memory limits (applied immediately)
hermes tiiny timeouts --image 1500 --tool 1800  # Live image & Hermes tool timeouts (applied immediately)
hermes tiiny sync --apply                    # Safely replace confirmed-deleted models in config.yaml
hermes tiiny profile show                    # View saved per-model sampling/Thinking profiles
hermes tiiny profile preset <MODEL_ID>       # Apply recommended preset (e.g. Qwen4 anti-loop)
./install.sh --mode update                   # Update all components safely
./install.sh --mode repair                   # Repair / resume an interrupted install
./install.sh --mode uninstall                # Uninstall (Integration Only OR Full + Hermes; keeps Tiiny CLI)
```

---

## Documentation

- [Architecture Overview](docs/ARCHITECTURE.md)
- [Operations & Updates Guide](docs/OPERATIONS_AND_UPDATES.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)

## License

Released under the [MIT License](LICENSE) — free to use, modify, and distribute for personal or commercial purposes.
