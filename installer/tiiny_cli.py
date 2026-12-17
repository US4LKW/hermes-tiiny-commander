"""Official Tiiny CLI lifecycle, device discovery, manual IP fallback, auth, and live model inventory.

Strict security & policy invariants:
  - Uses ONLY the official Tiiny CLI installation script (`https://tiiny-cli.tiiny.cloud/install-linux.sh`).
  - Never touches Tiiny firmware and never opens SSH connections to Tiiny.
  - Credentials exist ONLY in process memory for `tiiny login` (never argv, never disk, never logs).
  - Reuses existing verified READY profiles automatically without prompting for login again.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable
import urllib.error
import urllib.request

from . import docker_mgr
from .net_utils import is_valid_ipv4

OFFICIAL_TIINY_CLI_INSTALL_CMD = 'curl -fsSL "https://tiiny-cli.tiiny.cloud/install-linux.sh" | bash'

LogFn = Callable[[str], None]


def find_tiiny_binary() -> str | None:
    """Locate the official `tiiny` CLI binary across PATH and standard install directories."""
    found = shutil.which('tiiny')
    if found:
        return found
    home = Path.home()
    candidates = [
        home / '.local/tiiny/bin/tiiny',
        home / '.local/bin/tiiny',
        home / '.tiiny/bin/tiiny',
        Path('/usr/local/bin/tiiny'),
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def _run_cmd(
    argv: list[str],
    *,
    timeout_s: float = 60.0,
    input_text: str | None = None,
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    env = dict(os.environ)
    home = str(Path.home())
    extra_bins = f'{home}/.local/tiiny/bin:{home}/.local/bin:{home}/.tiiny/bin:/usr/local/bin'
    env['PATH'] = extra_bins + ':' + env.get('PATH', '')
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(
        argv,
        input=input_text,
        stdin=subprocess.DEVNULL if input_text is None else None,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        env=env,
    )
    return p.returncode, p.stdout or '', p.stderr or ''


def get_tiiny_version(binary: str) -> str | None:
    """Read official Tiiny CLI version using `tiiny cli version` (never hardware `upgrade`)."""
    try:
        rc, out, err = _run_cmd([binary, 'cli', 'version'], timeout_s=15.0)
        text = (out + ' ' + err).strip()
        m = re.search(r'v?(\d+\.\d+\.\d+[A-Za-z0-9._-]*)', text)
        if rc == 0 and m:
            return m.group(1)
    except Exception:
        pass
    return None


def _has_unwritable_legacy_usr_local_tiiny() -> bool:
    """Detect legacy `/usr/local/bin/*tiiny*` files that cause official install-linux.sh to invoke `sudo rm`."""
    ulb = Path('/usr/local/bin')
    if not ulb.is_dir() or os.access(ulb, os.W_OK):
        return False
    try:
        return any('tiiny' in p.name.lower() for p in ulb.iterdir())
    except OSError:
        return False


def install_official_tiiny_cli(log: LogFn) -> str:
    """Install official Tiiny CLI using the vendor's official Linux install script."""
    log(f'Installing official Tiiny CLI via: {OFFICIAL_TIINY_CLI_INSTALL_CMD}')
    docker_mgr.TTY_SUDO_ACTIVE.set()
    try:
        if _has_unwritable_legacy_usr_local_tiiny() and os.path.exists('/dev/tty'):
            log('Legacy /usr/local/bin/*tiiny* detected — attaching official installer to launching terminal in case `sudo` is requested.')
            with open('/dev/tty', 'rb', buffering=0) as tty_in, open('/dev/tty', 'wb', buffering=0) as tty_out:
                tty_out.write(b'\n=== Official Tiiny CLI Installer (may ask for sudo to clean legacy /usr/local/bin/tiiny) ===\n')
                tty_out.flush()
                proc = subprocess.run(
                    ['/bin/bash', '-c', OFFICIAL_TIINY_CLI_INSTALL_CMD],
                    stdin=tty_in,
                    stdout=tty_out,
                    stderr=tty_out,
                    timeout=300.0,
                )
            rc, out, err = proc.returncode, '', ''
        else:
            rc, out, err = _run_cmd(['/bin/bash', '-c', OFFICIAL_TIINY_CLI_INSTALL_CMD], timeout_s=300.0)
    finally:
        docker_mgr.TTY_SUDO_ACTIVE.clear()
    for line in (out + '\n' + err).splitlines():
        if line.strip():
            log(f'  [tiiny-install] {line.strip()}')
    if rc != 0:
        raise RuntimeError(f'Official Tiiny CLI installer exited with code {rc}.')
    binary = find_tiiny_binary()
    if not binary:
        raise RuntimeError('Tiiny CLI installation finished, but `tiiny` binary was not found in ~/.local/tiiny/bin or PATH.')
    ver = get_tiiny_version(binary) or 'unknown'
    log(f'Official Tiiny CLI installed: {binary} (version {ver})')
    return binary


def upgrade_tiiny_cli_if_available(binary: str, log: LogFn) -> dict[str, Any]:
    """Check official Tiiny CLI version and upgrade CLI ONLY via `tiiny cli check` / `tiiny cli upgrade`.

    CRITICAL SAFETY INVARIANT: Never calls `tiiny upgrade` (which is device firmware upgrade!).
    """
    before = get_tiiny_version(binary)
    log(f'Checking official Tiiny CLI updates (current version: {before or "unknown"})...')
    try:
        rc, out, err = _run_cmd([binary, 'cli', 'check'], timeout_s=45.0)
        combined = (out + '\n' + err).strip()
        if combined:
            for line in combined.splitlines()[:6]:
                log(f'  [tiiny cli check] {line}')
        if rc == 0 and 'up to date' in combined.lower():
            return {'before': before, 'after': before, 'upgraded': False, 'status': 'up_to_date'}
        if rc == 0 and ('available' in combined.lower() or 'new version' in combined.lower()):
            log('Newer official Tiiny CLI version detected; running `tiiny cli upgrade`...')
            urc, uout, uerr = _run_cmd([binary, 'cli', 'upgrade'], timeout_s=180.0)
            for line in (uout + '\n' + uerr).splitlines()[:10]:
                if line.strip():
                    log(f'  [tiiny cli upgrade] {line}')
            after = get_tiiny_version(binary)
            return {'before': before, 'after': after, 'upgraded': urc == 0 and after != before, 'status': 'upgraded' if urc == 0 else 'upgrade_failed'}
    except Exception as exc:
        log(f'  [tiiny cli check] skipped ({exc})')
    return {'before': before, 'after': before, 'upgraded': False, 'status': 'checked'}


def get_tiiny_status(binary: str) -> dict[str, Any]:
    """Inspect `tiiny status` and `tiiny auth info` (read-only) to determine connected/activated/authenticated/READY."""
    try:
        rc, out, err = _run_cmd([binary, 'status'], timeout_s=20.0)
    except Exception as exc:
        return {
            'ready': False,
            'connected': False,
            'activated': None,
            'authenticated': False,
            'device_ip': None,
            'username': None,
            'raw': str(exc),
        }

    combined = (out + '\n' + err).strip()
    low = combined.lower()
    ip_match = re.search(r'\b(\d{1,3}(?:\.\d{1,3}){3})\b', combined)
    device_ip = ip_match.group(1) if ip_match and is_valid_ipv4(ip_match.group(1)) else None

    connected = bool(
        re.search(r'connected\s*:\s*true', combined, re.I)
        or (rc == 0 and device_ip is not None and 'not connected' not in low and 'no device' not in low)
    )
    if re.search(r'activated\s*:\s*true', combined, re.I):
        activated: bool | None = True
    elif re.search(r'activated\s*:\s*false|not\s+activated|unactivated', combined, re.I):
        activated = False
    else:
        activated = None

    # Query `tiiny auth info` to detect signed-in username cleanly
    username: str | None = None
    authenticated = False
    try:
        arc, aout, aerr = _run_cmd([binary, 'auth', 'info'], timeout_s=15.0)
        atxt = (aout + '\n' + aerr).strip()
        um = re.search(r'(?:username|user|account)\s*[:=]\s*([^\s]+)', atxt, re.I)
        if arc == 0 and um:
            username = um.group(1).strip()
            authenticated = True
    except Exception:
        pass

    if not username:
        um2 = re.search(r'(?:user(?:name)?|account|logged in as)\s*[:=]\s*([A-Za-z0-9._@+-]+)', combined, re.I)
        if um2:
            username = um2.group(1).strip()

    if activated is False:
        ready = False
    else:
        ready = bool(
            rc == 0
            and (
                (connected and (activated is True or authenticated))
                or 'ready' in low
                or (authenticated and connected)
            )
        )
    authenticated = authenticated or ready

    return {
        'ready': ready,
        'connected': connected or ready,
        'activated': activated,
        'authenticated': authenticated,
        'device_ip': device_ip,
        'username': username,
        'raw': combined,
    }


def scan_tiiny_devices(binary: str, log: LogFn) -> list[dict[str, str]]:
    """Run `tiiny scan` and parse discovered Tiiny Pocket Lab devices on the LAN."""
    log('Scanning local network for Tiiny Pocket Lab devices (`tiiny scan`)...')
    try:
        rc, out, err = _run_cmd([binary, 'scan'], timeout_s=30.0)
    except Exception as exc:
        log(f'  [tiiny scan] failed: {exc}')
        return []
    combined = (out + '\n' + err).strip()
    devices: list[dict[str, str]] = []
    seen_ips: set[str] = set()
    for line in combined.splitlines():
        ip_m = re.search(r'\b(\d{1,3}(?:\.\d{1,3}){3})\b', line)
        if ip_m and is_valid_ipv4(ip_m.group(1)):
            ip = ip_m.group(1)
            if ip not in seen_ips:
                seen_ips.add(ip)
                devices.append({'ip': ip, 'label': line.strip()})
    log(f'  Discovered {len(devices)} device(s).')
    return devices


def connect_tiiny_device(binary: str, target_ip: str, log: LogFn) -> tuple[bool, str]:
    """Connect Tiiny CLI directly to a specific IP address (never loops scan)."""
    ip = target_ip.strip()
    if not is_valid_ipv4(ip):
        return False, f'Invalid IPv4 address: {ip!r}'
    log(f'Connecting Tiiny CLI to device IP {ip} (`tiiny connect {ip}`)...')
    try:
        rc, out, err = _run_cmd([binary, 'connect', ip], timeout_s=30.0)
    except Exception as exc:
        return False, f'Connection error: {exc}'
    combined = (out + '\n' + err).strip()
    if rc == 0:
        log(f'  Connected to {ip}.')
        return True, combined or f'Connected to {ip}'
    return False, combined or f'tiiny connect {ip} exited with code {rc}'


def login_tiiny_in_tty(binary: str, log: LogFn) -> tuple[bool, str, dict[str, Any]]:
    """Run real interactive `tiiny login` directly on `/dev/tty` (NEVER transmits password over HTTP or pipes).

    Checks device activation before and after login; if `Activated: False`, aborts cleanly with `DEVICE_NOT_ACTIVATED`.
    """
    pre_st = get_tiiny_status(binary)
    if pre_st.get('activated') is False:
        return False, 'DEVICE_NOT_ACTIVATED', pre_st

    if not os.path.exists('/dev/tty'):
        return False, 'No interactive /dev/tty is attached. Please run `tiiny login` manually in your terminal and re-run the installer.', pre_st

    docker_mgr.TTY_SUDO_ACTIVE.set()
    try:
        try:
            with open('/dev/tty', 'w', encoding='utf-8') as tty_out:
                tty_out.write('\n====================================================================\n')
                tty_out.write('  TERMINAL ACTION REQUIRED: Sign in to TiinyOS (`tiiny login`)\n')
                tty_out.write('  Enter the EXACT username and password you use in TiinyOS below.\n')
                tty_out.write('  (Credentials stay in your terminal and are NEVER sent to browser.)\n')
                tty_out.write('====================================================================\n')
                tty_out.flush()
        except OSError:
            print('\n=== TERMINAL ACTION REQUIRED: Sign in to TiinyOS (`tiiny login`) ===\n', flush=True)

        log('Waiting for interactive `tiiny login` in the launching terminal...')
        env = dict(os.environ)
        home = str(Path.home())
        env['PATH'] = f'{home}/.local/tiiny/bin:{home}/.local/bin:{home}/.tiiny/bin:/usr/local/bin:' + env.get('PATH', '')
        with open('/dev/tty', 'rb', buffering=0) as tty_in, open('/dev/tty', 'wb', buffering=0) as tty_out:
            proc = subprocess.run([binary, 'login'], stdin=tty_in, stdout=tty_out, stderr=tty_out, env=env)
        rc = proc.returncode
    finally:
        docker_mgr.TTY_SUDO_ACTIVE.clear()

    st = get_tiiny_status(binary)
    if st.get('activated') is False:
        return False, 'DEVICE_NOT_ACTIVATED', st
    if rc == 0 and st.get('ready'):
        log('  TiinyOS authentication verified: READY.')
        return True, 'Authenticated and READY', st
    if rc == 0 and st.get('authenticated'):
        log('  TiinyOS login accepted.')
        return True, 'Authenticated', st
    return False, f'`tiiny login` did not complete authentication (exit code {rc}). Check your TiinyOS username/password and device activation.', st


def fetch_tiiny_api_key(binary: str | None) -> str | None:
    """Read API key from existing ~/.hermes/.env or `tiiny auth key` (never logged)."""
    env_file = Path.home() / '.hermes/.env'
    if env_file.is_file():
        for line in env_file.read_text(encoding='utf-8').splitlines():
            if line.startswith('TIINY_API_KEY='):
                val = line.split('=', 1)[1].strip().strip('\'"')
                if val:
                    return val
    if binary:
        try:
            rc, out, _ = _run_cmd([binary, 'auth', 'key'], timeout_s=15.0)
            if rc == 0:
                for line in out.splitlines():
                    m = re.search(r'(?:api\s+credentials|api\s+key|key)\s*[:=]\s*([A-Za-z0-9._-]{16,})', line, re.I)
                    if m:
                        return m.group(1).strip()
                for line in out.splitlines():
                    tok = line.strip()
                    if tok and len(tok) >= 16 and ' ' not in tok and not tok.startswith('http'):
                        return tok
        except Exception:
            pass
    return None


def fetch_device_models(
    *,
    device_ip: str | None = None,
    api_key: str | None = None,
    gateway_url: str = 'http://127.0.0.1:8767',
) -> dict[str, Any]:
    """Fetch currently downloaded models on the Tiiny device for Stage 2.5 preview.

    Tries local healthy Tiiny Gateway first (if already running), then direct device API
    (`http://<device_ip>/api/v1/models` and `http://tiinyhost.local/api/v1/models`).
    """
    candidates: list[tuple[str, str]] = []
    # Prefer direct device endpoint or local gateway
    if device_ip and is_valid_ipv4(device_ip):
        candidates.append((f'http://{device_ip}', '/api/v1/models'))
    candidates.append((gateway_url.rstrip('/'), '/catalog'))
    candidates.append(('http://tiinyhost.local', '/api/v1/models'))

    headers = {'Accept': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    # Also read local gateway client key if present for /catalog
    client_key = None
    for kf in (Path.home() / '.hermes/tiiny-context-client-v87.key', Path.home() / '.hermes/tiiny-gateway-client.key'):
        if kf.is_file():
            try:
                client_key = kf.read_text(encoding='utf-8').strip()
                break
            except OSError:
                pass

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err = ''
    for base, path in candidates:
        hdrs = dict(headers)
        if path == '/catalog' and client_key:
            hdrs['Authorization'] = f'Bearer {client_key}'
        try:
            req = urllib.request.Request(base + path, headers=hdrs, method='GET')
            with opener.open(req, timeout=8.0) as resp:
                data = json.loads(resp.read(4 * 1024 * 1024).decode('utf-8'))
            return _normalize_preview_models(data, source=base + path)
        except Exception as exc:
            last_err = f'{base}{path}: {type(exc).__name__}'
            continue
    return {
        'ok': False,
        'source': None,
        'error': last_err or 'Unable to query Tiiny models endpoint.',
        'chat_models': [],
        'image_models': [],
        'enhancer_models': [],
        'other_models': [],
        'total_count': 0,
    }


def _normalize_preview_models(data: Any, *, source: str) -> dict[str, Any]:
    chat: list[dict[str, Any]] = []
    image: list[dict[str, Any]] = []
    enhancer: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []

    npu_map: dict[str, float] = {}
    if isinstance(data, dict):
        for lk in ('installed', 'models', 'data'):
            if isinstance(data.get(lk), list):
                for r in data[lk]:
                    if isinstance(r, dict):
                        mid = r.get('model_id') or r.get('id')
                        if isinstance(mid, str) and isinstance(r.get('npu_usage'), (int, float)):
                            npu_map[mid] = float(r['npu_usage'])

    rows: list[dict[str, Any]] = []
    if isinstance(data, dict) and isinstance((data.get('tiiny_capabilities') or {}).get('models'), dict):
        for mid, cap in data['tiiny_capabilities']['models'].items():
            if isinstance(cap, dict) and cap.get('installed_ready') is True:
                rows.append({
                    'model_id': mid,
                    'status': cap.get('status') or ('running' if cap.get('resident') else 'downloaded'),
                    'resident': bool(cap.get('resident')),
                    'routes': list(cap.get('routes') or []),
                    'npu_usage': npu_map.get(mid) or cap.get('npu_usage'),
                })
    else:
        raw_list = data if isinstance(data, list) else (data.get('models') or data.get('data') or []) if isinstance(data, dict) else []
        for r in raw_list:
            if not isinstance(r, dict):
                continue
            mid = r.get('model_id') or r.get('id')
            if not isinstance(mid, str) or not mid:
                continue
            st = str(r.get('status') or 'downloaded').lower()
            if st not in ('downloaded', 'running', 'loaded', 'ready'):
                continue
            mtype = str(r.get('type') or r.get('model_type') or '').lower()
            caps = {str(c).lower() for c in (r.get('capabilities') or []) if isinstance(c, str)}
            out_mod = str(r.get('output') or '').lower()
            low = mid.lower()
            routes = list(r.get('routes') or [])
            if not routes:
                if 'pe-t2i' in low or 'pe-i2i' in low or 'enhancer' in mtype:
                    routes = ['prompt_enhance']
                elif (
                    any(c in caps for c in ('3d', 'video', 'music', 'audio', 'embedding'))
                    or any(t in mtype for t in ('video', '3d', 'music', 'asr', 'embedding'))
                    or any(tok in low for tok in ('embedding', 'asr', 'trellis', 'hunyuan3d', 'pixal3d', 'acestep', 'songgeneration', 'foundation-1'))
                ):
                    routes = []
                elif (
                    'image' in caps
                    or 'text-to-image' in mtype
                    or mtype in ('image', 'image_generation', 't2i', 'i2i')
                    or out_mod == 'image'
                    or any(tok in low for tok in ('hidream', 'qwen-image', 'z-image', 'flux'))
                ):
                    routes = ['image_generate']
                else:
                    routes = ['text', 'tool_use']
            rows.append({
                'model_id': mid,
                'status': st,
                'resident': bool(r.get('resident') or st == 'running'),
                'routes': routes,
                'npu_usage': float(r['npu_usage']) if isinstance(r.get('npu_usage'), (int, float)) else None,
            })

    for entry in sorted(rows, key=lambda x: x['model_id']):
        low = entry['model_id'].lower()
        entry['auto_optimization'] = 'Anti-loop profile (auto-applied)' if 'qwen4' in low else None
        routes = entry['routes']
        if 'text' in routes:
            chat.append(entry)
        elif 'image_generate' in routes:
            image.append(entry)
        elif 'prompt_enhance' in routes:
            enhancer.append(entry)
        else:
            other.append(entry)

    return {
        'ok': True,
        'source': source,
        'chat_models': chat,
        'image_models': image,
        'enhancer_models': enhancer,
        'other_models': other,
        'total_count': len(rows),
    }
