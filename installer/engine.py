"""Core idempotent state-machine engine for Hermes-Tiiny Universal Installer (v2.0.0).

Shared by BOTH Console UI and Web UI:
  - Durable state journal (`~/.local/state/hermes-tiiny-installer/state.json`)
  - Atomic `SIGINT` / `SIGTERM` safety:
      * After `COMMITTED_COMPLETE`: Ctrl+C cleanly stops only the temporary installer
        process/web server and leaves the installed stack 100% healthy and running.
      * During mid-install: records `INTERRUPTED` + exact step so the next launch
        automatically detects and offers Repair / Resume.
  - Supports 4 modes: `install`, `update`, `repair`, `uninstall`.
  - Includes Stage 2.5 live installed-model inventory preview & confirmation gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable

from . import docker_mgr, hermes_mgr, tiiny_cli
from .net_utils import build_service_urls

LogFn = Callable[[str], None]
StepCallback = Callable[[str, str, str], None]  # (step_id, status, detail)


@dataclass
class InstallState:
    schema: int = 1
    status: str = 'IDLE'  # IDLE | RUNNING | INTERRUPTED | COMMITTED_COMPLETE | UNINSTALLED | FAILED
    mode: str | None = None
    current_step: str | None = None
    completed_steps: list[str] = field(default_factory=list)
    device_ip: str | None = None
    error: str | None = None
    docker_installed_by_installer: bool = False
    sandbox_image_pulled_by_installer: bool = False
    web_access_mode: str | None = None
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema': self.schema,
            'status': self.status,
            'mode': self.mode,
            'current_step': self.current_step,
            'completed_steps': list(self.completed_steps),
            'device_ip': self.device_ip,
            'error': self.error,
            'docker_installed_by_installer': self.docker_installed_by_installer,
            'sandbox_image_pulled_by_installer': self.sandbox_image_pulled_by_installer,
            'web_access_mode': self.web_access_mode,
            'updated_at': self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> 'InstallState':
        return cls(
            schema=int(raw.get('schema', 1)),
            status=str(raw.get('status', 'IDLE')),
            mode=raw.get('mode'),
            current_step=raw.get('current_step'),
            completed_steps=list(raw.get('completed_steps') or []),
            device_ip=raw.get('device_ip'),
            error=raw.get('error'),
            docker_installed_by_installer=bool(raw.get('docker_installed_by_installer', False)),
            sandbox_image_pulled_by_installer=bool(raw.get('sandbox_image_pulled_by_installer', False)),
            web_access_mode=raw.get('web_access_mode'),
            updated_at=float(raw.get('updated_at', time.time())),
        )


class StateJournal:
    """Atomic JSON state journal (`0600`) for crash/Ctrl+C-safe resume."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (Path.home() / '.local/state/hermes-tiiny-installer/state.json')

    def load(self) -> InstallState:
        if not self.path.is_file():
            return InstallState()
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                return InstallState.from_dict(raw)
        except Exception:
            pass
        return InstallState()

    def save(self, state: InstallState) -> None:
        state.updated_at = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f'.state.{os.getpid()}.tmp')
        payload = json.dumps(state.to_dict(), indent=2, sort_keys=True).encode('utf-8') + b'\n'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)


def check_linger_enabled() -> bool | None:
    try:
        user = os.environ.get('USER') or Path.home().name
        out = subprocess.check_output(['loginctl', 'show-user', user, '-p', 'Linger', '--value'], text=True, timeout=5).strip().lower()
        return out == 'yes'
    except Exception:
        return None


def check_docker_status() -> dict[str, Any]:
    """Delegate rich Docker status inspection to `docker_mgr`."""
    return docker_mgr.check_docker_status()


def check_systemd_user_ready() -> bool:
    """Verify systemd user session bus is reachable for enabling background services."""
    if not shutil.which('systemctl'):
        return False
    try:
        p = subprocess.run(['systemctl', '--user', 'show-environment'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0)
        return p.returncode == 0
    except Exception:
        return False


def compute_available_actions(
    *,
    hermes_installed: bool,
    plugin_tiiny_integration: bool,
    plugin_image_gen_tiiny: bool,
    gateway_installed: bool,
    previous_status: str,
) -> dict[str, dict[str, Any]]:
    """Compute logically valid installer actions and disabled reasons from detected host state."""
    interrupted = previous_status in ('INTERRUPTED', 'FAILED')
    integration_installed = plugin_tiiny_integration or plugin_image_gen_tiiny or gateway_installed
    anything_installed = hermes_installed or integration_installed
    fully_installed = hermes_installed and plugin_tiiny_integration and plugin_image_gen_tiiny and gateway_installed

    install_enabled = (not fully_installed) and (not interrupted)
    install_label = (
        'Install Tiiny Add-on (Hermes Detected)'
        if (hermes_installed and not integration_installed)
        else 'Install (Fresh Setup)'
    )
    if interrupted:
        install_reason = 'Previous run was interrupted — use Repair / Resume or Uninstall.'
    elif fully_installed:
        install_reason = 'Already installed — use Update or Repair / Reinstall instead.'
    else:
        install_reason = ''

    update_enabled = integration_installed and (not interrupted)
    if interrupted:
        update_reason = 'Finish Repair / Resume before updating.'
    elif not integration_installed:
        update_reason = 'Nothing installed yet — run Install first.'
    else:
        update_reason = ''

    repair_enabled = anything_installed or interrupted
    repair_reason = '' if repair_enabled else 'Nothing installed or interrupted yet — run Install first.'

    uninstall_enabled = anything_installed or interrupted
    uninstall_reason = '' if uninstall_enabled else 'Nothing installed to remove.'

    return {
        'install': {'enabled': install_enabled, 'label': install_label, 'reason': install_reason},
        'update': {'enabled': update_enabled, 'label': 'Update All Components', 'reason': update_reason},
        'repair': {'enabled': repair_enabled, 'label': 'Repair / Reinstall / Resume', 'reason': repair_reason},
        'uninstall': {
            'enabled': uninstall_enabled,
            'label': 'Uninstall...',
            'reason': uninstall_reason,
            'integration_only_enabled': integration_installed or interrupted,
            'full_with_hermes_enabled': anything_installed or interrupted,
        },
    }


def inspect_host(journal: StateJournal) -> dict[str, Any]:
    """Read-only full host inspection used at startup by both Console & Web UI."""
    prev = journal.load()
    tiiny_bin = tiiny_cli.find_tiiny_binary()
    tiiny_ver = tiiny_cli.get_tiiny_version(tiiny_bin) if tiiny_bin else None
    tiiny_st = tiiny_cli.get_tiiny_status(tiiny_bin) if tiiny_bin else {
        'ready': False, 'connected': False, 'authenticated': False, 'device_ip': None, 'username': None, 'raw': ''
    }

    hermes_bin = hermes_mgr.find_hermes_binary()
    hermes_info = hermes_mgr.get_hermes_version_info(hermes_bin) if hermes_bin else {
        'installed': False, 'version': None, 'update_available': False, 'raw': ''
    }

    hhome = hermes_mgr.hermes_home()
    plugin_int = (hhome / 'plugins/tiiny-integration/plugin.yaml').is_file()
    plugin_img = (hhome / 'plugins/image_gen/tiiny/plugin.yaml').is_file()
    gw_active = hermes_mgr.service_is_active('tiiny-gateway.service')
    gw_installed = (
        gw_active
        or (hhome / 'tiiny-gateway-portable/portable_gateway.py').is_file()
        or (Path.home() / '.config/systemd/user/tiiny-gateway.service').is_file()
    )
    gw_health = hermes_mgr.gateway_health_ok()
    linger = check_linger_enabled()
    docker_info = check_docker_status()
    docker_info['installed_by_installer'] = bool(prev.docker_installed_by_installer)
    docker_info['sandbox_image_pulled_by_installer'] = bool(prev.sandbox_image_pulled_by_installer)
    systemd_user_ok = check_systemd_user_ready()

    hermes_present = bool(hermes_info.get('installed')) or hhome.is_dir()
    available_actions = compute_available_actions(
        hermes_installed=hermes_present,
        plugin_tiiny_integration=plugin_int,
        plugin_image_gen_tiiny=plugin_img,
        gateway_installed=gw_installed,
        previous_status=prev.status,
    )

    if prev.status in ('INTERRUPTED', 'FAILED'):
        recommended = 'repair'
    elif plugin_int and hermes_info.get('installed') and tiiny_bin:
        recommended = 'update'
    else:
        recommended = 'install'

    return {
        'previous_state': prev.to_dict(),
        'recommended_mode': recommended,
        'available_actions': available_actions,
        'os_tools': {
            'python3': True,
            'curl': bool(shutil.which('curl')),
            'git': bool(shutil.which('git')),
            'tar': bool(shutil.which('tar')),
            'systemctl': bool(shutil.which('systemctl')),
            'systemd_user_ready': systemd_user_ok,
            'docker': docker_info['accessible'],
            'docker_info': docker_info,
            'linger_enabled': linger,
        },
        'tiiny_cli': {
            'installed': bool(tiiny_bin),
            'binary': tiiny_bin,
            'version': tiiny_ver,
            **tiiny_st,
        },
        'hermes': {
            'binary': hermes_bin,
            **hermes_info,
            'browser_auth_configured': hermes_mgr.is_hermes_browser_auth_configured(hhome),
            'gateway_active': hermes_mgr.service_is_active('hermes-gateway.service'),
            'dashboard_active': hermes_mgr.service_is_active('hermes-dashboard.service'),
        },
        'integration': {
            'tiiny_gateway_installed': gw_installed,
            'tiiny_gateway_active': gw_active,
            'tiiny_gateway_health': gw_health,
            'plugin_tiiny_integration': plugin_int,
            'plugin_image_gen_tiiny': plugin_img,
        },
        'webapp_urls': build_service_urls(9120),
        'tiiny_lab_urls': build_service_urls(9120, path='/tiiny'),
    }


def build_reference_card(
    *,
    linger_enabled: bool | None = True,
    docker_info: dict[str, Any] | None = None,
    web_access_mode: str = 'lan_with_password',
) -> dict[str, Any]:
    """Build the final copyable English reference card with unified WebApp + Tiiny Lab URLs."""
    local_only = web_access_mode in ('local_no_password', 'local_with_password') or (
        web_access_mode == 'preserve' and not hermes_mgr.is_hermes_browser_auth_configured()
    )
    if local_only:
        webapp = {
            'hostname_url': 'http://127.0.0.1:9120',
            'ip_url': 'http://127.0.0.1:9120',
            'host': '127.0.0.1',
            'lan_ip': '127.0.0.1',
        }
        tiiny_lab = {
            'hostname_url': 'http://127.0.0.1:9120/tiiny',
            'ip_url': 'http://127.0.0.1:9120/tiiny',
            'host': '127.0.0.1',
            'lan_ip': '127.0.0.1',
        }
    else:
        webapp = build_service_urls(9120)
        tiiny_lab = build_service_urls(9120, path='/tiiny')
    user = os.environ.get('USER') or Path.home().name
    lan_sample = build_service_urls(9120)

    lines = [
        '====================================================================',
        '  HERMES + TIINY POCKET LAB (v2.0.0) — QUICK REFERENCE & GUIDE',
        '====================================================================',
        '',
    ]
    if local_only:
        auth_desc = (
            'Local-only WITH password (sign in with the username/password you set)'
            if web_access_mode == 'local_with_password'
            else 'Local-only WITHOUT password (127.0.0.1 loopback only)'
        )
        lines.extend([
            f'ACCESS MODE: {auth_desc}',
            '',
            '1. HERMES WEBAPP & TIINY LAB (Unified Single-Port Interface — THIS computer):',
            f'   - WebApp Chat  : {webapp["hostname_url"]}',
            f'   - Tiiny Lab    : {tiiny_lab["hostname_url"]}  (also in the WebApp sidebar)',
            '   Use Tiiny Lab inside WebApp to set Default Chat Model, toggle Auto-Remember,',
            '   switch Multi-Model Fit / Single-Model Only, adjust NPU limits & timeouts,',
            '   and tune per-model sampling/Thinking profiles.',
            '',
            '   REMOTE ACCESS TIP (from another computer via SSH tunnel, no password needed):',
            f'     ssh -L 9120:127.0.0.1:9120 {user}@{lan_sample["lan_ip"]}',
            '   Or to enable direct LAN access with password later, re-run `./install.sh` (Repair).',
        ])
    else:
        lines.extend([
            'ACCESS MODE: Local network / LAN enabled (0.0.0.0 — sign in with your Hermes username & password)',
            '',
            '1. HERMES WEBAPP & TIINY LAB (Unified Single-Port Interface):',
            f'   - Hostname URL : {webapp["hostname_url"]}',
            f'   - LAN IP URL   : {webapp["ip_url"]}',
            f'   - Tiiny Lab    : {tiiny_lab["hostname_url"]}  (also in the WebApp sidebar)',
            '   Use Tiiny Lab inside WebApp to set Default Chat Model, toggle Auto-Remember,',
            '   switch Multi-Model Fit / Single-Model Only, adjust NPU limits & timeouts,',
            '   and tune per-model sampling/Thinking profiles.',
            '',
            '   WEB SIGN-IN:',
            '   Sign in with the Hermes username & password configured during setup.',
            '   To change or reset your password anytime in terminal:',
            '     hermes dashboard password',
            '     systemctl --user restart hermes-gateway.service',
        ])

    lines.extend([
        '',
        '2. HERMES TUI (Terminal UI):',
        '   Run `hermes` directly in your terminal to open the interactive TUI.',
        '',
        '3. IMPORTANT — HOW TO UPDATE HERMES IN THE FUTURE:',
        '   Always prefer updating Hermes from the terminal:',
        '     hermes update',
        '',
        '   NOTE ABOUT WEBAPP UPDATE BUTTON:',
        '   If you click "Update" inside Hermes WebApp, the browser UI may time out',
        '   while rebuilding the Webapp renderer and show "Backend update failed."',
        '   even though the update actually succeeded on the server.',
        '   -> Do NOT click "Try again"!',
        '   -> Wait 1-2 minutes and hard-refresh your browser (Ctrl+F5).',
        '',
        '4. USEFUL CLI COMMANDS:',
        '   - Live status & NPU headroom : hermes tiiny status',
        '   - List installed Tiiny models: hermes tiiny models',
        '   - Default model & remember   : hermes tiiny default [model_id] [--remember on|off]',
        '   - Switch NPU residency mode  : hermes tiiny mode multi_fit | single_model',
        '   - Live NPU memory limits     : hermes tiiny limits [--chat 95 --image 85]',
        '   - Live image/tool timeouts   : hermes tiiny timeouts [--image 1500 --tool 1800]',
        '   - Sync deleted/added models  : hermes tiiny sync --apply',
        '   - Re-run installer/updater   : ./install.sh',
    ])
    if linger_enabled is False:
        lines.extend([
            '',
            '6. KEEP SERVICES RUNNING AFTER SSH LOGOUT (RECOMMENDED):',
            f'   sudo loginctl enable-linger {user}',
        ])
    d_status = (docker_info or {}).get('status')
    if d_status == 'not_installed':
        lines.extend([
            '',
            'OPTIONAL — ENABLE ISOLATED DOCKER CODE SANDBOX (requires sudo):',
            '   curl -fsSL https://get.docker.com | sh',
            f'   sudo usermod -aG docker {user}',
            '   # Then log out and log back in so Docker group takes effect.',
        ])
    elif d_status == 'permission_denied':
        lines.extend([
            '',
            'OPTIONAL — GRANT DOCKER SANDBOX ACCESS TO YOUR USER (requires sudo):',
            f'   sudo usermod -aG docker {user}',
            '   # Then log out and log back in so Docker group takes effect.',
        ])
    elif d_status == 'daemon_stopped':
        lines.extend([
            '',
            'OPTIONAL — START DOCKER DAEMON FOR CODE SANDBOX (requires sudo):',
            '   sudo systemctl enable --now docker',
        ])
    lines.append('====================================================================')
    return {
        'webapp': webapp,
        'tiiny_lab': tiiny_lab,
        'local_only': local_only,
        'web_access_mode': web_access_mode,
        'update_command': 'hermes update',
        'text': '\n'.join(lines),
    }


def execute_install_pipeline(
    *,
    release_root: Path,
    journal: StateJournal,
    mode: str,
    device_ip: str | None,
    tiiny_binary: str | None,
    log: LogFn,
    on_step: StepCallback,
    remove_profiles_on_uninstall: bool = False,
    uninstall_scope: str = 'integration_only',
    cleanup_sandbox_on_uninstall: bool = False,
    uninstall_docker_engine: bool = False,
    web_access_mode: str = 'preserve',
    install_doc_tools: bool = False,
    on_terminal_prompt: Callable[[str | None], None] | None = None,
) -> dict[str, Any]:
    """Execute stages 3..7 (or uninstall) atomically, updating durable state.json at each boundary."""
    hermes_mgr.reset_cancel()
    state = journal.load()
    state.mode = mode
    state.status = 'RUNNING'
    state.error = None
    if device_ip:
        state.device_ip = device_ip
    if mode != 'uninstall':
        state.web_access_mode = web_access_mode
    journal.save(state)

    if mode == 'uninstall':
        if uninstall_scope not in ('integration_only', 'full_with_hermes'):
            raise ValueError(f'Unsupported uninstall_scope: {uninstall_scope}')
        state.current_step = 'uninstall'
        journal.save(state)
        desc = (
            'Removing Hermes-Tiiny Commander AND Hermes Agent (official Tiiny CLI preserved)...'
            if uninstall_scope == 'full_with_hermes'
            else 'Removing Hermes-Tiiny Commander integration only (Hermes Agent & Tiiny CLI preserved)...'
        )
        on_step('uninstall', 'running', desc)
        try:
            if uninstall_scope == 'full_with_hermes':
                res = hermes_mgr.uninstall_full_with_hermes(log)
                done_msg = 'Full removal complete (integration + Hermes Agent removed; official Tiiny CLI preserved).'
            else:
                res = hermes_mgr.uninstall_integration_only(log, remove_profiles=remove_profiles_on_uninstall)
                done_msg = 'Integration removed cleanly (Hermes Agent, chats, and official Tiiny CLI preserved).'

            docker_cleanup_res: dict[str, Any] = {'skipped': True}
            if uninstall_docker_engine:
                on_step('docker_cleanup', 'running', 'Removing Docker Engine system-wide (`sudo` prompt in launching terminal)...')
                docker_cleanup_res = docker_mgr.uninstall_docker_engine(journal, log)
                on_step('docker_cleanup', 'done', 'Docker Engine removed system-wide (Official Tiiny CLI preserved).')
            elif cleanup_sandbox_on_uninstall:
                on_step('docker_cleanup', 'running', 'Cleaning up Hermes/Tiiny sandbox containers & base image only...')
                docker_cleanup_res = docker_mgr.cleanup_sandbox_artifacts(journal, log, remove_image=True)
                on_step('docker_cleanup', 'done', 'Sandbox containers/image cleaned (Docker Engine and your other containers preserved).')

            state = journal.load()
            state.status = 'UNINSTALLED'
            state.current_step = None
            journal.save(state)
            on_step('uninstall', 'done', done_msg)
            return {
                'ok': True,
                'mode': 'uninstall',
                'uninstall_scope': uninstall_scope,
                'docker_cleanup': docker_cleanup_res,
                'result': res,
            }
        except BaseException as exc:
            state.status = 'INTERRUPTED' if isinstance(exc, KeyboardInterrupt) else 'FAILED'
            state.error = str(exc)
            journal.save(state)
            on_step('uninstall', 'failed', str(exc))
            raise

    needs_web_auth = (
        web_access_mode in ('lan_with_password', 'local_with_password')
        and not hermes_mgr.is_hermes_browser_auth_configured()
    )
    steps_plan = [
        ('hermes', 'Hermes Agent, WebApp, Dashboard & TUI'),
    ]
    if needs_web_auth:
        steps_plan.append(('web_auth', 'Hermes WebApp & Tiiny Lab Sign-In (Terminal Prompt)'))
    steps_plan.extend([
        ('gateway', 'Local Tiiny Gateway (127.0.0.1:8767)'),
        ('plugins', 'Hermes-Tiiny Plugins (tiiny-integration & image_gen/tiiny)'),
        ('config', 'Safe Configuration & Dynamic Model Sync'),
    ])
    if install_doc_tools:
        steps_plan.append(('doc_tools', 'Optional Python Document Tools (PDF, Word, Excel, PowerPoint)'))
    steps_plan.append(('verify', 'Final Live Health & Zero-Core-Patch Verification'))
    step_desc = dict(steps_plan)
    # Pre-register all steps as pending so Web & Console UIs display the full roadmap immediately
    for sid, sdesc in steps_plan:
        on_step(sid, 'pending', sdesc)

    summary: dict[str, Any] = {'mode': mode, 'device_ip': device_ip, 'web_access_mode': web_access_mode}
    try:
        # Stage 3: Hermes Agent install/update
        state.current_step = 'hermes'
        journal.save(state)
        on_step('hermes', 'running', step_desc['hermes'])
        h_res = hermes_mgr.ensure_hermes_installed_and_updated(log, force_update=(mode in ('install', 'update', 'repair')))
        hermes_bin = h_res['binary']
        summary['hermes'] = h_res

        if needs_web_auth:
            if 'hermes' not in state.completed_steps:
                state.completed_steps.append('hermes')
            journal.save(state)
            on_step('hermes', 'done', f'Hermes v{h_res.get("version") or "ok"} installed')

            # Stage 3.5: Run `hermes dashboard password` in `/dev/tty` BEFORE starting hermes-dashboard on 0.0.0.0!
            state.current_step = 'web_auth'
            journal.save(state)
            on_step('web_auth', 'running', 'ACTION REQUIRED IN TERMINAL: Enter your Hermes web username & password in the launching terminal...')
            auth_res = hermes_mgr.configure_hermes_web_password_in_tty(
                hermes_bin,
                log,
                on_terminal_prompt=on_terminal_prompt,
            )
            summary['web_auth'] = auth_res
            on_step('web_auth', 'running', 'Starting Hermes WebApp & native Tiiny Lab (:9120) service...')
            svc_res = hermes_mgr.ensure_hermes_webapp_and_dashboard(hermes_bin, log, web_access_mode=web_access_mode)
            summary['hermes_services'] = svc_res
            if 'web_auth' not in state.completed_steps:
                state.completed_steps.append('web_auth')
            journal.save(state)
            on_step('web_auth', 'done', f'Hermes web login configured ({auth_res.get("username") or auth_res.get("action")}) & WebApp ready')
        else:
            svc_res = hermes_mgr.ensure_hermes_webapp_and_dashboard(hermes_bin, log, web_access_mode=web_access_mode)
            summary['hermes_services'] = svc_res
            if 'hermes' not in state.completed_steps:
                state.completed_steps.append('hermes')
            journal.save(state)
            on_step('hermes', 'done', f'Hermes v{h_res.get("version") or "ok"} + WebApp/TUI ready')

        # Stage 4: Local Tiiny Gateway
        state.current_step = 'gateway'
        journal.save(state)
        on_step('gateway', 'running', step_desc['gateway'])
        api_key = tiiny_cli.fetch_tiiny_api_key(tiiny_binary)
        gw_res = hermes_mgr.ensure_tiiny_gateway(
            release_root,
            device_ip=device_ip,
            tiiny_api_key=api_key,
            log=log,
            preserve_existing=(mode != 'repair'),
        )
        summary['gateway'] = gw_res
        if 'gateway' not in state.completed_steps:
            state.completed_steps.append('gateway')
        journal.save(state)
        on_step('gateway', 'done', f'Tiiny Gateway {gw_res["action"]} (healthy on 127.0.0.1:8767)')

        # Stage 5: Plugins
        state.current_step = 'plugins'
        journal.save(state)
        on_step('plugins', 'running', step_desc['plugins'])
        pl_res = hermes_mgr.install_plugins_atomic(release_root, hermes_bin, log)
        summary['plugins'] = pl_res
        if 'plugins' not in state.completed_steps:
            state.completed_steps.append('plugins')
        journal.save(state)
        on_step('plugins', 'done', 'Both plugins installed & validated (15/15)')

        # Stage 6: Safe config & live model sync
        state.current_step = 'config'
        journal.save(state)
        on_step('config', 'running', step_desc['config'])
        cfg_res = hermes_mgr.configure_hermes_for_tiiny(hermes_bin, log, web_access_mode=web_access_mode)
        summary['config'] = cfg_res
        if 'config' not in state.completed_steps:
            state.completed_steps.append('config')
        journal.save(state)
        on_step('config', 'done', 'config.yaml synced & dynamic model profiles applied')

        # Optional Stage 6.5: Lightweight user-space Python document tools (PDF/Word/Excel/PPTX)
        if install_doc_tools:
            state.current_step = 'doc_tools'
            journal.save(state)
            on_step('doc_tools', 'running', step_desc['doc_tools'])
            doc_res = hermes_mgr.install_optional_doc_tools(log)
            summary['doc_tools'] = doc_res
            if 'doc_tools' not in state.completed_steps:
                state.completed_steps.append('doc_tools')
            journal.save(state)
            on_step(
                'doc_tools',
                'done',
                'Python document tools installed (PDF, Word, Excel, PowerPoint)'
                if doc_res.get('ok')
                else f'Skipped/partial ({doc_res.get("error") or "see log"})',
            )

        # Stage 7: Restart, live verification & atomic COMMITTED_COMPLETE
        state.current_step = 'verify'
        journal.save(state)
        on_step('verify', 'running', step_desc['verify'])
        ver_res = hermes_mgr.restart_and_verify_stack(hermes_bin, log)
        summary['verification'] = ver_res
        if 'verify' not in state.completed_steps:
            state.completed_steps.append('verify')
        state.status = 'COMMITTED_COMPLETE'
        state.current_step = None
        state.error = None
        journal.save(state)
        on_step('verify', 'done', 'All services active, Hermes core clean, installation committed!')

        summary['reference_card'] = build_reference_card(
            linger_enabled=check_linger_enabled(),
            docker_info=check_docker_status(),
            web_access_mode=web_access_mode,
        )
        summary['ok'] = True
        return summary
    except BaseException as exc:
        if state.status != 'COMMITTED_COMPLETE':
            state.status = 'INTERRUPTED' if isinstance(exc, KeyboardInterrupt) else 'FAILED'
            state.error = 'Interrupted by user (Ctrl+C)' if isinstance(exc, KeyboardInterrupt) else str(exc)
            journal.save(state)
            if state.current_step:
                on_step(state.current_step, 'failed', state.error)
        raise
