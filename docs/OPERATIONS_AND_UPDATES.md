# Operations & Updates Guide

## 1. Web Interfaces

After installation, two web interfaces are available over your local network:

- **Hermes WebApp (Chat, Agents & Delegation):**
  - `http://<hostname>.local:9120` or `http://<lan-ip>:9120`
- **Tiiny Lab Control Panel (Per-Model Profiles, NPU Mode & Config Sync):**
  - `http://<hostname>.local:9119/tiiny` or `http://<lan-ip>:9119/tiiny`

## 2. Managing Models on TiinyOS

You are free to download or delete models in TiinyOS at any time:
- The **Tiiny Lab** model list and Hermes's live system prompt refresh automatically from the device.
- If you delete a model that was configured as `model.default` or in `advanced-delegation` `model_map`, click **Sync Dead Models** in Tiiny Lab or run:
  ```bash
  hermes tiiny sync --apply
  ```
  It verifies deletion across two consecutive live reads and updates `config.yaml` safely under `config.yaml.lock` with a `0600` backup.

## 3. Tuning Per-Model Parameters & NPU Residency Mode

- **Models without a `Custom Profile` badge** run on native TiinyOS defaults (untouched by middleware).
- **Models with a `Custom Profile` badge** (such as `orcarouter/Qwen4-35B-A3B-Uncensored` with its anti-loop preset) automatically apply their saved defaults to every Hermes request, while any explicit choice you make in a chat always takes precedence.
- Click **Configure** on any chat model card in Tiiny Lab to adjust all 10 parameters (`default_thinking`, `temperature`, `top_p`, `min_p`, `top_k`, `presence_penalty`, `frequency_penalty`, `repetition_penalty`, `max_tokens`, `seed`) and click **Save Profile** (or **Reset to Default**).
- **NPU Residency Mode:**
  - `multi_fit` (default): Keeps multiple models loaded while NPU headroom permits (<= 95%).
  - `single_model`: Safely unloads idle other models before running the target model for maximum single-model inference speed.

## 4. Updating Hermes Agent Safely

Always prefer updating Hermes from your Linux terminal:

```bash
hermes update
```

### Why You Should Prefer Terminal Updates Over the WebApp Button
When updating via the WebApp button, `hermes-gateway` restarts mid-update while the server continues compiling the TUI, Web UI, and Webapp renderer (typically 3–6 minutes). The browser UI can time out waiting and display **"Update didn't finish — Backend update failed."** even when the server update actually succeeded (`outcome: "success"`).

If you ever see that popup after clicking Update in WebApp:
1. **Do NOT click "Try again".**
2. Wait 1–2 minutes and hard-refresh your browser (`Ctrl+F5`).
3. Verify in terminal with `hermes --version` and `hermes tiiny status`.

## 5. Updating or Uninstalling This Integration

```bash
./install.sh --mode update      # Update Tiiny CLI, Hermes, Gateway & plugins safely
./install.sh --mode repair      # Audit & repair any broken or interrupted install
./install.sh --mode uninstall   # Choose: (1) Integration only (keep Hermes) OR (2) Full removal (integration + Hermes); Official Tiiny CLI is NEVER removed
```
