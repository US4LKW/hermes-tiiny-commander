"""Token-protected remote-safe Web Installer UI (0.0.0.0:<port>, NEVER auto-opens browser).

100% English, pure Python 3 stdlib HTTP server + self-contained dark-mode HTML/CSS/JS wizard.
Prints BOTH `http://<hostname>.local:<port>/?token=...` and `http://<lan-ip>:<port>/?token=...`.
"""
from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.parse

from . import docker_mgr, engine, hermes_mgr, tiiny_cli
from .net_utils import build_service_urls, is_valid_ipv4, pick_free_port

_INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Hermes + Tiiny Pocket Lab — Universal Linux Installer</title>
<style>
  :root {
    --bg: #0b101b; --card: #131b2c; --border: #24324d; --text: #e6edf7;
    --muted: #93a4c0; --accent: #3b82f6; --green: #22c55e; --amber: #f59e0b; --red: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); }
  .wrap { max-width: 960px; margin: 28px auto; padding: 0 18px 48px; }
  h1 { font-size: 1.55rem; margin: 0 0 6px; }
  h2 { font-size: 1.15rem; margin: 0 0 12px; }
  .sub { color: var(--muted); font-size: 0.92rem; margin-bottom: 18px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 16px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
  .stat { background: #0e1524; border: 1px solid var(--border); border-radius: 8px; padding: 12px; }
  .stat .k { color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }
  .stat .v { font-size: 0.98rem; font-weight: 600; margin-top: 4px; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; }
  .b-ok { background: rgba(34,197,94,.16); color: #86efac; border: 1px solid rgba(34,197,94,.4); }
  .b-warn { background: rgba(245,158,11,.16); color: #fcd34d; border: 1px solid rgba(245,158,11,.4); }
  .b-err { background: rgba(239,68,68,.16); color: #fca5a5; border: 1px solid rgba(239,68,68,.4); }
  .b-info { background: rgba(59,130,246,.16); color: #93c5fd; border: 1px solid rgba(59,130,246,.4); }
  .btn-row { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 14px; }
  button { cursor: pointer; border-radius: 8px; border: 1px solid var(--border); background: #1a253b; color: var(--text); padding: 10px 16px; font-size: 0.92rem; font-weight: 600; }
  button.primary { background: var(--accent); border-color: #60a5fa; color: #fff; }
  button.success { background: #15803d; border-color: #22c55e; color: #fff; }
  button.danger { background: #991b1b; border-color: #ef4444; color: #fff; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  input[type=text] {
    width: 100%; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border);
    background: #0b101b; color: var(--text); font-size: 0.92rem; margin-top: 4px;
  }
  .spinner {
    display: inline-block; width: 16px; height: 16px; border: 2px solid rgba(147,197,253,.3);
    border-top-color: #60a5fa; border-radius: 50%; animation: spin 0.8s linear infinite; vertical-align: middle; margin-right: 8px;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .loading-box { display: flex; align-items: center; gap: 10px; padding: 14px; border-radius: 8px; background: #0e1524; border: 1px solid var(--border); color: #93c5fd; font-size: 0.92rem; }
  .spinner-sm {
    display: inline-block; width: 11px; height: 11px; border: 2px solid rgba(147,197,253,.35);
    border-top-color: #93c5fd; border-radius: 50%; animation: spin 0.8s linear infinite; vertical-align: middle; margin-right: 5px;
  }
  .models-scroll {
    max-height: 36vh; min-height: 120px; overflow-y: auto; padding: 8px 14px; margin: 10px 0 4px;
    border: 1px solid var(--border); border-radius: 8px; background: #0a101d;
  }
  .pbar-track {
    width: 100%; height: 10px; border-radius: 999px; background: #0a101d;
    border: 1px solid var(--border); overflow: hidden; margin: 10px 0 12px;
  }
  .pbar-fill {
    height: 100%; width: 10%; border-radius: 999px; transition: width 0.5s ease;
    background: linear-gradient(90deg, #2563eb 0%, #38bdf8 50%, #2563eb 100%);
    background-size: 200% 100%;
  }
  .pbar-fill.active { animation: shimmer 1.6s linear infinite; }
  .pbar-fill.done { background: #22c55e; animation: none; }
  .pbar-fill.err { background: #ef4444; animation: none; }
  @keyframes shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
  label { display: block; font-size: 0.85rem; color: var(--muted); margin-top: 10px; }
  .alert { padding: 12px 14px; border-radius: 8px; margin: 12px 0; font-size: 0.9rem; line-height: 1.45; }
  .a-warn { background: rgba(245,158,11,.12); border: 1px solid rgba(245,158,11,.4); color: #fde68a; }
  .a-err { background: rgba(239,68,68,.12); border: 1px solid rgba(239,68,68,.4); color: #fecaca; }
  .a-ok { background: rgba(34,197,94,.12); border: 1px solid rgba(34,197,94,.4); color: #bbf7d0; }
  pre { background: #070b14; border: 1px solid var(--border); border-radius: 8px; padding: 12px; overflow-x: auto; font-size: 0.83rem; line-height: 1.45; white-space: pre-wrap; }
  .logbox { max-height: 26vh; min-height: 120px; overflow-y: auto; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .refbox { max-height: 24vh; min-height: 110px; overflow-y: auto; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .step { display: flex; justify-content: space-between; align-items: center; padding: 8px 10px; border-bottom: 1px solid #1c2740; font-size: 0.9rem; }
  .step:last-child { border-bottom: none; }
  .model-row { display: flex; justify-content: space-between; align-items: center; padding: 6px 0; border-bottom: 1px solid #1c2740; font-family: ui-monospace, monospace; font-size: 0.84rem; }
  .access-opt {
    display: flex; align-items: flex-start; gap: 10px; padding: 11px 13px; margin: 8px 0;
    border: 1px solid var(--border); border-radius: 9px; background: #0e1524; cursor: pointer;
    color: var(--text); font-size: 0.9rem;
  }
  .access-opt:hover { border-color: #60a5fa; }
  .access-opt input[type=radio] { margin-top: 3px; accent-color: var(--accent); flex-shrink: 0; }
  .access-opt .desc { color: var(--muted); font-size: 0.83rem; margin-top: 3px; line-height: 1.4; }
  .tty-alert {
    padding: 13px 15px; border-radius: 9px; margin: 0 0 12px;
    background: rgba(245,158,11,.16); border: 2px solid #f59e0b; color: #fef3c7;
    font-size: 0.92rem; line-height: 1.45; animation: ttyPulse 1.8s ease-in-out infinite;
  }
  @keyframes ttyPulse { 0%, 100% { box-shadow: 0 0 0 0 rgba(245,158,11,.35); } 50% { box-shadow: 0 0 0 6px rgba(245,158,11,0); } }
  .hidden { display: none !important; }
  a { color: #60a5fa; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Hermes Agent + Tiiny Pocket Lab</h1>
  <div class="sub">Universal Portable Linux Installer, Updater, Repair &amp; Uninstaller (Zero Core Patches)</div>

  <div id="global-err" class="alert a-err hidden"></div>
  <div id="global-ok" class="alert a-ok hidden"></div>

  <!-- SCREEN 1: Overview & Mode Selection -->
  <div id="scr-overview" class="card">
    <h2>1. Detected System State &amp; Choose Action</h2>
    <div id="inspect-loading" class="loading-box">
      <span class="spinner"></span>
      <span>Inspecting host environment (Tiiny CLI, Hermes Agent, Gateway, Docker, systemd)... Please wait.</span>
    </div>
    <div id="inspect-retry-box" class="btn-row hidden">
      <button class="primary" onclick="init()">Retry System Inspection</button>
    </div>
    <div id="interrupted-banner" class="alert a-warn hidden"></div>
    <div id="state-grid" class="grid hidden"></div>
    <div class="btn-row hidden" id="mode-buttons">
      <button id="btn-mode-install" class="primary" disabled onclick="selectMode('install')">Install (Fresh Setup)</button>
      <button id="btn-mode-update" disabled onclick="selectMode('update')">Update All Components</button>
      <button id="btn-mode-repair" disabled onclick="selectMode('repair')">Repair / Reinstall / Resume</button>
      <button id="btn-mode-uninstall" class="danger" disabled onclick="selectMode('uninstall')">Uninstall...</button>
    </div>
    <p id="mode-hint" class="muted hidden" style="margin-top:10px;font-size:0.86rem"></p>

    <div id="docker-opt-box" class="stat hidden" style="margin-top:16px;border-color:rgba(59,130,246,.45)">
      <div class="k" style="color:#93c5fd">Optional: Isolated Docker Code Sandbox</div>
      <div class="v" style="font-weight:400;font-size:0.88rem;margin-top:8px">
        <strong>Not required:</strong> Chat, reasoning, image generation, and Tiiny Lab work completely without Docker.
        If you skip it, Hermes is automatically informed that no Docker sandbox exists (zero false assumptions).<br/>
        <strong>Optional upgrade:</strong> Installing Docker unlocks an isolated container sandbox so Hermes can safely run generated scripts &amp; unit tests.<br/>
        <span style="color:#fcd34d"><strong>Terminal sudo notice:</strong> Clicking the button below will prompt for your <code>sudo</code> password safely inside the terminal where you launched this installer (passwords are NEVER sent through your browser).</span>
      </div>
      <div id="docker-opt-status" class="muted" style="margin-top:8px;font-size:0.86rem"></div>
      <div class="btn-row">
        <button id="btn-install-docker" class="primary" onclick="installDockerSandbox()">Install / Enable Docker Sandbox (sudo in terminal)</button>
        <button onclick="init()">Re-check Docker Status</button>
      </div>
    </div>
  </div>

  <!-- SCREEN 1.5: Uninstall Scope Choice -->
  <div id="scr-uninstall" class="card hidden">
    <h2>Choose Uninstall Scope</h2>
    <div class="alert a-ok">
      <strong>Protected Component:</strong> Official <strong>Tiiny CLI</strong> and your Tiiny device enrollment are <strong>NEVER</strong> removed in either mode.
    </div>
    <div class="grid">
      <div class="stat">
        <div class="k">Option 1 — Integration Only (Recommended)</div>
        <div class="v" style="font-weight:400;font-size:0.88rem;margin-top:8px">
          Removes <strong>hermes-tiiny-commander</strong> plugins and portable Tiiny Gateway only.<br/>
          <strong>Keeps:</strong> Hermes Agent, chats, sessions, config, and Official Tiiny CLI.
        </div>
        <label style="margin-top:12px;color:var(--text)">
          <input type="checkbox" id="chk-rm-profiles" /> Also delete saved model profiles (<code>tiiny-model-profiles.json</code>)
        </label>
        <div class="btn-row">
          <button id="btn-uninstall-int" class="primary" onclick="runUninstall('integration_only')">Remove Integration Only</button>
        </div>
      </div>
      <div class="stat" style="border-color:rgba(239,68,68,.5)">
        <div class="k" style="color:#fca5a5">Option 2 — Full Removal (Integration + Hermes Agent)</div>
        <div class="v" style="font-weight:400;font-size:0.88rem;margin-top:8px">
          Removes <strong>hermes-tiiny-commander</strong>, portable Tiiny Gateway, <strong>AND Hermes Agent</strong> (<code>~/.hermes</code>, services, chats).<br/>
          <strong>Keeps:</strong> Official Tiiny CLI only.
        </div>
        <label style="margin-top:12px">Type <code>DELETE ALL</code> to confirm full removal:
          <input type="text" id="inp-del-confirm" placeholder="DELETE ALL" />
        </label>
        <div class="btn-row">
          <button class="danger" onclick="runUninstall('full_with_hermes')">Remove Integration + Hermes Agent</button>
        </div>
      </div>
    </div>

    <div id="uninstall-docker-box" class="stat hidden" style="margin-top:14px">
      <div class="k">Optional Docker Sandbox Cleanup (applies to Option 1 or Option 2 above)</div>
      <div id="uninstall-docker-origin" style="font-size:0.86rem;color:var(--muted);margin-top:6px"></div>
      <label style="margin-top:10px;color:var(--text)">
        <input type="checkbox" id="chk-cleanup-sandbox" /> Remove ONLY Hermes/Tiiny sandbox containers &amp; base image (Safe — keeps Docker Engine and all your other containers)
      </label>
      <div style="margin-top:12px;padding:10px;border:1px solid rgba(239,68,68,.45);border-radius:8px;background:rgba(239,68,68,.07)">
        <label style="color:#fca5a5;margin:0">
          <input type="checkbox" id="chk-rm-docker-engine" onchange="toggleDockerConfirmBox()" /> <strong>Also uninstall Docker Engine system-wide (DESTRUCTIVE)</strong>
        </label>
        <div style="font-size:0.84rem;color:#fecaca;margin-top:6px">
          <strong>WARNING:</strong> Do NOT enable this if you have any other Docker containers or projects on this machine — removing Docker deletes ALL containers, volumes, and images system-wide. Your <code>sudo</code> password will be requested safely in the launching terminal.
        </div>
        <div id="docker-confirm-wrap" class="hidden" style="margin-top:8px">
          <label style="color:#fecaca">Double confirmation — type <code>REMOVE DOCKER</code> to allow system-wide Docker removal:
            <input type="text" id="inp-docker-confirm" placeholder="REMOVE DOCKER" />
          </label>
        </div>
      </div>
    </div>

    <div class="btn-row">
      <button onclick="showScreen('scr-overview')">Back</button>
    </div>
  </div>

  <!-- SCREEN 2: Mandatory Official Tiiny CLI & Enrollment -->
  <div id="scr-tiiny" class="card hidden">
    <h2>2. Mandatory Official Tiiny CLI &amp; Device Enrollment</h2>
    <div id="tiiny-missing-box" class="hidden">
      <div class="alert a-warn">
        <strong>Official Tiiny CLI is not installed.</strong> It is a mandatory component for device discovery,
        TiinyOS authentication, and automatic connection recovery.
      </div>
      <p><strong>Option 1 (Recommended):</strong> Install official Tiiny CLI, activate your device (in <strong>TiinyOS</strong> or via <code>tiiny init</code> if not activated yet), and sign in manually in your terminal first, then re-run the installer:</p>
      <pre id="manual-tiiny-cmds">curl -fsSL "https://tiiny-cli.tiiny.cloud/install-linux.sh" | bash
source ~/.profile
tiiny scan    # or: tiiny connect &lt;DEVICE_IP&gt;  (TiinyOS -&gt; Settings -&gt; Network)
# If your Tiiny device is NOT activated yet, activate it in TiinyOS OR run:
tiiny init
tiiny login
tiiny status  # confirm Connected: True and Activated: True</pre>
      <div class="alert a-ok" style="margin-top:10px">
        <strong>Option 2 (Continue here):</strong> Official Tiiny CLI will be installed automatically. For first-time connection, <code>tiiny login</code> will ask for your exact <strong>TiinyOS username &amp; password safely inside the launching terminal</strong> (passwords are NEVER sent through your browser).<br/>
        <strong>Activation check:</strong> If your Tiiny device has NOT been activated yet (<code>Activated: False</code>), installation will stop cleanly and ask you to activate it via <strong>TiinyOS</strong> or <code>tiiny init</code> first, then re-run this installer.
      </div>
      <div class="btn-row">
        <button onclick="copyEl('manual-tiiny-cmds')">Copy Manual Commands</button>
        <button onclick="finishAndStop('Stopped so you can install, activate, and sign into Tiiny CLI manually first.')">Stop Installer Now (Recommended)</button>
        <button class="primary" onclick="installTiinyCliHere()">Continue Here — Install Tiiny CLI</button>
        <button onclick="backToOverview()">Back</button>
      </div>
    </div>

    <div id="tiiny-unactivated-box" class="hidden">
      <div class="alert a-err">
        <strong>Installation Stopped — Tiiny Device Is Not Activated Yet (<code>Activated: False</code>).</strong><br/>
        Your Tiiny Pocket Lab must be activated before Hermes + Tiiny Commander can be installed.
      </div>
      <p>Activate your device using <strong>TiinyOS</strong> (on-device initial setup) OR manually via <strong>Tiiny CLI</strong> in your terminal, then re-run this installer:</p>
      <pre id="activate-tiiny-cmds">tiiny init
tiiny login
tiiny status   # confirm Connected: True and Activated: True</pre>
      <div class="btn-row">
        <button onclick="copyEl('activate-tiiny-cmds')">Copy Activation Commands</button>
        <button class="primary" onclick="finishAndStop('Stopped: Tiiny device is not activated yet. Activate via TiinyOS or `tiiny init`, then re-run the installer.')">Stop Installer</button>
      </div>
    </div>

    <div id="tiiny-connect-box" class="hidden">
      <p>Discovering your Tiiny Pocket Lab on the local network...</p>
      <div id="scan-results"></div>
      <div id="manual-ip-box" class="hidden">
        <div class="alert a-warn">
          No Tiiny device was found automatically (mDNS / .local may be unavailable on this network).
          Find your device IP on Tiiny: <strong>TiinyOS &rarr; Settings &rarr; Network</strong>.
        </div>
        <label>Tiiny Device IP Address (IPv4)
          <input type="text" id="inp-ip" placeholder="e.g. 192.168.1.50" />
        </label>
        <div class="btn-row">
          <button class="primary" onclick="connectByIp()">Connect to IP</button>
          <button onclick="showNetTrouble()">Stop &amp; Show Network Diagnostics</button>
        </div>
      </div>
      <div id="net-trouble-box" class="hidden">
        <pre id="net-trouble-cmds"></pre>
        <div class="btn-row">
          <button onclick="copyEl('net-trouble-cmds')">Copy Commands</button>
          <button onclick="finishAndStop('Stopped for network troubleshooting. Re-run the installer once tiiny status shows Connected: True and Activated: True.')">Stop Installer</button>
        </div>
      </div>
    </div>

    <div id="tiiny-login-box" class="hidden">
      <div class="alert a-warn">
        <strong>TiinyOS Sign-In Required (in Launching Terminal):</strong> For security and full CLI compatibility,
        passwords are <strong>NEVER</strong> entered in the browser or transmitted over HTTP.<br/>
        Click below to run official <code>tiiny login</code> directly inside the terminal where you launched this installer,
        and enter your exact <strong>TiinyOS username and password</strong> there.<br/>
        <em>Note: If your device is not activated yet (<code>Activated: False</code>), installation will stop and guide you to activate it first.</em>
      </div>
      <div id="tiiny-login-status" class="muted" style="margin:8px 0;font-size:0.88rem"></div>
      <div class="btn-row">
        <button id="btn-tiiny-tty-login" class="primary" onclick="startTerminalTiinyLogin()">Sign in to TiinyOS (in launching terminal)</button>
        <button onclick="showManualIpAgain()">Change Device IP</button>
        <button onclick="showNetTrouble()">Stop &amp; Authenticate Manually</button>
      </div>
    </div>
  </div>

  <!-- SCREEN 2.5: Live Installed Tiiny Models Preview -->
  <div id="scr-models" class="card hidden">
    <h2>2.5. Downloaded Models on Your Tiiny Pocket Lab</h2>
    <div class="alert a-warn" style="margin:8px 0;padding:10px 12px;font-size:0.86rem">
      <strong>Recommendation:</strong> Download all models you plan to use in TiinyOS beforehand so optimal defaults &amp; anti-loop profiles apply automatically.
      Tune anytime later in <strong>Tiiny Lab</strong>: <span id="preview-tiiny-lab-links"></span>
    </div>
    <div id="models-summary" class="muted" style="font-size:0.86rem;margin-bottom:4px"></div>
    <div id="models-list-box" class="models-scroll"></div>
    <label style="display:flex;align-items:flex-start;gap:10px;margin:12px 0 6px;padding:10px 12px;border:1px solid var(--border);border-radius:8px;cursor:pointer;font-size:0.86rem">
      <input type="checkbox" id="chk-doc-tools" style="margin-top:3px" />
      <span>
        <strong>Optional: Install lightweight Python document tools (PDF, Word, Excel, PowerPoint)</strong><br />
        <span class="muted">Installs <code>pypdf</code>, <code>pdfplumber</code>, <code>python-docx</code>, <code>python-pptx</code>, <code>openpyxl</code> into user space (~25 MB, no sudo). Off by default.</span>
      </span>
    </label>
    <div class="btn-row">
      <button class="primary" onclick="afterModelsPreview()">Continue Installation with These Models</button>
      <button onclick="finishAndStop('Paused so you can download more models in TiinyOS first. Re-run the installer anytime to continue.')">Exit Now to Download More Models First</button>
      <button onclick="backToOverview()">Back</button>
    </div>
  </div>

  <!-- SCREEN 2.6: Hermes WebApp & Tiiny Lab Access Mode (only when Hermes has no browser auth yet) -->
  <div id="scr-access" class="card hidden">
    <h2>2.6. How Will You Access Hermes WebApp &amp; Tiiny Lab?</h2>
    <p class="sub" style="margin-bottom:10px">Choose where you plan to open Hermes WebApp &amp; native Tiiny Lab (<code>:9120</code>) in your browser:</p>

    <label class="access-opt">
      <input type="radio" name="web-access-mode" value="lan_with_password" checked />
      <div>
        <div><strong>Over local network / LAN (from another computer — <code>0.0.0.0</code>)</strong> <span class="badge b-warn">Password Required</span></div>
        <div class="desc">Hermes security policy requires a browser username &amp; password for network access. During the <code>web_auth</code> step, you will be alerted here to enter your username &amp; password safely in the <strong>launching terminal</strong> and press Enter (passwords are NEVER sent over HTTP).</div>
      </div>
    </label>

    <label class="access-opt">
      <input type="radio" name="web-access-mode" value="local_no_password" />
      <div>
        <div><strong>Locally on THIS same computer only (<code>127.0.0.1</code>) — No Password</strong> <span class="badge b-ok">Passwordless</span></div>
        <div class="desc">Best when you open the browser on the same Linux machine (or via SSH port forwarding). No browser login prompt.</div>
      </div>
    </label>

    <label class="access-opt">
      <input type="radio" name="web-access-mode" value="local_with_password" />
      <div>
        <div><strong>Locally on THIS same computer only (<code>127.0.0.1</code>) — With Password</strong> <span class="badge b-info">Optional Login</span></div>
        <div class="desc">Loopback-only access protected by a username &amp; password entered safely in the launching terminal during <code>web_auth</code>.</div>
      </div>
    </label>

    <div class="btn-row">
      <button class="primary" onclick="confirmAccessAndStart()">Start Installation</button>
      <button onclick="showScreen('scr-models')">Back</button>
    </div>
  </div>

  <!-- SCREEN 3: Live Progress & Streaming Logs -->
  <div id="scr-progress" class="card hidden">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
      <h2 id="progress-title" style="margin:0">Installing...</h2>
      <span id="progress-elapsed" class="badge b-info">Elapsed: 00:00</span>
    </div>
    <div class="pbar-track"><div id="progress-bar" class="pbar-fill active"></div></div>
    <div id="progress-banner" class="loading-box" style="margin-bottom:12px">
      <span class="spinner"></span>
      <span id="progress-banner-text">Starting operation... Live output streams below.</span>
    </div>
    <div id="terminal-action-banner" class="tty-alert hidden"></div>
    <div id="steps-list"></div>
    <div id="progress-actions" class="btn-row">
      <button id="btn-cancel-job" class="danger" onclick="cancelActiveJob()">Cancel Operation</button>
    </div>
    <div style="display:flex;justify-content:space-between;align-items:center;margin-top:14px">
      <h2 style="margin:0">Live Output</h2>
      <button style="padding:5px 10px;font-size:0.82rem" onclick="copyInstallLog()">Copy Live Log</button>
    </div>
    <pre id="live-log" class="logbox"></pre>
  </div>

  <!-- SCREEN 4: Final Summary, Copyable Reference Card & Explicit Finish -->
  <div id="scr-done" class="card hidden">
    <h2>Installation Complete &amp; Verified</h2>
    <div class="alert a-ok" style="margin:8px 0;padding:9px 12px;font-size:0.86rem">
      All services are active, Hermes core is 100% clean (zero core patches), and your configuration is committed.
      Even if you close this tab or press Ctrl+C in the terminal now, the installed system will remain fully active.
    </div>
    <div id="final-links" class="grid" style="margin-bottom:10px"></div>
    <div class="alert a-warn" style="margin:8px 0;padding:9px 12px;font-size:0.85rem">
      <strong>Future Hermes Updates:</strong> Always prefer running <code>hermes update</code> in your terminal.
      If you click Update in WebApp and see <em>"Backend update failed."</em>, <strong>do NOT click "Try again"</strong> — wait 1–2 min and hard-refresh (<code>Ctrl+F5</code>).
    </div>
    <pre id="ref-card" class="refbox"></pre>
    <div class="btn-row">
      <button onclick="copyEl('ref-card', 'Reference Card')">Copy Reference Card</button>
      <button onclick="copyInstallLog()">Copy Install Log</button>
      <button class="primary" onclick="copyReferenceAndLog()">Copy Reference + Log</button>
      <button class="success" onclick="finishAndStop('Setup finished and confirmed by user.')">Finish &amp; Stop Installer</button>
    </div>
  </div>
</div>

<script>
const TOKEN = new URLSearchParams(window.location.search).get("token") || "";
let STATE = { mode: "install", device_ip: null, snap: null, lastLogs: [], lastCard: null, web_access_mode: "preserve" };
let POLL_TIMER = null;

function api(path, body) {
  const sep = path.includes("?") ? "&" : "?";
  const opts = body !== undefined
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : { method: "GET" };
  return fetch(path + sep + "token=" + encodeURIComponent(TOKEN), opts).then(async r => {
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
    return d;
  });
}

function showErr(msg) {
  const el = document.getElementById("global-err");
  el.textContent = msg; el.classList.remove("hidden");
}
function clearMsg() {
  document.getElementById("global-err").classList.add("hidden");
  document.getElementById("global-ok").classList.add("hidden");
}
function showOk(msg) {
  const el = document.getElementById("global-ok");
  el.textContent = msg; el.classList.remove("hidden");
}
function showScreen(id) {
  ["scr-overview","scr-uninstall","scr-tiiny","scr-models","scr-access","scr-progress","scr-done"].forEach(s => {
    document.getElementById(s).classList.toggle("hidden", s !== id);
  });
}
function copyText(txt, label = "Text") {
  clearMsg();
  const fallbackCopy = () => {
    try {
      const ta = document.createElement("textarea");
      ta.value = txt;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, txt.length);
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) {
        showOk(`${label} copied to clipboard!`);
        return;
      }
    } catch (_) {}
    showErr("Clipboard copy was blocked by your browser; please select the text and copy manually.");
  };
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function" && window.isSecureContext) {
    navigator.clipboard.writeText(txt).then(() => showOk(`${label} copied to clipboard!`)).catch(fallbackCopy);
  } else {
    fallbackCopy();
  }
}

function copyEl(id, label = "Text") {
  const el = document.getElementById(id);
  copyText(el ? (el.textContent || "") : "", label);
}

function copyInstallLog() {
  const txt = (STATE.lastLogs && STATE.lastLogs.length)
    ? STATE.lastLogs.join("\n")
    : (document.getElementById("live-log").textContent || "");
  if (!txt.trim()) return showErr("No installation log output captured yet.");
  copyText(txt, "Installation Log");
}

function copyReferenceAndLog() {
  const refTxt = (document.getElementById("ref-card").textContent || "").trim();
  const logTxt = (STATE.lastLogs && STATE.lastLogs.length)
    ? STATE.lastLogs.join("\n")
    : (document.getElementById("live-log").textContent || "");
  const combined = refTxt + "\n\n================ FULL INSTALLATION LOG ================\n" + logTxt + "\n";
  copyText(combined, "Reference Card + Full Install Log");
}

async function init() {
  const loadEl = document.getElementById("inspect-loading");
  const retryEl = document.getElementById("inspect-retry-box");
  const grid = document.getElementById("state-grid");
  const btnsRow = document.getElementById("mode-buttons");
  const hint = document.getElementById("mode-hint");
  const dBox = document.getElementById("docker-opt-box");
  const intBanner = document.getElementById("interrupted-banner");

  STATE.snap = null;
  if (loadEl) loadEl.classList.remove("hidden");
  if (retryEl) retryEl.classList.add("hidden");
  if (grid) grid.classList.add("hidden");
  if (btnsRow) btnsRow.classList.add("hidden");
  if (hint) hint.classList.add("hidden");
  if (dBox) dBox.classList.add("hidden");
  if (intBanner) intBanner.classList.add("hidden");
  ["btn-mode-install", "btn-mode-update", "btn-mode-repair", "btn-mode-uninstall"].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.disabled = true;
  });

  try {
    const snap = await api("/api/inspect");
    STATE.snap = snap;
    STATE.device_ip = snap.tiiny_cli.device_ip;
    if (snap.previous_state.status === "INTERRUPTED" || snap.previous_state.status === "FAILED") {
      intBanner.textContent = `A previous run stopped at step "${snap.previous_state.current_step || "unknown"}" (${snap.previous_state.status}). "Repair / Reinstall / Resume" is recommended.`;
      intBanner.classList.remove("hidden");
    }
    const dInfo = (snap.os_tools && snap.os_tools.docker_info) || {};
    const dockerLabel = dInfo.label || (snap.os_tools.docker ? "Ready (daemon accessible)" : "Not installed (optional — for isolated code sandbox)");
    if (snap.os_tools && snap.os_tools.systemd_user_ready === false) {
      showErr("Warning: systemd user session bus is not reachable (`systemctl --user`). Background services require a systemd user session (try `loginctl enable-linger $USER` or SSH directly as this user).");
    }
    const items = [
      ["Official Tiiny CLI", snap.tiiny_cli.installed ? `v${snap.tiiny_cli.version || "?"} (READY=${snap.tiiny_cli.ready})` : "Not installed"],
      ["Hermes Agent", snap.hermes.installed ? `v${snap.hermes.version || "?"}` : "Not installed"],
      ["Tiiny Gateway", snap.integration.tiiny_gateway_active ? "Active (127.0.0.1:8767)" : (snap.integration.tiiny_gateway_installed ? "Installed (stopped)" : "Not installed")],
      ["Tiiny Plugins", snap.integration.plugin_tiiny_integration ? "Installed" : "Not installed"],
      ["Docker Sandbox", dockerLabel],
      ["Recommended Action", snap.recommended_mode.toUpperCase()],
    ];
    grid.innerHTML = items.map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");

    // State-aware action buttons (disable unavailable actions to prevent logical confusion)
    const actions = snap.available_actions || {};
    const rec = snap.recommended_mode || "install";
    const specs = [
      ["install", "btn-mode-install", false],
      ["update", "btn-mode-update", false],
      ["repair", "btn-mode-repair", false],
      ["uninstall", "btn-mode-uninstall", true],
    ];
    for (const [key, id, isDanger] of specs) {
      const btn = document.getElementById(id);
      const info = actions[key] || { enabled: true };
      if (!btn) continue;
      btn.disabled = !info.enabled;
      if (info.label) btn.textContent = info.label;
      btn.title = info.enabled ? "" : (info.reason || "Not available in current state");
      btn.classList.remove("primary", "danger");
      if (isDanger) {
        btn.classList.add("danger");
      } else if (info.enabled && key === rec) {
        btn.classList.add("primary");
      }
    }
    if (hint) {
      if (!((actions.update && actions.update.enabled) || (actions.uninstall && actions.uninstall.enabled))) {
        hint.textContent = "Update, Repair, and Uninstall will become available automatically once Hermes + Tiiny Commander is installed.";
      } else if (snap.previous_state.status === "INTERRUPTED" || snap.previous_state.status === "FAILED") {
        hint.textContent = "Resume with Repair / Reinstall / Resume, or clean up with Uninstall.";
      } else {
        hint.textContent = "Existing installation detected — Update, Repair / Reinstall, and Uninstall are unlocked.";
      }
    }
    const uIntBtn = document.getElementById("btn-uninstall-int");
    if (uIntBtn && actions.uninstall) {
      uIntBtn.disabled = !actions.uninstall.integration_only_enabled;
      if (uIntBtn.disabled) uIntBtn.title = "Tiiny Commander integration is not installed.";
    }

    // Optional Docker Sandbox card (shown on Overview only if Docker is not already Ready)
    if (dBox) {
      dBox.classList.toggle("hidden", dInfo.status === "ready");
    }
    // Optional Docker Cleanup section on Uninstall screen (shown only if Docker is installed)
    const uDBox = document.getElementById("uninstall-docker-box");
    if (uDBox) {
      uDBox.classList.toggle("hidden", !dInfo.installed);
      const uOrigin = document.getElementById("uninstall-docker-origin");
      if (uOrigin && dInfo.installed) {
        const originTxt = dInfo.installed_by_installer
          ? "Origin: Installed by this installer."
          : "Origin: Already installed BEFORE this installer — system-wide Docker removal is NOT recommended.";
        const otherTxt = (dInfo.other_containers_count > 0)
          ? ` Detected ${dInfo.other_containers_count} other non-Hermes Docker container(s) on this host!`
          : "";
        uOrigin.textContent = originTxt + otherTxt;
      }
    }
    if (loadEl) loadEl.classList.add("hidden");
    if (grid) grid.classList.remove("hidden");
    if (btnsRow) btnsRow.classList.remove("hidden");
    if (hint) hint.classList.remove("hidden");
  } catch (e) {
    if (loadEl) loadEl.classList.add("hidden");
    if (retryEl) retryEl.classList.remove("hidden");
    showErr("System inspection failed: " + e.message);
  }
}

let DOCKER_POLL = null;
async function installDockerSandbox() {
  clearMsg();
  const btn = document.getElementById("btn-install-docker");
  const stEl = document.getElementById("docker-opt-status");
  if (btn) btn.disabled = true;
  if (stEl) stEl.textContent = "Waiting for your sudo password in the terminal where you launched this installer...";
  showOk("Action required in your terminal: please enter your sudo password there to install/enable Docker Sandbox.");
  try {
    await api("/api/docker/install", {});
    DOCKER_POLL = setInterval(async () => {
      try {
        const dj = await api("/api/docker/job");
        if (stEl && dj.logs && dj.logs.length) {
          stEl.textContent = dj.logs[dj.logs.length - 1];
        }
        if (dj.finished) {
          clearInterval(DOCKER_POLL);
          if (btn) btn.disabled = false;
          if (dj.error) {
            showErr("Docker setup did not complete: " + dj.error);
          } else {
            const relog = dj.result && dj.result.relogin_recommended
              ? " Note: log out and back in once after installation so background services inherit the docker group."
              : "";
            showOk("Docker Sandbox setup completed!" + relog);
            await init();
          }
        }
      } catch (e) {
        clearInterval(DOCKER_POLL);
        if (btn) btn.disabled = false;
        showErr(e.message);
      }
    }, 1000);
  } catch (e) {
    if (btn) btn.disabled = false;
    showErr(e.message);
  }
}

function toggleDockerConfirmBox() {
  const chk = document.getElementById("chk-rm-docker-engine");
  const wrap = document.getElementById("docker-confirm-wrap");
  if (wrap) wrap.classList.toggle("hidden", !(chk && chk.checked));
}

async function backToOverview() {
  clearMsg();
  showScreen("scr-overview");
  await init();
}

async function selectMode(mode) {
  if (!STATE.snap) return;
  clearMsg();
  const actions = (STATE.snap && STATE.snap.available_actions) || {};
  if (actions[mode] && !actions[mode].enabled) {
    showErr(actions[mode].reason || "This action is not available in the current system state.");
    return;
  }
  STATE.mode = mode;
  STATE.web_access_mode = "preserve";
  if (mode === "uninstall") {
    showScreen("scr-uninstall");
    return;
  }
  ["tiiny-missing-box", "tiiny-unactivated-box", "tiiny-connect-box", "tiiny-login-box", "manual-ip-box", "net-trouble-box"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  });
  showScreen("scr-tiiny");
  const t = STATE.snap.tiiny_cli;
  if (!t.installed) {
    document.getElementById("tiiny-missing-box").classList.remove("hidden");
    return;
  }
  showOk("Checking Tiiny CLI updates and status...");
  try {
    const r = await api("/api/tiiny/check", {});
    STATE.device_ip = r.status.device_ip;
    if (r.status.activated === false) {
      showUnactivatedStop();
    } else if (r.status.ready) {
      await loadModelsPreview();
    } else if (r.status.connected) {
      showLoginForm();
    } else {
      await runScan();
    }
  } catch (e) { showErr(e.message); }
}

function showUnactivatedStop() {
  clearMsg();
  ["tiiny-missing-box", "tiiny-connect-box", "tiiny-login-box", "manual-ip-box", "net-trouble-box"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  });
  document.getElementById("tiiny-unactivated-box").classList.remove("hidden");
}

async function installTiinyCliHere() {
  clearMsg();
  showOk("Installing official Tiiny CLI... please wait.");
  try {
    await api("/api/tiiny/install", {});
    document.getElementById("tiiny-missing-box").classList.add("hidden");
    await runScan();
  } catch (e) { showErr(e.message); }
}

async function runScan() {
  document.getElementById("tiiny-connect-box").classList.remove("hidden");
  document.getElementById("tiiny-login-box").classList.add("hidden");
  try {
    const r = await api("/api/tiiny/scan", {});
    const box = document.getElementById("scan-results");
    if (r.devices && r.devices.length) {
      box.innerHTML = r.devices.map(d =>
        `<div class="step"><span>${d.ip} — ${d.label}</span><button class="primary" onclick="connectDirect('${d.ip}')">Connect</button></div>`
      ).join("") + `<div class="btn-row"><button onclick="showManualIpAgain()">Enter Custom IP</button></div>`;
    } else {
      box.innerHTML = "";
      document.getElementById("manual-ip-box").classList.remove("hidden");
    }
  } catch (e) {
    document.getElementById("manual-ip-box").classList.remove("hidden");
    showErr(e.message);
  }
}

function showManualIpAgain() {
  document.getElementById("tiiny-connect-box").classList.remove("hidden");
  document.getElementById("tiiny-login-box").classList.add("hidden");
  document.getElementById("manual-ip-box").classList.remove("hidden");
}

async function connectDirect(ip) {
  document.getElementById("inp-ip").value = ip;
  await connectByIp();
}

async function connectByIp() {
  clearMsg();
  const ip = document.getElementById("inp-ip").value.trim();
  try {
    const r = await api("/api/tiiny/connect", { ip });
    STATE.device_ip = ip;
    if (r.status.activated === false) {
      showUnactivatedStop();
    } else if (r.status.ready) {
      await loadModelsPreview();
    } else {
      showLoginForm();
    }
  } catch (e) {
    showErr(e.message);
    document.getElementById("manual-ip-box").classList.remove("hidden");
  }
}

function showNetTrouble() {
  const ip = document.getElementById("inp-ip").value.trim() || STATE.device_ip || "<DEVICE_IP>";
  document.getElementById("net-trouble-cmds").textContent =
    `# 1. Verify Tiiny is powered on and on the same LAN\n# 2. Check IP in TiinyOS -> Settings -> Network\nping -c 3 ${ip}\ntiiny connect ${ip}\n# If device is not activated yet:\ntiiny init\ntiiny login\ntiiny status\n# 3. Once Connected: True and Activated: True, re-run the installer.`;
  document.getElementById("net-trouble-box").classList.remove("hidden");
}

function showLoginForm() {
  document.getElementById("tiiny-connect-box").classList.add("hidden");
  document.getElementById("tiiny-unactivated-box").classList.add("hidden");
  document.getElementById("tiiny-login-box").classList.remove("hidden");
}

let TIINY_LOGIN_POLL = null;
async function startTerminalTiinyLogin() {
  clearMsg();
  const btn = document.getElementById("btn-tiiny-tty-login");
  const stEl = document.getElementById("tiiny-login-status");
  if (btn) btn.disabled = true;
  if (stEl) stEl.textContent = "Waiting for you to enter your TiinyOS username & password in the launching terminal (`tiiny login`)...";
  showOk("Action required in your terminal: please complete `tiiny login` there (passwords are never entered in the browser).");
  try {
    await api("/api/tiiny/login", {});
    TIINY_LOGIN_POLL = setInterval(async () => {
      try {
        const lj = await api("/api/tiiny/login/job");
        if (lj.finished) {
          clearInterval(TIINY_LOGIN_POLL);
          if (btn) btn.disabled = false;
          if (lj.error === "DEVICE_NOT_ACTIVATED" || (lj.status && lj.status.activated === false)) {
            showUnactivatedStop();
            return;
          }
          if (lj.ok) {
            if (stEl) stEl.textContent = "Authenticated and READY!";
            await loadModelsPreview();
          } else {
            if (stEl) stEl.textContent = "";
            showErr(lj.error || "TiinyOS login did not complete. Please try again.");
          }
        }
      } catch (e) {
        clearInterval(TIINY_LOGIN_POLL);
        if (btn) btn.disabled = false;
        showErr(e.message);
      }
    }, 1000);
  } catch (e) {
    if (btn) btn.disabled = false;
    showErr(e.message);
  }
}

async function loadModelsPreview() {
  clearMsg();
  showScreen("scr-models");
  const tl = STATE.snap.tiiny_lab_urls;
  document.getElementById("preview-tiiny-lab-links").innerHTML = `<code>${tl.hostname_url}</code> / <code>${tl.ip_url}</code>`;
  const sumEl = document.getElementById("models-summary");
  if (sumEl) sumEl.textContent = "Querying live installed models from your Tiiny device...";
  const box = document.getElementById("models-list-box");
  box.innerHTML = `<div class="loading-box"><span class="spinner"></span><span>Loading live installed models from your Tiiny device...</span></div>`;
  try {
    const inv = await api("/api/tiiny/models", { device_ip: STATE.device_ip });
    if (!inv.ok || inv.total_count === 0) {
      if (sumEl) sumEl.textContent = "0 downloaded models detected.";
      box.innerHTML = `<div class="alert a-warn">No downloaded models detected yet (${inv.error || "0 models"}). You can continue now and sync models later after downloading them in TiinyOS.</div>`;
      return;
    }
    if (sumEl) {
      sumEl.textContent = `Found ${inv.total_count} downloaded model(s): ${inv.chat_models.length} Chat · ${inv.image_models.length} Image · ${inv.enhancer_models.length} Enhancers · ${inv.other_models.length} Other (scroll list below)`;
    }
    const renderGroup = (title, arr) => {
      if (!arr || !arr.length) return "";
      return `<h3 style="font-size:0.9rem;margin:10px 0 4px;color:#93c5fd">${title} (${arr.length})</h3>` + arr.map(m => {
        const npu = m.npu_usage != null ? `${Math.round(m.npu_usage)}% NPU` : "";
        const opt = m.auto_optimization ? `<span class="badge b-info">${m.auto_optimization}</span>` : "";
        const run = m.resident ? `<span class="badge b-ok">RUNNING</span>` : "";
        return `<div class="model-row"><span>${m.model_id} ${run} ${opt}</span><span style="color:var(--muted)">${npu}</span></div>`;
      }).join("");
    };
    box.innerHTML =
      renderGroup("Chat & Reasoning Models", inv.chat_models) +
      renderGroup("Image Generation Models", inv.image_models) +
      renderGroup("Prompt Enhancers", inv.enhancer_models) +
      renderGroup("Other Installed Models", inv.other_models);
  } catch (e) {
    if (sumEl) sumEl.textContent = "Model preview unavailable.";
    box.innerHTML = `<div class="alert a-warn">Could not fetch models preview: ${e.message}. You may still continue safely.</div>`;
  }
}

function afterModelsPreview() {
  clearMsg();
  if (STATE.snap && STATE.snap.hermes && STATE.snap.hermes.browser_auth_configured) {
    STATE.web_access_mode = "preserve";
    startPipeline();
    return;
  }
  showScreen("scr-access");
}

function confirmAccessAndStart() {
  clearMsg();
  const picked = document.querySelector('input[name="web-access-mode"]:checked');
  STATE.web_access_mode = picked ? picked.value : "lan_with_password";
  startPipeline();
}

function runUninstall(scope) {
  clearMsg();
  const cleanupSandbox = !!(document.getElementById("chk-cleanup-sandbox") && document.getElementById("chk-cleanup-sandbox").checked);
  const rmDocker = !!(document.getElementById("chk-rm-docker-engine") && document.getElementById("chk-rm-docker-engine").checked);
  if (rmDocker) {
    const dVal = (document.getElementById("inp-docker-confirm").value || "").trim();
    if (dVal !== "REMOVE DOCKER") {
      return showErr('Double confirmation required: type "REMOVE DOCKER" to confirm system-wide Docker Engine removal, or uncheck that box.');
    }
  }
  if (scope === "full_with_hermes") {
    const val = document.getElementById("inp-del-confirm").value.trim();
    if (val !== "DELETE ALL") {
      return showErr('Please type "DELETE ALL" to confirm full removal of Hermes Agent and the integration.');
    }
    startPipeline(true, "full_with_hermes", cleanupSandbox, rmDocker);
    return;
  }
  const rmProf = document.getElementById("chk-rm-profiles").checked;
  startPipeline(rmProf, "integration_only", cleanupSandbox, rmDocker);
}

let JOB_STARTED_MS = 0;
let ELAPSED_TIMER = null;

function _fmtElapsed(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  const m = String(Math.floor(sec / 60)).padStart(2, "0");
  const s = String(sec % 60).padStart(2, "0");
  return `${m}:${s}`;
}

async function cancelActiveJob() {
  const cBtn = document.getElementById("btn-cancel-job");
  if (cBtn) { cBtn.disabled = true; cBtn.textContent = "Cancelling..."; }
  try {
    await api("/api/cancel", {});
    showOk("Cancellation requested — stopping active step cleanly...");
  } catch (e) { showErr(e.message); }
}

async function startPipeline(removeProfiles = false, uninstallScope = "integration_only", cleanupSandbox = false, uninstallDocker = false) {
  clearMsg();
  showScreen("scr-progress");
  document.getElementById("progress-title").textContent = `Running: ${STATE.mode.toUpperCase()}`;
  const bar = document.getElementById("progress-bar");
  const banner = document.getElementById("progress-banner");
  const bText = document.getElementById("progress-banner-text");
  const ttyBanner = document.getElementById("terminal-action-banner");
  const elEl = document.getElementById("progress-elapsed");
  const actRow = document.getElementById("progress-actions");
  if (bar) { bar.className = "pbar-fill active"; bar.style.width = "10%"; }
  if (banner) banner.classList.remove("hidden");
  if (ttyBanner) { ttyBanner.textContent = ""; ttyBanner.classList.add("hidden"); }
  if (bText) bText.textContent = `Starting ${STATE.mode.toUpperCase()}... Live progress and logs stream below.`;
  if (actRow) {
    actRow.innerHTML = `<button id="btn-cancel-job" class="danger" onclick="cancelActiveJob()">Cancel Operation</button>`;
  }
  JOB_STARTED_MS = Date.now();
  if (ELAPSED_TIMER) clearInterval(ELAPSED_TIMER);
  if (elEl) elEl.textContent = "Elapsed: 00:00";
  ELAPSED_TIMER = setInterval(() => {
    if (elEl) elEl.textContent = `Elapsed: ${_fmtElapsed(Date.now() - JOB_STARTED_MS)}`;
  }, 1000);

  if (uninstallDocker) {
    showOk("Terminal notice: system-wide Docker removal will ask for your sudo password inside the launching terminal.");
  }
  try {
    const chkDoc = document.getElementById("chk-doc-tools");
    await api("/api/run", {
      mode: STATE.mode,
      device_ip: STATE.device_ip,
      remove_profiles: removeProfiles,
      uninstall_scope: uninstallScope,
      cleanup_sandbox: cleanupSandbox,
      uninstall_docker_engine: uninstallDocker,
      web_access_mode: STATE.web_access_mode || "preserve",
      install_doc_tools: Boolean(chkDoc && chkDoc.checked),
    });
    if (POLL_TIMER) clearInterval(POLL_TIMER);
    POLL_TIMER = setInterval(pollJob, 1000);
    await pollJob();
  } catch (e) {
    if (ELAPSED_TIMER) clearInterval(ELAPSED_TIMER);
    if (banner) banner.classList.add("hidden");
    if (bar) { bar.className = "pbar-fill err"; bar.style.width = "100%"; }
    showErr(e.message);
  }
}

async function pollJob() {
  try {
    const j = await api("/api/job");
    const steps = j.steps || [];
    const stepsEl = document.getElementById("steps-list");
    stepsEl.innerHTML = steps.map(s => {
      const cls = s.status === "done" ? "b-ok" : (s.status === "failed" ? "b-err" : (s.status === "running" ? "b-info" : "b-warn"));
      const spin = s.status === "running" ? `<span class="spinner-sm"></span>` : "";
      return `<div class="step"><span><strong>${s.id}</strong> — ${s.detail}</span><span class="badge ${cls}">${spin}${s.status.toUpperCase()}</span></div>`;
    }).join("");

    const total = Math.max(steps.length, 1);
    const doneCount = steps.filter(s => s.status === "done").length;
    const runningStep = steps.find(s => s.status === "running");
    const bar = document.getElementById("progress-bar");
    const banner = document.getElementById("progress-banner");
    const bText = document.getElementById("progress-banner-text");
    if (bar && !j.finished) {
      const pct = Math.min(95, Math.max(12, Math.round(((doneCount + (runningStep ? 0.45 : 0)) / total) * 100)));
      bar.style.width = `${pct}%`;
    }
    if (bText && runningStep && !j.finished) {
      bText.textContent = `Working on [${doneCount + 1}/${total}] ${runningStep.detail} — please keep this tab open while live output streams below.`;
    }
    const ttyBanner = document.getElementById("terminal-action-banner");
    if (ttyBanner) {
      if (!j.finished && j.terminal_action) {
        ttyBanner.innerHTML = `<strong>SWITCH TO YOUR LAUNCHING TERMINAL NOW</strong><br/>${j.terminal_action}`;
        ttyBanner.classList.remove("hidden");
      } else {
        ttyBanner.classList.add("hidden");
      }
    }

    const logEl = document.getElementById("live-log");
    const allLogs = j.logs || [];
    STATE.lastLogs = allLogs;
    const tail = allLogs.length > 400 ? allLogs.slice(-400) : allLogs;
    logEl.textContent = tail.join("\n");
    logEl.scrollTop = logEl.scrollHeight;

    if (j.finished) {
      clearInterval(POLL_TIMER);
      if (ELAPSED_TIMER) clearInterval(ELAPSED_TIMER);
      if (banner) banner.classList.add("hidden");
      const actRow = document.getElementById("progress-actions");
      if (j.error) {
        if (bar) { bar.className = "pbar-fill err"; bar.style.width = "100%"; }
        showErr("Operation stopped: " + j.error + " — You can retry with Repair, go Back to Overview (to Uninstall or Inspect), or Stop.");
        if (actRow) {
          actRow.innerHTML = `
            <button class="primary" onclick="STATE.mode='repair'; startPipeline()">Retry / Repair Now</button>
            <button onclick="backToOverview()">Back to Overview</button>
            <button onclick="finishAndStop('Stopped after interruption/error. Re-run the installer anytime to resume or uninstall.')">Stop Installer</button>`;
        }
      } else if (j.mode === "uninstall") {
        if (bar) { bar.className = "pbar-fill done"; bar.style.width = "100%"; }
        const msg = (j.result && j.result.uninstall_scope === "full_with_hermes")
          ? "Full removal complete: hermes-tiiny-commander and Hermes Agent were removed. Official Tiiny CLI was preserved."
          : "Uninstalled hermes-tiiny-commander integration cleanly. Hermes Agent, chats, and official Tiiny CLI were preserved.";
        showOk(msg);
        if (actRow) {
          actRow.innerHTML = `
            <button onclick="backToOverview()">Back to Overview</button>
            <button class="success" onclick="finishAndStop('${msg}')">Finish &amp; Stop Installer</button>`;
        }
      } else {
        if (bar) { bar.className = "pbar-fill done"; bar.style.width = "100%"; }
        if (actRow) actRow.innerHTML = "";
        showFinal(j.result);
      }
    }
  } catch (e) { showErr(e.message); }
}

function _renderServiceLinksHtml(card) {
  const waLinks = card.local_only
    ? `<a href="${card.webapp.hostname_url}" target="_blank">${card.webapp.hostname_url}</a>`
    : `<a href="${card.webapp.hostname_url}" target="_blank">${card.webapp.hostname_url}</a><br/><a href="${card.webapp.ip_url}" target="_blank">${card.webapp.ip_url}</a>`;
  const tlLinks = card.local_only
    ? `<a href="${card.tiiny_lab.hostname_url}" target="_blank">${card.tiiny_lab.hostname_url}</a>`
    : `<a href="${card.tiiny_lab.hostname_url}" target="_blank">${card.tiiny_lab.hostname_url}</a><br/><a href="${card.tiiny_lab.ip_url}" target="_blank">${card.tiiny_lab.ip_url}</a>`;
  return `
    <div class="stat">
      <div class="k">Hermes WebApp (Chat &amp; Agents)</div>
      <div class="v">${waLinks}</div>
    </div>
    <div class="stat">
      <div class="k">Tiiny Lab (Model Parameters &amp; NPU Mode)</div>
      <div class="v">${tlLinks}</div>
    </div>`;
}

function showFinal(result) {
  showScreen("scr-done");
  const card = result.reference_card;
  STATE.lastCard = card;
  document.getElementById("ref-card").textContent = card.text;
  document.getElementById("final-links").innerHTML = _renderServiceLinksHtml(card);
}

async function finishAndStop(msg) {
  try {
    await api("/api/finish", { message: msg });
  } catch (_) {}
  const card = STATE.lastCard;
  if (card) {
    const authHint = (card.local_only && card.web_access_mode !== "local_with_password")
      ? `Mode: Local-only (no password)`
      : `Change password: <code>hermes dashboard password</code>`;
    document.body.innerHTML = `
      <div class="wrap">
        <div id="global-err" class="alert a-err hidden"></div>
        <div id="global-ok" class="alert a-ok hidden"></div>
        <div class="card">
          <h2>Installer Stopped Cleanly — Your Services Are Running</h2>
          <p style="color:#bbf7d0;margin-top:4px">${msg}</p>
          <div class="grid" style="margin:12px 0">
            ${_renderServiceLinksHtml(card)}
            <div class="stat">
              <div class="k">Hermes TUI &amp; Access</div>
              <div class="v" style="font-size:0.86rem;font-weight:400">
                TUI: <code>hermes</code><br/>
                ${authHint}
              </div>
            </div>
          </div>
          <pre id="ref-card" class="refbox"></pre>
          <div class="btn-row">
            <button onclick="copyEl('ref-card', 'Reference Card')">Copy Reference Card</button>
            <button onclick="copyInstallLog()">Copy Install Log</button>
            <button class="primary" onclick="copyReferenceAndLog()">Copy Reference + Log</button>
          </div>
          <p style="color:var(--muted);font-size:0.86rem;margin-top:10px">The temporary installer server has stopped. Keep these links or close this tab anytime.</p>
        </div>
      </div>`;
    document.getElementById("ref-card").textContent = card.text;
    return;
  }
  document.body.innerHTML = `<div class="wrap"><div class="card"><h2>Installer Stopped Cleanly</h2><p>${msg}</p><p style="color:var(--muted)">You can safely close this browser tab.</p></div></div>`;
}

init();
</script>
</body>
</html>
"""


class WebInstallerSession:
    """Thread-safe controller for the temporary Web Installer HTTP server."""

    def __init__(self, release_root: Path, journal: engine.StateJournal) -> None:
        self.release_root = release_root
        self.journal = journal
        self.token = secrets.token_hex(16)
        self.lock = threading.Lock()
        self.tiiny_binary: str | None = tiiny_cli.find_tiiny_binary()
        self.job: dict[str, Any] = {'running': False, 'finished': False, 'mode': None, 'steps': [], 'logs': [], 'result': None, 'error': None, 'terminal_action': None}
        self.docker_job: dict[str, Any] = {'running': False, 'finished': False, 'logs': [], 'result': None, 'error': None}
        self.tiiny_login_job: dict[str, Any] = {'running': False, 'finished': False, 'ok': False, 'status': None, 'error': None}
        self.stop_event = threading.Event()
        self.finish_message = 'Installer stopped.'

    def append_log(self, msg: str) -> None:
        with self.lock:
            self.job['logs'].append(msg)

    def set_terminal_action(self, msg: str | None) -> None:
        with self.lock:
            self.job['terminal_action'] = msg

    def start_tiiny_login_job(self) -> None:
        b = self.tiiny_binary or tiiny_cli.find_tiiny_binary()
        self.tiiny_binary = b
        if not b:
            raise RuntimeError('Official Tiiny CLI is not installed.')
        with self.lock:
            if self.tiiny_login_job['running'] or self.docker_job['running'] or self.job['running']:
                raise RuntimeError('Another terminal or install operation is already running.')
            self.tiiny_login_job = {'running': True, 'finished': False, 'ok': False, 'status': None, 'error': None}

        def _lworker() -> None:
            try:
                ok_a, msg, st = tiiny_cli.login_tiiny_in_tty(b, self.append_log)
                with self.lock:
                    self.tiiny_login_job['ok'] = ok_a
                    self.tiiny_login_job['status'] = st
                    self.tiiny_login_job['error'] = None if ok_a else msg
            except BaseException as exc:
                with self.lock:
                    self.tiiny_login_job['ok'] = False
                    self.tiiny_login_job['error'] = str(exc)
            finally:
                with self.lock:
                    self.tiiny_login_job['running'] = False
                    self.tiiny_login_job['finished'] = True

        threading.Thread(target=_lworker, daemon=True).start()

    def start_docker_install_job(self) -> None:
        with self.lock:
            if self.docker_job['running'] or self.job['running']:
                raise RuntimeError('Another operation is already running.')
            self.docker_job = {'running': True, 'finished': False, 'logs': [], 'result': None, 'error': None}

        def _dlog(msg: str) -> None:
            with self.lock:
                self.docker_job['logs'].append(msg)

        def _dworker() -> None:
            try:
                res = docker_mgr.install_or_enable_docker_sandbox(self.journal, _dlog)
                with self.lock:
                    self.docker_job['result'] = res
            except BaseException as exc:
                with self.lock:
                    self.docker_job['error'] = str(exc)
            finally:
                with self.lock:
                    self.docker_job['running'] = False
                    self.docker_job['finished'] = True

        threading.Thread(target=_dworker, daemon=True).start()

    def update_step(self, step_id: str, status: str, detail: str) -> None:
        with self.lock:
            for s in self.job['steps']:
                if s['id'] == step_id:
                    s['status'] = status
                    s['detail'] = detail
                    return
            self.job['steps'].append({'id': step_id, 'status': status, 'detail': detail})

    def start_job(
        self,
        *,
        mode: str,
        device_ip: str | None,
        remove_profiles: bool = False,
        uninstall_scope: str = 'integration_only',
        cleanup_sandbox: bool = False,
        uninstall_docker_engine: bool = False,
        web_access_mode: str = 'preserve',
        install_doc_tools: bool = False,
    ) -> None:
        with self.lock:
            if self.job['running']:
                raise RuntimeError('Another operation is already running.')
            self.job = {
                'running': True,
                'finished': False,
                'mode': mode,
                'steps': [],
                'logs': [],
                'result': None,
                'error': None,
                'terminal_action': None,
            }

        def _worker() -> None:
            try:
                res = engine.execute_install_pipeline(
                    release_root=self.release_root,
                    journal=self.journal,
                    mode=mode,
                    device_ip=device_ip,
                    tiiny_binary=self.tiiny_binary,
                    log=self.append_log,
                    on_step=self.update_step,
                    remove_profiles_on_uninstall=remove_profiles,
                    uninstall_scope=uninstall_scope,
                    cleanup_sandbox_on_uninstall=cleanup_sandbox,
                    uninstall_docker_engine=uninstall_docker_engine,
                    web_access_mode=web_access_mode,
                    install_doc_tools=install_doc_tools,
                    on_terminal_prompt=self.set_terminal_action,
                )
                with self.lock:
                    self.job['result'] = res
            except BaseException as exc:
                with self.lock:
                    self.job['error'] = str(exc)
            finally:
                with self.lock:
                    self.job['terminal_action'] = None
                    self.job['running'] = False
                    self.job['finished'] = True

        threading.Thread(target=_worker, daemon=True).start()


def make_web_handler(session: WebInstallerSession) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send(self, code: int, body: bytes, ctype: str = 'application/json') -> None:
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode('utf-8'))

        def _check_token(self) -> bool:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            tok = (qs.get('token') or [''])[0]
            if not secrets.compare_digest(tok, session.token):
                self._json(403, {'error': 'Invalid or missing installer session token.'})
                return False
            return True

        def _read_body(self) -> dict[str, Any]:
            n = int(self.headers.get('Content-Length') or '0')
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(min(n, 1024 * 1024)).decode('utf-8'))

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_token():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path in ('/', '/index.html'):
                self._send(200, _INDEX_HTML.encode('utf-8'), 'text/html; charset=utf-8')
            elif path == '/api/inspect':
                self._json(200, engine.inspect_host(session.journal))
            elif path == '/api/job':
                with session.lock:
                    self._json(200, dict(session.job))
            elif path == '/api/docker/job':
                with session.lock:
                    self._json(200, dict(session.docker_job))
            elif path == '/api/tiiny/login/job':
                with session.lock:
                    self._json(200, dict(session.tiiny_login_job))
            else:
                self._json(404, {'error': f'Not found: {path}'})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_token():
                return
            path = urllib.parse.urlsplit(self.path).path
            try:
                body = self._read_body()
                if path == '/api/tiiny/install':
                    session.tiiny_binary = tiiny_cli.install_official_tiiny_cli(session.append_log)
                    self._json(200, {'ok': True, 'binary': session.tiiny_binary})
                elif path == '/api/tiiny/check':
                    b = session.tiiny_binary or tiiny_cli.find_tiiny_binary()
                    session.tiiny_binary = b
                    if not b:
                        self._json(400, {'error': 'Tiiny CLI not installed.'})
                        return
                    up = tiiny_cli.upgrade_tiiny_cli_if_available(b, session.append_log)
                    st = tiiny_cli.get_tiiny_status(b)
                    self._json(200, {'ok': True, 'upgrade': up, 'status': st})
                elif path == '/api/tiiny/scan':
                    b = session.tiiny_binary or tiiny_cli.find_tiiny_binary()
                    devs = tiiny_cli.scan_tiiny_devices(b, session.append_log) if b else []
                    self._json(200, {'ok': True, 'devices': devs})
                elif path == '/api/tiiny/connect':
                    ip = str(body.get('ip') or '').strip()
                    b = session.tiiny_binary or tiiny_cli.find_tiiny_binary()
                    if not b or not is_valid_ipv4(ip):
                        self._json(400, {'error': 'Invalid IPv4 address or Tiiny CLI missing.'})
                        return
                    ok_c, msg = tiiny_cli.connect_tiiny_device(b, ip, session.append_log)
                    if not ok_c:
                        self._json(400, {'error': msg})
                        return
                    self._json(200, {'ok': True, 'status': tiiny_cli.get_tiiny_status(b)})
                elif path == '/api/tiiny/login':
                    session.start_tiiny_login_job()
                    self._json(200, {'ok': True})
                elif path == '/api/tiiny/models':
                    b = session.tiiny_binary or tiiny_cli.find_tiiny_binary()
                    key = tiiny_cli.fetch_tiiny_api_key(b)
                    inv = tiiny_cli.fetch_device_models(device_ip=body.get('device_ip'), api_key=key)
                    self._json(200, inv)
                elif path == '/api/docker/install':
                    session.start_docker_install_job()
                    self._json(200, {'ok': True})
                elif path == '/api/cancel':
                    hermes_mgr.request_cancel()
                    session.append_log('Cancellation requested by user via Web UI.')
                    self._json(200, {'ok': True})
                elif path == '/api/run':
                    raw_access = str(body.get('web_access_mode') or 'preserve')
                    if raw_access not in ('preserve', 'lan_with_password', 'local_no_password', 'local_with_password'):
                        self._json(400, {'error': f'Unsupported web_access_mode: {raw_access}'})
                        return
                    session.start_job(
                        mode=str(body.get('mode') or 'install'),
                        device_ip=body.get('device_ip'),
                        remove_profiles=bool(body.get('remove_profiles', False)),
                        uninstall_scope=str(body.get('uninstall_scope') or 'integration_only'),
                        cleanup_sandbox=bool(body.get('cleanup_sandbox', False)),
                        uninstall_docker_engine=bool(body.get('uninstall_docker_engine', False)),
                        web_access_mode=raw_access,
                        install_doc_tools=bool(body.get('install_doc_tools', False)),
                    )
                    self._json(200, {'ok': True})
                elif path == '/api/finish':
                    session.finish_message = str(body.get('message') or 'Installer finished cleanly.')
                    self._json(200, {'ok': True})
                    session.stop_event.set()
                else:
                    self._json(404, {'error': f'Not found: {path}'})
            except Exception as exc:
                self._json(500, {'error': str(exc)})

    return Handler


def _osc8_link(url: str, *, is_tty: bool | None = None) -> str:
    """Wrap URL in OSC 8 clickable hyperlink sequence when writing to an interactive TTY."""
    tty = sys.stdout.isatty() if is_tty is None else is_tty
    if not tty:
        return url
    return f'\033]8;;{url}\033\\{url}\033]8;;\033\\'


def _copy_to_clipboard(text: str) -> str:
    """Copy text to user clipboard via OSC 52 (works over SSH!) plus local clipboard fallback."""
    osc52_sent = False
    try:
        if sys.stdout.isatty():
            encoded = base64.b64encode(text.encode('utf-8')).decode('ascii')
            # OSC 52 works across SSH in Windows Terminal, iTerm2, VS Code, Kitty, WezTerm, Alacritty
            sys.stdout.write(f'\033]52;c;{encoded}\a')
            sys.stdout.flush()
            osc52_sent = True
    except Exception:
        pass

    local_tool = None
    for cmd in (
        ['wl-copy'],
        ['xclip', '-selection', 'clipboard'],
        ['xsel', '--clipboard', '--input'],
    ):
        if shutil.which(cmd[0]):
            try:
                proc = subprocess.run(cmd, input=text.encode('utf-8'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0)
                if proc.returncode == 0:
                    local_tool = cmd[0]
                    break
            except Exception:
                continue

    if local_tool and osc52_sent:
        return f'clipboard ({local_tool} + terminal OSC 52)'
    if local_tool:
        return f'clipboard ({local_tool})'
    if osc52_sent:
        return 'terminal clipboard (OSC 52)'
    return 'printed above (terminal clipboard unavailable)'


class SigintDoubleTapGuard:
    """Prevents accidental Ctrl+C (when user tries to copy a URL) from killing the Web Installer."""

    def __init__(self, window_seconds: float = 3.0) -> None:
        self.window_seconds = window_seconds
        self._last_ts: float | None = None

    def register_press(self, now: float | None = None) -> bool:
        """Return True ONLY when Ctrl+C is pressed twice within `window_seconds`."""
        ts = time.monotonic() if now is None else now
        if self._last_ts is not None and (ts - self._last_ts) <= self.window_seconds:
            self._last_ts = None
            return True
        self._last_ts = ts
        return False


def _print_web_banner(urls: dict[str, str], port: int) -> None:
    print('\n====================================================================')
    print('  HERMES + TIINY POCKET LAB — WEB INSTALLER RUNNING')
    print('====================================================================')
    print('  Open ONE of these URLs in your browser (Ctrl+Click or copy):')
    print(f'    [1] Hostname URL : {_osc8_link(urls["hostname_url"])}')
    print(f'    [2] LAN IP URL   : {_osc8_link(urls["ip_url"])}')
    print('')
    print('  Quick actions in this terminal (type key + Enter):')
    print('    [1] Copy Hostname URL to clipboard   [2] Copy LAN IP URL to clipboard')
    print('    [u] Print URLs again                 [q] Stop Web Installer')
    print('')
    print('  Copy tip : Use Ctrl+Shift+C or Right-Click -> Copy (NOT Ctrl+C).')
    print('             Pressing Ctrl+C once will NOT stop the installer.')
    print(f'  Firewall : If unreachable over LAN, allow {port}/tcp or run `./install.sh --console`.')
    print('  When done, click "Finish & Stop Installer" in your browser.')
    print('====================================================================\n', flush=True)


def run_web_wizard(release_root: Path, journal: engine.StateJournal, *, preferred_port: int = 8787) -> int:
    """Start the token-protected local Web Installer server (NEVER auto-opens a browser)."""
    session = WebInstallerSession(release_root, journal)
    port = pick_free_port(preferred_port)
    server = ThreadingHTTPServer(('0.0.0.0', port), make_web_handler(session))
    urls = build_service_urls(port, path='/', query=f'token={session.token}')

    _print_web_banner(urls, port)

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    sigint_guard = SigintDoubleTapGuard(window_seconds=3.0)

    def _on_sigint(_sig: int, _frame: Any) -> None:
        if sigint_guard.register_press():
            print('\n[OK] Second Ctrl+C received — stopping Web Installer...', flush=True)
            session.stop_event.set()
        else:
            print(
                '\n[TIP] Caught Ctrl+C — installer is STILL RUNNING!\n'
                '      If you were trying to copy a URL:\n'
                '        - Press [1] or [2] + Enter to copy it to your clipboard automatically\n'
                '        - Or use Ctrl+Shift+C / Right-Click -> Copy / Ctrl+Click the link\n'
                '      To actually stop the Web Installer, press Ctrl+C AGAIN within 3s (or type q + Enter).\n',
                flush=True,
            )

    def _on_sigterm(_sig: int, _frame: Any) -> None:
        session.stop_event.set()

    signal.signal(signal.SIGINT, _on_sigint)
    signal.signal(signal.SIGTERM, _on_sigterm)

    interactive_stdin = False
    try:
        interactive_stdin = sys.stdin is not None and sys.stdin.isatty()
    except Exception:
        interactive_stdin = False

    try:
        while not session.stop_event.is_set():
            if interactive_stdin and not docker_mgr.TTY_SUDO_ACTIVE.is_set():
                try:
                    ready, _, _ = select.select([sys.stdin], [], [], 0.25)
                except (InterruptedError, ValueError, OSError):
                    ready = []
                if ready and not docker_mgr.TTY_SUDO_ACTIVE.is_set():
                    line = sys.stdin.readline()
                    if line == '':
                        interactive_stdin = False
                        continue
                    cmd = line.strip().lower()
                    if cmd in ('1', 'h', 'host'):
                        dest = _copy_to_clipboard(urls['hostname_url'])
                        print(f'[OK] Hostname URL sent to {dest}: {urls["hostname_url"]}', flush=True)
                    elif cmd in ('2', 'i', 'ip', 'c', 'copy'):
                        dest = _copy_to_clipboard(urls['ip_url'])
                        print(f'[OK] LAN IP URL sent to {dest}: {urls["ip_url"]}', flush=True)
                    elif cmd in ('u', 'url', 'urls'):
                        _print_web_banner(urls, port)
                    elif cmd in ('q', 'quit', 'exit', 'stop'):
                        session.finish_message = 'Stopped via terminal command.'
                        session.stop_event.set()
            else:
                time.sleep(0.25)
    finally:
        server.shutdown()
        server.server_close()

    st = journal.load()
    if st.status == 'COMMITTED_COMPLETE':
        card = engine.build_reference_card(web_access_mode=st.web_access_mode or 'preserve')
        wa = card['webapp']
        tl = card['tiiny_lab']
        print('\n[OK] Installation is complete and active — web installer stopped cleanly.')
        if card.get('local_only'):
            print(f'  Hermes WebApp : {_osc8_link(wa["hostname_url"])}')
            print(f'  Tiiny Lab UI  : {_osc8_link(tl["hostname_url"])}')
        else:
            print(f'  Hermes WebApp : {_osc8_link(wa["hostname_url"])}  |  {_osc8_link(wa["ip_url"])}')
            print(f'  Tiiny Lab UI  : {_osc8_link(tl["hostname_url"])}  |  {_osc8_link(tl["ip_url"])}')
        print('  Hermes TUI    : hermes')
        if not card.get('local_only') or card.get('web_access_mode') == 'local_with_password':
            print('  Change login  : hermes dashboard password\n')
        else:
            print('')
        return 0
    if st.status == 'UNINSTALLED':
        print('[OK] Uninstallation complete — web installer stopped cleanly.')
        return 0
    if st.status == 'RUNNING':
        st.status = 'INTERRUPTED'
        st.error = 'Stopped via signal before completion'
        journal.save(st)
        print('[WARN] Stopped before completion. Re-run `./install.sh --mode repair` to resume safely.')
        return 130
    print(f'[OK] {session.finish_message}')
    return 0
