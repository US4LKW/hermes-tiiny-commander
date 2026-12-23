# Tiiny Commander — User Guide & Deep Manual (`v2.0.0`)

This manual explains how Tiiny Commander coordinates **Hermes Agent** and **Tiiny Pocket Lab** under the hood, how to get the best results in autonomous workflows, and how to tune every control in **Tiiny Lab (`:9120/tiiny`)**.

---

## 1. Preparing Your Local Model Pack

Before starting large autonomous projects, open the **Tiiny Model Store** on your Tiiny Pocket Lab and download the models that match your daily work. A balanced starter pack typically includes:

| Role | Example Model Characteristics | Purpose |
|---|---|---|
| **Main Chat Model** | 27B–35B balanced reasoning/coding model (~48–59% NPU, 256K context) | Drives planning, conversation, and day-to-day tool execution |
| **Auxiliary Service Model** | Lightweight 9B model (~24% NPU) | Handles Hermes background service calls (`approval`, `compression`, `title_generation`, `review`, `background_review`, `curator`) without wiping the main model's KV-cache |
| **Heavy Coding Specialist** | Dedicated coding model (up to 94% NPU) | Stubborn bugs, complex algorithms, large refactors via `tiiny_delegate(role="coding")` |
| **Deep Auditor / Reviewer** | Strong reasoning/audit model (~48–56% NPU) | Independent second-opinion code review & architecture audit via `tiiny_delegate(role="deep_coding" | "reviewer")` |
| **Image & Enhancer Models** | 1–2 local image models + `PE-T2I` / `PE-I2I` | Local image generation and multi-reference editing via `tiiny_image_generate` |

### Cold Discovery (Zero Manual Configuration)
Tiiny Commander queries TiinyOS management APIs **cold** — it never loads idle models into the NPU just to inspect them. Whenever you download or delete a model in TiinyOS:
- **Tiiny Gateway (`127.0.0.1:8767`)** immediately exposes its real NPU %, context window, routes, and `thinking` controls (`/catalog`).
- **Hermes `config.yaml`** automatically syncs model capabilities (`reasoning_efforts`, `context_length`, `supports_vision`) and auto-heals deleted defaults across two consecutive reads.
- **Active Chat Prompt:** The main model automatically sees every installed model along with its compact Thinking tag (`think:off|low|high|xhigh`, `think:off|on`, `think:always`, `think:none`) and `[aux]` marker, so it knows exactly what tools and specialists are available.

---

## 2. Single-NPU Coordination & KV-Cache Protection

### Why the Gateway Matters
Tiiny Pocket Lab executes **one inference at a time** on a single NPU, even when multiple models fit in RAM-NPU simultaneously. **Tiiny Gateway (`tiiny-gateway.service`)** acts as the traffic controller:
- Serializes all requests via a strict FIFO queue with durable SQLite v4 settlement receipts.
- Safely evicts idle resident models when loading a heavier specialist (such as a 94% coding model) and cleanly reloads your main model afterward.
- Respects live configurable NPU ceilings (**Chat NPU Limit** default `95%`, **Image NPU Limit** default `85%`) and timeouts (**Image** `1500s`, **Hermes Tool** `1800s`).

### Multi-Model Fit vs Single-Model Only
- **`Multi-Model Fit` (Default):** Keeps your main model and lightweight Auxiliary model co-resident in RAM-NPU while total NPU usage stays within the chat ceiling (`<= 95%`).
- **`Single-Model Only`:** Unloads all other idle models before running the target model for maximum single-model inference speed. Auxiliary routing automatically pauses in this mode.

### Auxiliary Service Model (Why It Speeds Up Long Sessions)
Each model loaded in Tiiny RAM-NPU has its **own independent KV-cache**:
- Calling a *second* model (e.g., 9B Auxiliary) leaves your main model's KV-cache **100% intact**.
- Calling the *same* main model with a different system prompt (like Smart Approval or Background Review) wipes its KV-cache to `0`, forcing a slow cold prefill on long conversations.

Tiiny Commander automatically routes all 6 Hermes text/service slots (`approval`, `compression`, `title_generation`, `review`, `background_review` with `defer: auto`, `curator`) to your chosen Auxiliary model (with `reasoning_effort: none` by default), while **never touching `vision` or non-Tiiny cloud providers**.
- **Smart Fit-Guard:** If you chat with a >90% model (e.g. `Qwen3-Coder-Next` at 94% NPU) where `resident + auxiliary > chat_limit`, middleware automatically routes service calls to the already-resident model instead of triggering eviction thrashing.
- **Keep Auxiliary Resident (ON / OFF):** Keep ON for instant ~0.3s service calls; turn OFF to inject `X-Tiiny-Unload-After: 1` and free NPU RAM immediately after each service call.

---

## 3. Synchronous Expert Delegation (`tiiny_delegate`)

Standard cloud agents spawn parallel background subagents (`delegate_task`), which causes severe eviction ping-pong on a single local NPU. Tiiny Commander disables cloud-parallel `delegation` (`agent.disabled_toolsets: [delegation]`) and provides **`tiiny_delegate`**:

- **Strictly synchronous:** The main model waits until the specialist finishes — zero parallel NPU contention and zero mid-call background review collisions.
- **Built-in safety guards:**
  - **No self-delegation:** Refuses delegating to the caller's own active model and suggests distinct installed alternatives.
  - **Auxiliary protection:** Never selects the reserved `[aux]` service model for specialist work.
  - **Dynamic context scaling:** Automatically scales attached file budgets and `max_tokens` to the chosen specialist's real `declared_input_limit` (safe even for compact 16K–32K models).
  - **Auto-continuation:** If a deep reasoning model exhausts `max_tokens` inside `<think>` before writing its final response, `tiiny_delegate` automatically runs one concise continuation step on the same resident model so the main chat always receives a finished answer.
  - **Zero-false-positive loop guard:** Stops only on true verbatim infinite loops (`>= 120` identical chars repeated 6+ times), never interrupting legitimate reasoning or checkmarks.

### Specialist Tools Mode (Tiiny Lab Dropdown)
Open **Tiiny Lab (`:9120/tiiny`) → Live Delegation Monitor → Specialist Tools Mode** (takes effect immediately without restart):

1. **`Consult Only` (Default):**
   - Specialist receives the task, context, and attached project files (sensitive files like `.env`, keys, and `state.db` are automatically blocked) and returns text advice/fixes only. Zero disk modifications.
2. **`Read-Only Tools`:**
   - Specialist can run up to 12 synchronous steps calling `read_file`, `list_dir`, and `grep_files` inside the project to verify symbols, imports, and edge cases autonomously.
3. **`Full Agent Tools`:**
   - Specialist can additionally call `edit_file`, `write_file`, and `run_command` (60s timeout, dangerous commands blocked) **strictly sandboxed inside the project folder** (`working_dir`).
   - Returns an exact audit log (`files_created`, `files_modified`, `commands_run`, `tool_trace`, `steps_used`) back to the main model so it knows every change made on disk.

### Live Delegation Monitor
While `tiiny_delegate` runs, the bottom WebApp statusbar shows **`Delegate · <model> (<phase> <elapsed>s)`**. Clicking it opens **Tiiny Lab → Live Delegation Monitor**:
- Streams **Task**, **Specialist Thinking**, **Specialist Tool Activity**, and **Specialist Response** live via SSE with cumulative token counts (`~tok`) and generation speed (`tok/s`).
- Scrollable, vertically resizable panels with **sticky-bottom auto-scroll** (pauses automatically when you scroll up to read earlier lines, resumes when you scroll back down).
- **Stop Delegation:** Aborts the NPU stream in ~1s and hands all partial findings collected so far cleanly back to the main model.
- **Clear History:** Resets the 5-run rolling history buffer in one click (without interrupting an active run).

---

## 4. Best Practices for Autonomous Work & Smart Approval

### Always Start Complex Tasks With an Approved Plan
Left without a plan, a main chat model will naturally try to solve everything alone (calling `tiiny_delegate` only as a last resort). For high-quality autonomous builds:
1. Ask Hermes to **propose a step-by-step plan first** (architecture, modules, tests, and which checkpoints require an independent expert via `tiiny_delegate`).
2. **Approve the plan** and tell Hermes to execute it autonomously without pausing between milestones.

Example prompt:
```text
Before writing code, propose a clear step-by-step plan for this project, including:
- automated tests and verification criteria,
- calling `tiiny_delegate` (role="coding") if any bug persists after 2 fix attempts,
- running an independent code audit via `tiiny_delegate` (role="deep_coding" or "reviewer") before the final report.
Once I approve the plan, execute all steps autonomously to completion.
```

### Understanding Hermes Smart Approval
Even in autonomous mode, Hermes's built-in **Smart Approval** may occasionally pause and show a **Run / Reject** confirmation for shell commands that look ambiguous or potentially risky (for example, complex inline `curl` + `python3 -c` pipelines or destructive file operations). This is an intentional human-in-the-loop safety gate — review the command and click **Run** if it is safe.

---

## 5. Per-Model Profiles & Precedence

In **Tiiny Lab**, every chat model card lets you save custom defaults (`temperature`, `top_p`, `min_p`, `top_k`, `presence_penalty`, `frequency_penalty`, `repetition_penalty`, `max_tokens`, `seed`, `default_thinking`) stored safely in `~/.hermes/tiiny-model-profiles.json`.
- **Strict precedence:** `Explicit Caller/UI Setting > Saved Model Profile > TiinyOS Device Default`.
- Profiles are never overwritten by Hermes updates and never silently injected unless you save them or apply a recommended preset.

---

## 6. Extending Tiiny Commander (Video, Music, 3D, Voice/ASR)

Tiiny Commander currently focuses on **Coding**, **Expert Delegation**, and **Image Generation/Editing**. Because Tiiny Gateway and `DynamicRegistry` already discover **all** installed models on your Tiiny device (including Video, Music, 3D, and ASR models) cold via `/catalog`, developers can add new tool providers inside `plugins/tiiny-integration/` following the same synchronous pattern used by `tiiny_image_generate` and `tiiny_delegate` — with zero changes to Hermes core.
