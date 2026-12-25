"""Interactive 100% English Console Wizard for Hermes-Tiiny Universal Installer."""
from __future__ import annotations

from pathlib import Path
import signal
import sys
from typing import Any

from . import docker_mgr, engine, tiiny_cli
from .net_utils import build_service_urls, is_valid_ipv4

# ANSI colors (gracefully disabled when not a TTY)
_USE_COLOR = sys.stdout.isatty()
C_BOLD = '\033[1m' if _USE_COLOR else ''
C_DIM = '\033[2m' if _USE_COLOR else ''
C_GREEN = '\033[32m' if _USE_COLOR else ''
C_YELLOW = '\033[33m' if _USE_COLOR else ''
C_RED = '\033[31m' if _USE_COLOR else ''
C_CYAN = '\033[36m' if _USE_COLOR else ''
C_RESET = '\033[0m' if _USE_COLOR else ''


def _hdr(title: str) -> None:
    print(f'\n{C_BOLD}{C_CYAN}=== {title} ==={C_RESET}')


def _ok(msg: str) -> None:
    print(f'{C_GREEN}[OK]{C_RESET}   {msg}')


def _warn(msg: str) -> None:
    print(f'{C_YELLOW}[WARN]{C_RESET} {msg}')


def _err(msg: str) -> None:
    print(f'{C_RED}[ERR]{C_RESET}  {msg}')


def _info(msg: str) -> None:
    print(f'{C_DIM}       {msg}{C_RESET}', flush=True)


def _ask(prompt: str, default: str = '') -> str:
    suffix = f' [{default}]' if default else ''
    val = input(f'{C_BOLD}{prompt}{suffix}: {C_RESET}').strip()
    return val if val else default


def _ask_choice(prompt: str, valid_keys: list[str], *, default: str, allow_quit: bool = True) -> str:
    """Strictly validate a menu selection; never silently execute a default on typos or 'q'."""
    valid_set = {k.lower() for k in valid_keys}
    while True:
        raw = _ask(prompt, default=default).lower()
        if allow_quit and raw in ('q', 'quit', 'exit', 'cancel'):
            return 'quit'
        if raw in valid_set:
            return raw
        _warn(f'Invalid choice "{raw}". Please enter one of: {", ".join(valid_keys)}.')


def _print_manual_tiiny_instructions() -> None:
    print(f'\n{C_BOLD}How to install, activate & sign into official Tiiny CLI manually:{C_RESET}')
    print('  1. Install official Tiiny CLI:')
    print(f'       {tiiny_cli.OFFICIAL_TIINY_CLI_INSTALL_CMD}')
    print('       source ~/.profile')
    print('  2. Discover or connect to your Tiiny Pocket Lab:')
    print('       tiiny scan')
    print('       # Or connect directly by IP (find it in TiinyOS -> Settings -> Network):')
    print('       tiiny connect <DEVICE_IP>')
    print('  3. If your Tiiny device has NOT been activated yet:')
    print('       - Complete initial activation on the TiinyOS screen, OR run manually:')
    print('       tiiny init')
    print('  4. Sign in with your TiinyOS account and verify READY status:')
    print('       tiiny login')
    print('       tiiny status    # confirm Connected: True and Activated: True')
    print('  5. Once activated and signed in, re-run this installer (`./install.sh` or the curl one-liner).\n')


def _print_device_not_activated_instructions() -> None:
    _err('Installation stopped: Your Tiiny Pocket Lab device is NOT activated yet (`Activated: False`).')
    print('\nPlease activate your device first using ONE of these two methods:')
    print(f'  {C_BOLD}Option A (TiinyOS):{C_RESET} Complete initial device activation directly in TiinyOS.')
    print(f'  {C_BOLD}Option B (Tiiny CLI):{C_RESET} Activate manually from this terminal:')
    print('       tiiny init')
    print('       tiiny login')
    print('       tiiny status    # verify Connected: True and Activated: True')
    print('\nAfter activating your device, re-run this installer (`./install.sh` or the curl one-liner).\n')


def _print_network_troubleshooting(ip: str | None = None) -> None:
    target = ip or '<DEVICE_IP>'
    print(f'\n{C_BOLD}Network & Tiiny CLI Troubleshooting Steps:{C_RESET}')
    print('  1. Verify your Tiiny Pocket Lab is powered on and connected to the same LAN.')
    print('  2. Check its IP address on the device screen: TiinyOS -> Settings -> Network')
    print('  3. Test basic connectivity from this Linux host:')
    print(f'       ping -c 3 {target}')
    print(f'       tiiny connect {target}')
    print('       tiiny login')
    print('       tiiny status')
    print('  4. Once `tiiny status` reports READY, resume setup with:')
    print('       ./install.sh\n')


def _stage2_tiiny_cli_gate(snapshot: dict[str, Any], *, non_interactive: bool = False) -> tuple[str | None, str | None]:
    """Run Stage 2 (Mandatory Tiiny CLI + Discovery/IP Fallback + Double-Confirmed Login).

    Returns `(tiiny_binary, device_ip)` on success, or `(None, None)` if the user chose to exit cleanly.
    """
    _hdr('Stage 2/7 — Mandatory Official Tiiny CLI & Device Enrollment')
    tinfo = snapshot['tiiny_cli']
    binary = tinfo.get('binary')

    if not binary:
        _warn('Official Tiiny CLI is NOT installed on this machine.')
        print('Official Tiiny CLI is a mandatory component for device discovery,')
        print('authentication, and automatic connection recovery.')
        if non_interactive:
            binary = tiiny_cli.install_official_tiiny_cli(print)
        else:
            print('\nChoose how to proceed:')
            print(f'  {C_BOLD}[1]{C_RESET} Stop now and install, activate & sign into Tiiny CLI manually first {C_GREEN}(Recommended){C_RESET}')
            print(f'  {C_BOLD}[2]{C_RESET} Continue here — install official Tiiny CLI now and sign in via terminal (`tiiny login`)')
            print(f'      {C_DIM}Note: For first-time connection, you will be prompted in this terminal for your exact')
            print(f'      TiinyOS username and password. If the device is NOT activated yet (`Activated: False`),')
            print(f'      installation will stop and ask you to activate it via TiinyOS or `tiiny init` first.{C_RESET}')
            choice = _ask_choice('Select option (1 or 2)', ['1', '2'], default='1')
            if choice != '2':
                _print_manual_tiiny_instructions()
                return None, None
            binary = tiiny_cli.install_official_tiiny_cli(print)
    else:
        _ok(f'Official Tiiny CLI found: {binary} (v{tinfo.get("version") or "unknown"})')
        tiiny_cli.upgrade_tiiny_cli_if_available(binary, print)

    # Check current status & activation gate
    st = tiiny_cli.get_tiiny_status(binary)
    if st.get('activated') is False:
        _print_device_not_activated_instructions()
        return None, None
    if st.get('ready'):
        _ok(f'Tiiny CLI is already authenticated and READY (device IP: {st.get("device_ip") or "enrolled"}).')
        return binary, st.get('device_ip')

    device_ip = st.get('device_ip')

    # Step 2C: Connect to device if not already connected
    if not st.get('connected'):
        devices = tiiny_cli.scan_tiiny_devices(binary, print)
        if devices and not non_interactive:
            print('\nDiscovered Tiiny device(s):')
            for i, d in enumerate(devices, 1):
                print(f'  [{i}] {d["ip"]} — {d["label"]}')
            print(f'  [{len(devices) + 1}] Enter a different IP address manually')
            sel = _ask(f'Select device (1-{len(devices) + 1})', default='1')
            if sel.isdigit() and 1 <= int(sel) <= len(devices):
                device_ip = devices[int(sel) - 1]['ip']
                ok_conn, msg = tiiny_cli.connect_tiiny_device(binary, device_ip, print)
                if not ok_conn:
                    _err(f'Failed connecting to {device_ip}: {msg}')
                    device_ip = None
            else:
                device_ip = None
        elif devices and non_interactive:
            device_ip = devices[0]['ip']
            tiiny_cli.connect_tiiny_device(binary, device_ip, print)

        # Manual IP fallback loop (never repeats `tiiny scan`!)
        while not device_ip:
            if non_interactive:
                raise RuntimeError('No Tiiny device discovered and running in non-interactive mode.')
            _warn('No Tiiny Pocket Lab device was detected automatically on the local network.')
            print('mDNS / .local discovery may be disabled on this network.')
            print(f'Please find your device IP on the Tiiny screen: {C_BOLD}TiinyOS -> Settings -> Network{C_RESET}')
            entered = _ask('Enter Tiiny device IP address (or type "exit" to stop)')
            if entered.lower() in ('exit', 'quit', 'q', 'cancel'):
                _print_network_troubleshooting()
                return None, None
            if not is_valid_ipv4(entered):
                _err(f'"{entered}" is not a valid IPv4 address (example: 192.168.1.50).')
                continue
            ok_conn, msg = tiiny_cli.connect_tiiny_device(binary, entered, print)
            if ok_conn:
                device_ip = entered
                break
            _err(f'Could not connect to {entered}: {msg}')
            print('  [1] Enter a different IP address and retry')
            print('  [2] Stop installation and troubleshoot network connectivity')
            act = _ask_choice('Select option (1 or 2)', ['1', '2'], default='1')
            if act in ('2', 'quit'):
                _print_network_troubleshooting(entered)
                return None, None

    # Re-check status & activation gate after connect
    st = tiiny_cli.get_tiiny_status(binary)
    if st.get('activated') is False:
        _print_device_not_activated_instructions()
        return None, None
    if st.get('ready'):
        _ok(f'Device {device_ip or st.get("device_ip")} is READY and authenticated.')
        return binary, device_ip or st.get('device_ip')

    # Step 2D: Real interactive `tiiny login` in terminal (never piped, never sent over HTTP)
    if non_interactive:
        raise RuntimeError('Tiiny CLI requires interactive `tiiny login` authentication.')

    while True:
        print(f'\n{C_BOLD}TiinyOS Device Authentication Required (`tiiny login`){C_RESET}')
        print('Please enter the EXACT username and password you use to sign into TiinyOS.')
        ok_auth, auth_msg, st_after = tiiny_cli.login_tiiny_in_tty(binary, print)
        if auth_msg == 'DEVICE_NOT_ACTIVATED' or st_after.get('activated') is False:
            _print_device_not_activated_instructions()
            return None, None
        if ok_auth:
            _ok(f'TiinyOS authentication verified: READY ({device_ip or st_after.get("device_ip") or "device"}).')
            return binary, device_ip or st_after.get('device_ip')

        _err(f'Authentication failed: {auth_msg}')
        print('  [1] Retry `tiiny login` in this terminal')
        print('  [2] Change Tiiny device IP address')
        print('  [3] Stop installation and sign in / activate manually via terminal')
        act = _ask_choice('Select option (1, 2, or 3)', ['1', '2', '3'], default='1')
        if act == '1':
            continue
        if act == '2':
            new_ip = _ask('Enter Tiiny device IP (from TiinyOS -> Settings -> Network)')
            if is_valid_ipv4(new_ip):
                ok_c, cmsg = tiiny_cli.connect_tiiny_device(binary, new_ip, print)
                if ok_c:
                    device_ip = new_ip
                    st_new = tiiny_cli.get_tiiny_status(binary)
                    if st_new.get('activated') is False:
                        _print_device_not_activated_instructions()
                        return None, None
                else:
                    _err(f'Connect failed: {cmsg}')
            else:
                _err('Invalid IPv4 address.')
            continue
        _print_network_troubleshooting(device_ip)
        return None, None


def _stage2_5_model_preview_gate(binary: str | None, device_ip: str | None, *, non_interactive: bool = False) -> bool:
    """Stage 2.5 — Show currently downloaded Tiiny models and confirm before installing/configuring."""
    _hdr('Stage 2.5 — Installed Tiiny Models Preview & Confirmation')
    api_key = tiiny_cli.fetch_tiiny_api_key(binary)
    inv = tiiny_cli.fetch_device_models(device_ip=device_ip, api_key=api_key)
    tiiny_lab_urls = build_service_urls(9120, path='/tiiny')

    if not inv.get('ok'):
        _warn(f'Could not query live model list yet ({inv.get("error")}). Setup can still continue safely.')
    elif inv['total_count'] == 0:
        _warn('No downloaded models were found on your Tiiny Pocket Lab yet.')
    else:
        _ok(f'Found {inv["total_count"]} downloaded model(s) on your Tiiny Pocket Lab:')
        if inv['chat_models']:
            print(f'\n  {C_BOLD}Chat & Reasoning Models ({len(inv["chat_models"])}):{C_RESET}')
            for m in inv['chat_models']:
                npu = f'{int(m["npu_usage"])}% NPU' if isinstance(m.get('npu_usage'), (int, float)) else 'NPU ?'
                tag = f' {C_GREEN}[RUNNING]{C_RESET}' if m.get('resident') else ''
                opt = f' {C_CYAN}[{m["auto_optimization"]}]{C_RESET}' if m.get('auto_optimization') else ''
                print(f'    - {m["model_id"]} ({npu}){tag}{opt}')
        if inv['image_models']:
            print(f'\n  {C_BOLD}Image Generation Models ({len(inv["image_models"])}):{C_RESET}')
            for m in inv['image_models']:
                npu = f'{int(m["npu_usage"])}% NPU' if isinstance(m.get('npu_usage'), (int, float)) else ''
                print(f'    - {m["model_id"]} {f"({npu})" if npu else ""}')
        if inv['enhancer_models']:
            print(f'\n  {C_BOLD}Prompt Enhancers ({len(inv["enhancer_models"])}):{C_RESET}')
            for m in inv['enhancer_models']:
                print(f'    - {m["model_id"]}')
        if inv['other_models']:
            print(f'\n  {C_BOLD}Other Models ({len(inv["other_models"])}):{C_RESET}')
            for m in inv['other_models']:
                print(f'    - {m["model_id"]}')

    print(f'\n{C_YELLOW}Recommendation:{C_RESET}')
    print('  Before continuing, we recommend downloading all models you plan to use in TiinyOS')
    print('  so optimal defaults and anti-loop optimizations (such as Qwen4) are configured')
    print('  automatically during installation.')
    print('  After installation, you can inspect and tune every model at any time in Tiiny Lab:')
    print(f'    {C_CYAN}{tiiny_lab_urls["hostname_url"]}{C_RESET}')
    print(f'    {C_CYAN}{tiiny_lab_urls["ip_url"]}{C_RESET}')

    if non_interactive:
        return True

    print('\nAre you ready to continue with this model list?')
    print(f'  {C_BOLD}[1]{C_RESET} Continue installation with these models')
    print(f'  {C_BOLD}[2]{C_RESET} Exit now to download more models in TiinyOS first')
    choice = _ask_choice('Select option (1 or 2)', ['1', '2'], default='1')
    if choice != '1':
        print('\nInstallation paused cleanly. Download your desired models in TiinyOS,')
        print('then resume setup anytime by re-running the installer (`./install.sh` or the curl one-liner).\n')
        return False
    return True


def _stage2_6_web_access_gate(snapshot: dict[str, Any], *, non_interactive: bool = False) -> str | None:
    """Stage 2.6 — Choose how Hermes WebApp & native Tiiny Lab (:9120) will be accessed.

    Returns one of: 'preserve', 'lan_with_password', 'local_no_password', 'local_with_password',
    or None if the user chose to quit.
    """
    if (snapshot.get('hermes') or {}).get('browser_auth_configured'):
        _ok('Existing Hermes browser authentication detected — keeping your current login & access settings untouched.')
        return 'preserve'

    if non_interactive:
        return 'local_no_password'

    _hdr('Stage 2.6 — Hermes WebApp & Tiiny Lab (:9120) Access Mode')
    print('Choose how you plan to open Hermes WebApp and Tiiny Lab in your browser:')
    print(f'  {C_BOLD}[1]{C_RESET} Over local network / LAN from another computer (0.0.0.0) — {C_YELLOW}password REQUIRED{C_RESET} by Hermes')
    print(f'      {C_DIM}During setup, this terminal will ask you to create a username & password for browser sign-in.{C_RESET}')
    print(f'  {C_BOLD}[2]{C_RESET} Locally on THIS same computer only (127.0.0.1) — {C_GREEN}NO password{C_RESET}')
    print(f'      {C_DIM}Direct loopback browser access on this machine (or over SSH port forwarding).{C_RESET}')
    print(f'  {C_BOLD}[3]{C_RESET} Locally on THIS same computer only (127.0.0.1) — WITH password')
    print(f'      {C_DIM}Loopback-only access protected by a username & password entered in this terminal.{C_RESET}')
    choice = _ask_choice('Select access mode (1, 2, or 3; q to cancel)', ['1', '2', '3'], default='1')
    if choice == 'quit':
        print('Installation cancelled before making changes.')
        return None
    if choice == '1':
        return 'lan_with_password'
    if choice == '2':
        return 'local_no_password'
    return 'local_with_password'


def run_console_wizard(
    release_root: Path,
    journal: engine.StateJournal,
    *,
    preset_mode: str | None = None,
    non_interactive: bool = False,
    install_doc_tools: bool = False,
) -> int:
    """Run the complete interactive English Console installer/updater/repair/uninstaller."""
    def _on_signal(_sig: int, _frame: Any) -> None:
        st = journal.load()
        if st.status == 'COMMITTED_COMPLETE':
            print(f'\n{C_GREEN}[OK]{C_RESET} Installation is already complete and active — safe exit.')
            raise SystemExit(0)
        raise KeyboardInterrupt()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    try:
        _hdr('Hermes Agent + Tiiny Pocket Lab — Universal Linux Installer (Console Mode)')
        print(f'{C_DIM}Inspecting host environment (Tiiny CLI, Hermes Agent, Gateway, Docker, systemd)...{C_RESET}', flush=True)
        snap = engine.inspect_host(journal)
        prev = snap['previous_state']

        if prev.get('status') in ('INTERRUPTED', 'FAILED'):
            _warn(f'A previous run stopped at step "{prev.get("current_step") or "unknown"}" ({prev.get("status")}). Repair / Resume is recommended.')

        print('\nDetected System State:')
        print(f'  - Official Tiiny CLI : {"Installed v" + (snap["tiiny_cli"]["version"] or "?") if snap["tiiny_cli"]["installed"] else "Not installed"} (READY={snap["tiiny_cli"]["ready"]})')
        h_auth = 'browser login configured' if snap['hermes'].get('browser_auth_configured') else 'no browser login yet'
        print(f'  - Hermes Agent       : {"Installed v" + (snap["hermes"]["version"] or "?") + " (" + h_auth + ")" if snap["hermes"]["installed"] else "Not installed"}')
        gw_lbl = 'active' if snap['integration']['tiiny_gateway_active'] else ('installed (stopped)' if snap['integration'].get('tiiny_gateway_installed') else 'not installed')
        print(f'  - Tiiny Gateway      : {gw_lbl}')
        print(f'  - Tiiny Plugins      : tiiny-integration={snap["integration"]["plugin_tiiny_integration"]}, image_gen/tiiny={snap["integration"]["plugin_image_gen_tiiny"]}')
        d_lbl = (snap['os_tools'].get('docker_info') or {}).get('label') or ('available' if snap['os_tools']['docker'] else 'not detected (optional)')
        print(f'  - Docker Sandbox     : {d_lbl}')
        systemd_ready = snap['os_tools'].get('systemd_user_ready')
        if systemd_ready is False:
            _warn('systemd user session bus (`systemctl --user`) is not reachable. Background services require an active user systemd session.')

        avail = snap.get('available_actions') or {}
        mode = preset_mode
        if mode:
            act_info = avail.get(mode) or {'enabled': True}
            if not act_info.get('enabled', True):
                _err(f'Cannot run --mode {mode}: {act_info.get("reason") or "Not valid for current host state."}')
                return 2
        else:
            rec = snap['recommended_mode']
            if non_interactive:
                mode = rec
            else:
                all_opts = [
                    ('install', (avail.get('install') or {}).get('label') or 'Fresh Install'),
                    ('update', 'Update All Components'),
                    ('repair', 'Repair / Reinstall / Resume'),
                    ('uninstall', 'Uninstall (Integration Only OR Full + Hermes)'),
                ]
                active_opts = [(m, lbl) for m, lbl in all_opts if (avail.get(m) or {}).get('enabled', True)]
                if not active_opts:
                    active_opts = [('install', 'Fresh Install')]

                print('\nSelect Operation:')
                numbered: list[tuple[str, str, str]] = []
                for idx, (m, lbl) in enumerate(active_opts, start=1):
                    k = str(idx)
                    numbered.append((k, m, lbl))
                    badge = f' {C_GREEN}(Recommended){C_RESET}' if m == rec else ''
                    print(f'  {C_BOLD}[{k}]{C_RESET} {lbl}{badge}')
                exit_num = str(len(numbered) + 1)
                print(f'  {C_BOLD}[{exit_num}]{C_RESET} Exit')
                if len(active_opts) == 1 and active_opts[0][0] == 'install':
                    _info('Update, Repair, and Uninstall will appear automatically once installed.')
                default_num = next((k for k, m, _ in numbered if m == rec), '1')
                valid_nums = [k for k, _, _ in numbered] + [exit_num]
                picked = _ask_choice(f'Choose operation (1-{exit_num})', valid_nums, default=default_num)
                if picked in (exit_num, 'quit'):
                    print('Exited without changes.')
                    return 0
                mode = next(m for k, m, _ in numbered if k == picked)

        if systemd_ready is False and mode != 'uninstall' and not non_interactive:
            print('\nBackground services (tiiny-gateway, hermes-gateway) require `systemctl --user`.')
            print('Tip: SSH directly as this user (or enable linger with `sudo loginctl enable-linger $USER`).')
            print(f'  {C_BOLD}[1]{C_RESET} Exit now and fix systemd user session first {C_GREEN}(Recommended){C_RESET}')
            print(f'  {C_BOLD}[2]{C_RESET} Continue anyway (advanced)')
            sc = _ask_choice('Select option (1 or 2)', ['1', '2'], default='1')
            if sc != '2':
                print('Exited without changes.')
                return 0

        remove_profiles = False
        uninstall_scope = 'integration_only'
        cleanup_sandbox = False
        uninstall_docker = False
        web_access_mode = 'preserve'
        tiiny_binary: str | None = snap['tiiny_cli'].get('binary')
        device_ip: str | None = snap['tiiny_cli'].get('device_ip')

        if mode == 'uninstall':
            u_avail = avail.get('uninstall') or {}
            int_enabled = bool(u_avail.get('integration_only_enabled', True))
            if non_interactive:
                if not int_enabled:
                    _err('Non-interactive uninstall only removes the Tiiny integration, which is not installed. Run interactively to confirm full Hermes removal.')
                    return 2
            else:
                _hdr('Uninstall — Step 1: Choose Removal Scope')
                print(f'{C_CYAN}Protected:{C_RESET} Official Tiiny CLI and your Tiiny device enrollment are NEVER removed.')
                print(f'{C_CYAN}Docker   :{C_RESET} Docker Engine & your containers are NEVER touched unless you explicitly choose so in Step 2.\n')
                u_opts: list[tuple[str, str]] = []
                if int_enabled:
                    u_opts.append(('integration_only', f'Remove {C_BOLD}hermes-tiiny-commander{C_RESET} integration only (gateway & plugins) — {C_GREEN}Keep Hermes Agent & chats (Recommended){C_RESET}'))
                u_opts.append(('full_with_hermes', f'{C_RED}Full Removal{C_RESET}: Remove {C_BOLD}hermes-tiiny-commander{C_RESET} AND {C_BOLD}Hermes Agent{C_RESET} (all Hermes data/chats) — Keep Official Tiiny CLI'))
                for idx, (_, label) in enumerate(u_opts, start=1):
                    print(f'  {C_BOLD}[{idx}]{C_RESET} {label}')
                cancel_num = str(len(u_opts) + 1)
                print(f'  {C_BOLD}[{cancel_num}]{C_RESET} Cancel and exit')
                valid_u = [str(i) for i in range(1, len(u_opts) + 1)] + [cancel_num]
                u_choice = _ask_choice(f'Select uninstall option (1-{cancel_num})', valid_u, default=cancel_num if len(u_opts) == 1 else '1')
                if u_choice in (cancel_num, 'quit'):
                    print('Uninstall cancelled.')
                    return 0
                uninstall_scope = u_opts[int(u_choice) - 1][0]
                if uninstall_scope == 'integration_only':
                    ans = _ask('Also remove saved per-model profiles (~/.hermes/tiiny-model-profiles.json)? (y/N)', default='n')
                    if ans.lower() in ('q', 'quit', 'cancel'):
                        print('Uninstall cancelled.')
                        return 0
                    remove_profiles = ans.lower().startswith('y')

                # Step 2 (BEFORE final confirmation!): Optional Docker Sandbox / Engine cleanup
                dinfo = snap['os_tools'].get('docker_info') or {}
                if dinfo.get('installed'):
                    _hdr('Uninstall — Step 2: Optional Docker Sandbox Cleanup')
                    other_c = int(dinfo.get('other_containers_count') or 0)
                    origin = (
                        'installed by this installer'
                        if dinfo.get('installed_by_installer')
                        else 'installed BEFORE this installer — system-wide removal NOT recommended'
                    )
                    print(f'  Docker status : {dinfo.get("label")} ({origin})')
                    if other_c > 0:
                        _warn(f'Detected {other_c} other non-Hermes Docker container(s) on this host!')
                    print(f'  {C_BOLD}[1]{C_RESET} Keep Docker Engine and ALL containers/images untouched {C_GREEN}(Safest default){C_RESET}')
                    print(f'  {C_BOLD}[2]{C_RESET} Remove ONLY Hermes/Tiiny sandbox containers & base image (safe — keeps Docker & your other containers)')
                    print(f'  {C_BOLD}[3]{C_RESET} {C_RED}Uninstall Docker Engine system-wide{C_RESET} (DESTRUCTIVE: deletes ALL containers, volumes & images on this machine, including your personal/other projects; requires sudo)')
                    d_pick = _ask_choice('Choose Docker option (1, 2, or 3; q to cancel)', ['1', '2', '3'], default='1')
                    if d_pick == 'quit':
                        print('Uninstall cancelled.')
                        return 0
                    if d_pick == '2':
                        cleanup_sandbox = True
                    elif d_pick == '3':
                        _warn('THINK CAREFULLY: Uninstalling Docker Engine permanently deletes ALL Docker containers, volumes, and images on this entire machine — including any personal or non-Hermes projects!')
                        print('If you use Docker for anything else on this machine, press Enter to KEEP Docker.')
                        d_confirm = _ask('Type "REMOVE DOCKER" to confirm system-wide Docker removal (or press Enter to keep Docker)')
                        if d_confirm == 'REMOVE DOCKER':
                            uninstall_docker = True
                        else:
                            print('System-wide Docker removal skipped — Docker Engine and your containers will be preserved.')

                # Step 3: Exact Summary & Final Confirmation (user sees EVERY item before confirming!)
                _hdr('Uninstall — Final Summary & Confirmation')
                will_remove: list[str] = ['hermes-tiiny-commander plugins & portable Tiiny Gateway']
                will_keep: list[str] = ['Official Tiiny CLI & Tiiny device enrollment']
                if uninstall_scope == 'full_with_hermes':
                    will_remove.append('Hermes Agent (~/.hermes, chats, sessions, config, systemd services)')
                else:
                    if remove_profiles:
                        will_remove.append('Saved Tiiny per-model profiles (~/.hermes/tiiny-model-profiles.json)')
                    else:
                        will_keep.append('Saved Tiiny per-model profiles (~/.hermes/tiiny-model-profiles.json)')
                    will_keep.append('Hermes Agent, chats, sessions & config')
                if dinfo.get('installed'):
                    if uninstall_docker:
                        will_remove.append('Docker Engine SYSTEM-WIDE (ALL containers, volumes & images on this host!)')
                    elif cleanup_sandbox:
                        will_remove.append('Hermes/Tiiny sandbox containers & base image ONLY')
                        will_keep.append('Docker Engine & all your other containers/images')
                    else:
                        will_keep.append('Docker Engine & all containers/images (100% untouched)')

                print(f'  {C_RED}WILL BE REMOVED:{C_RESET}')
                for item in will_remove:
                    print(f'    - {item}')
                print(f'  {C_GREEN}WILL BE PRESERVED (UNTOUCHED):{C_RESET}')
                for item in will_keep:
                    print(f'    - {item}')
                print('')

                if uninstall_scope == 'full_with_hermes':
                    confirm_phrase = _ask('Type "DELETE ALL" to proceed with removal (or press Enter to cancel)')
                    if confirm_phrase != 'DELETE ALL':
                        print('Uninstall cancelled — nothing was removed.')
                        return 0
                else:
                    confirm_int = _ask('Proceed with uninstalling integration? (y/N)', default='n')
                    if not confirm_int.lower().startswith('y'):
                        print('Uninstall cancelled — nothing was removed.')
                        return 0
        else:
            tiiny_binary, device_ip = _stage2_tiiny_cli_gate(snap, non_interactive=non_interactive)
            if tiiny_binary is None:
                return 0

            # Optional Stage 2.2: Isolated Docker Code Sandbox (only prompted when not already ready)
            dinfo = snap['os_tools'].get('docker_info') or {}
            if not non_interactive and dinfo.get('status') != 'ready':
                _hdr('Stage 2.2 — Optional Isolated Docker Code Sandbox')
                print('Docker Sandbox is OPTIONAL:')
                print('  - Chat, reasoning, image generation, and Tiiny Lab work completely without Docker.')
                print('  - If installed, Hermes gains an isolated container sandbox for safely running generated scripts & tests.')
                print('  - If you skip Docker, Hermes is automatically informed that no Docker sandbox exists (zero false assumptions).')
                print(f'  Current Docker status: {C_YELLOW}{dinfo.get("label") or "Not installed"}{C_RESET}\n')
                print(f'  {C_BOLD}[1]{C_RESET} Skip Docker Sandbox for now {C_GREEN}(continue without sudo){C_RESET}')
                print(f'  {C_BOLD}[2]{C_RESET} Install / Enable Docker Sandbox now (will prompt for sudo password in this terminal)')
                d_choice = _ask_choice('Select option (1 or 2; q to cancel)', ['1', '2'], default='1')
                if d_choice == 'quit':
                    print('Installation cancelled before making changes.')
                    return 0
                if d_choice == '2':
                    try:
                        d_res = docker_mgr.install_or_enable_docker_sandbox(journal, _info)
                        if d_res.get('relogin_recommended'):
                            _warn('Docker was installed. Log out and back in once after setup so background services inherit the `docker` group.')
                        else:
                            _ok('Docker Sandbox is ready!')
                    except Exception as dexc:
                        _err(f'Docker setup did not finish: {dexc}')
                        cont = _ask_choice('Continue installing Hermes + Tiiny without Docker Sandbox? (1=Yes, 2=Exit)', ['1', '2'], default='1')
                        if cont != '1':
                            return 0

            if not _stage2_5_model_preview_gate(tiiny_binary, device_ip, non_interactive=non_interactive):
                return 0

            picked_access = _stage2_6_web_access_gate(snap, non_interactive=non_interactive)
            if picked_access is None:
                return 0
            web_access_mode = picked_access

            if not non_interactive and not install_doc_tools:
                _hdr('Stage 2.7 — Optional Lightweight Python Document Tools')
                print('Adds local PDF, Word (.docx), Excel (.xlsx), and PowerPoint (.pptx) Python libraries:')
                print('  - Packages: pypdf, pdfplumber, python-docx, python-pptx, openpyxl (~25 MB, user-space, no sudo)')
                print('  - Default is No — skip if you only need coding & image generation.\n')
                ans = _ask_choice(
                    'Install lightweight Python document tools: PDF/Word/Excel/PPTX? [y/N]',
                    ['y', 'yes', 'n', 'no'],
                    default='n',
                )
                if ans == 'quit':
                    print('Installation cancelled before making changes.')
                    return 0
                install_doc_tools = ans in ('y', 'yes')

        _hdr(f'Executing Operation: {mode.upper()}')

        step_order: list[str] = []
        captured_logs: list[str] = []

        def _log_and_capture(msg: str) -> None:
            captured_logs.append(msg)
            _info(msg)

        def on_step(step_id: str, status: str, detail: str) -> None:
            if step_id not in step_order:
                step_order.append(step_id)
            idx = step_order.index(step_id) + 1
            tot = len(step_order)
            if status == 'pending':
                return
            if status == 'running':
                captured_logs.append(f'[RUN {idx}/{tot}] [{step_id}] {detail}')
                print(f'\n{C_CYAN}[RUN {idx}/{tot}]{C_RESET} [{step_id}] {detail}', flush=True)
            elif status == 'done':
                captured_logs.append(f'[OK {idx}/{tot}] [{step_id}] {detail}')
                _ok(f'[{idx}/{tot} {step_id}] {detail}')
            elif status == 'failed':
                captured_logs.append(f'[ERR {idx}/{tot}] [{step_id}] {detail}')
                _err(f'[{idx}/{tot} {step_id}] {detail}')

        result = engine.execute_install_pipeline(
            release_root=release_root,
            journal=journal,
            mode=mode,
            device_ip=device_ip,
            tiiny_binary=tiiny_binary,
            log=_log_and_capture,
            on_step=on_step,
            remove_profiles_on_uninstall=remove_profiles,
            uninstall_scope=uninstall_scope,
            cleanup_sandbox_on_uninstall=cleanup_sandbox,
            uninstall_docker_engine=uninstall_docker,
            web_access_mode=web_access_mode,
            install_doc_tools=install_doc_tools,
        )

        if mode == 'uninstall':
            docker_note = (
                ' Docker Engine was removed system-wide.'
                if uninstall_docker
                else (' Hermes/Tiiny sandbox containers cleaned; Docker Engine preserved.' if cleanup_sandbox else ' Docker Engine (if present) was preserved untouched.')
            )
            if uninstall_scope == 'full_with_hermes':
                _ok(f'Full removal completed: hermes-tiiny-commander and Hermes Agent were removed. Official Tiiny CLI was preserved.{docker_note}')
            else:
                _ok(f'hermes-tiiny-commander integration uninstalled cleanly. Your Hermes Agent, chats, and official Tiiny CLI were preserved.{docker_note}')
            return 0

        # Stage 8: Final Reference Card & Explicit Finish Confirmation
        from . import web_ui
        card = result['reference_card']
        wa = card['webapp']
        tl = card['tiiny_lab']
        print('\n' + card['text'] + '\n')
        print(f'  {C_BOLD}Quick Clickable Links (Ctrl+Click):{C_RESET}')
        if card.get('local_only'):
            print(f'    Hermes WebApp : {web_ui._osc8_link(wa["hostname_url"])}')
            print(f'    Tiiny Lab UI  : {web_ui._osc8_link(tl["hostname_url"])}')
        else:
            print(f'    Hermes WebApp : {web_ui._osc8_link(wa["hostname_url"])}  |  {web_ui._osc8_link(wa["ip_url"])}')
            print(f'    Tiiny Lab UI  : {web_ui._osc8_link(tl["hostname_url"])}  |  {web_ui._osc8_link(tl["ip_url"])}')
        print(f'    Hermes TUI    : {C_CYAN}hermes{C_RESET}')
        if not card.get('local_only') or card.get('web_access_mode') == 'local_with_password':
            print(f'    Change login  : {C_CYAN}hermes dashboard password{C_RESET}\n')
        else:
            print('')
        _ok('Installation is COMPLETE and COMMITTED. All services are verified and active.')
        if not non_interactive:
            while True:
                try:
                    done_in = input(
                        f'{C_BOLD}[c] Copy Reference Card | [l] Copy Full Log | [a] Copy Card + Log | [Enter] Finish & exit: {C_RESET}'
                    ).strip().lower()
                except (KeyboardInterrupt, EOFError):
                    print(f'\n{C_GREEN}[OK]{C_RESET} Installation is already complete and active — safe exit.')
                    break
                if done_in in ('c', 'copy'):
                    dest = web_ui._copy_to_clipboard(card['text'])
                    _ok(f'Reference Card sent to {dest}.')
                    continue
                if done_in in ('l', 'log'):
                    dest = web_ui._copy_to_clipboard('\n'.join(captured_logs))
                    _ok(f'Full Installation Log sent to {dest}.')
                    continue
                if done_in in ('a', 'all'):
                    combined = card['text'] + '\n\n================ FULL INSTALLATION LOG ================\n' + '\n'.join(captured_logs) + '\n'
                    dest = web_ui._copy_to_clipboard(combined)
                    _ok(f'Reference Card + Full Installation Log sent to {dest}.')
                    continue
                break
        return 0

    except KeyboardInterrupt:
        st = journal.load()
        if st.status == 'COMMITTED_COMPLETE':
            print(f'\n{C_GREEN}[OK]{C_RESET} Installation is already complete and active — safe exit.')
            return 0
        _warn('Interrupted safely before completion. No corrupted partial files were committed.')
        print('Re-run the installer (`./install.sh` or the curl one-liner) at any time to automatically detect and repair/resume.\n')
        return 130
    except Exception as exc:
        _err(f'Installation stopped with error: {exc}')
        print('Re-run the installer (`./install.sh --mode repair` or the curl one-liner) after fixing the issue to resume cleanly.\n')
        return 1
