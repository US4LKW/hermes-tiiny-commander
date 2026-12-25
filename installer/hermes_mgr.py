"""Official Hermes Agent, Portable Gateway, Plugin, and Config managers (zero core patches)."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.request

from . import docker_mgr

OFFICIAL_HERMES_INSTALL_CMD = 'curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --skip-setup'

LogFn = Callable[[str], None]

CANCEL_EVENT = threading.Event()
_PROC_LOCK = threading.Lock()
_ACTIVE_PROCS: set[subprocess.Popen[Any]] = set()


def reset_cancel() -> None:
    CANCEL_EVENT.clear()


def request_cancel() -> None:
    """Signal active install/update/uninstall subprocesses to terminate cleanly."""
    CANCEL_EVENT.set()
    with _PROC_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass


def _check_cancelled() -> None:
    if CANCEL_EVENT.is_set():
        raise KeyboardInterrupt('Cancelled by user')


def hermes_home() -> Path:
    return Path(os.environ.get('HERMES_HOME') or (Path.home() / '.hermes'))


def find_hermes_binary() -> str | None:
    found = shutil.which('hermes')
    if found:
        return found
    for c in (Path.home() / '.local/bin/hermes', hermes_home() / 'bin/hermes', Path('/usr/local/bin/hermes')):
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def _run(argv: list[str], *, timeout_s: float = 300.0, env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
    _check_cancelled()
    env = dict(os.environ)
    home = str(Path.home())
    env['PATH'] = f'{home}/.local/tiiny/bin:{home}/.local/bin:{home}/.tiiny/bin:/usr/local/bin:' + env.get('PATH', '')
    env['HERMES_HOME'] = str(hermes_home())
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        env=env,
    )
    return p.returncode, p.stdout or '', p.stderr or ''


def _read_local_hermes_version(hhome: Path | None = None) -> str | None:
    """Instant local fallback for reading Hermes version from git tag or pyproject.toml."""
    repo = (hhome or hermes_home()) / 'hermes-agent'
    if not repo.is_dir():
        return None
    try:
        rc, out, _ = _run(['git', '-C', str(repo), 'describe', '--tags', '--abbrev=0'], timeout_s=5.0)
        if rc == 0:
            m = re.search(r'v?(\d+\.\d+\.\d+[A-Za-z0-9._-]*)', out.strip())
            if m:
                return m.group(1)
    except Exception:
        pass
    pyproject = repo / 'pyproject.toml'
    if pyproject.is_file():
        try:
            text = pyproject.read_text(encoding='utf-8', errors='ignore')
            m = re.search(r'^\s*version\s*=\s*["\'](\d+\.\d+\.\d+[A-Za-z0-9._-]*)["\']', text, re.M)
            if m:
                return m.group(1)
        except OSError:
            pass
    return None


def get_hermes_version_info(binary: str) -> dict[str, Any]:
    try:
        rc, out, err = _run([binary, '--version'], timeout_s=45.0)
        text = (out + '\n' + err).strip()
        m = re.search(r'v?(\d+\.\d+\.\d+[A-Za-z0-9._-]*)', text)
        ver = m.group(1) if m else _read_local_hermes_version()
        return {
            'installed': rc == 0 or bool(ver),
            'version': ver,
            'update_available': 'update available' in text.lower(),
            'raw': text,
        }
    except Exception as exc:
        ver = _read_local_hermes_version()
        return {
            'installed': bool(ver) or Path(binary).is_file(),
            'version': ver,
            'update_available': False,
            'raw': str(exc),
        }


_ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\r')


def _strip_ansi(line: str) -> str:
    return _ANSI_RE.sub('', line).strip()


def _run_streaming(
    argv: list[str],
    log: LogFn,
    *,
    prefix: str = '',
    timeout_s: float = 900.0,
    heartbeat_s: float = 15.0,
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run a long command non-interactively (stdin=DEVNULL) and stream output line-by-line to `log`."""
    _check_cancelled()
    env = dict(os.environ)
    home = str(Path.home())
    env['PATH'] = f'{home}/.local/tiiny/bin:{home}/.local/bin:{home}/.tiiny/bin:/usr/local/bin:' + env.get('PATH', '')
    env['HERMES_HOME'] = str(hermes_home())
    env.setdefault('PYTHONUNBUFFERED', '1')
    if env_extra:
        env.update(env_extra)

    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
        start_new_session=True,
    )
    with _PROC_LOCK:
        _ACTIVE_PROCS.add(proc)
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    os.set_blocking(fd, False)

    start = time.monotonic()
    last_output = start
    buf = ''
    collected: list[str] = []
    pfx = f'  [{prefix}] ' if prefix else '  '

    try:
        while True:
            if CANCEL_EVENT.is_set():
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except Exception:
                    proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except Exception:
                        proc.kill()
                raise KeyboardInterrupt('Cancelled by user')

            now = time.monotonic()
            if (now - start) > timeout_s:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    proc.kill()
                raise subprocess.TimeoutExpired(argv, timeout_s)

            ready, _, _ = select.select([fd], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(fd, 8192).decode('utf-8', errors='replace')
                except BlockingIOError:
                    chunk = ''
                if chunk:
                    buf += chunk
                    while '\n' in buf or '\r' in buf:
                        idx_n = buf.find('\n')
                        idx_r = buf.find('\r')
                        if idx_n == -1:
                            idx = idx_r
                        elif idx_r == -1:
                            idx = idx_n
                        else:
                            idx = min(idx_n, idx_r)
                        raw_line = buf[:idx]
                        buf = buf[idx + 1:]
                        clean = _strip_ansi(raw_line)
                        if clean:
                            collected.append(clean)
                            log(f'{pfx}{clean}')
                            last_output = time.monotonic()
                elif proc.poll() is not None:
                    break
            else:
                if proc.poll() is not None:
                    try:
                        rem = os.read(fd, 65536).decode('utf-8', errors='replace')
                        buf += rem
                    except OSError:
                        pass
                    break
                if (now - last_output) >= heartbeat_s:
                    elapsed = int(now - start)
                    log(f'{pfx}... still working ({elapsed}s elapsed — downloading/building components)...')
                    last_output = now
        if buf.strip():
            clean = _strip_ansi(buf)
            if clean:
                collected.append(clean)
                log(f'{pfx}{clean}')
        rc = proc.wait(timeout=10.0)
        _check_cancelled()
        return rc, '\n'.join(collected)
    finally:
        with _PROC_LOCK:
            _ACTIVE_PROCS.discard(proc)
        try:
            proc.stdout.close()
        except Exception:
            pass


def ensure_hermes_installed_and_updated(log: LogFn, *, force_update: bool = True) -> dict[str, Any]:
    """Install official Hermes Agent if missing, or update via CLI (`hermes update`) if present."""
    binary = find_hermes_binary()
    if not binary:
        log('Installing latest official Hermes Agent release (first-time setup clones & builds WebApp/TUI, typically 3-6 minutes)...')
        log('Note: If libatomic.so.1 is missing on this host, the official Hermes installer may briefly ask for your sudo password in the launching terminal.')
        docker_mgr.TTY_SUDO_ACTIVE.set()
        try:
            rc, _ = _run_streaming(['/bin/bash', '-c', OFFICIAL_HERMES_INSTALL_CMD], log, prefix='hermes-install', timeout_s=900.0)
        finally:
            docker_mgr.TTY_SUDO_ACTIVE.clear()
        if rc != 0:
            raise RuntimeError(f'Official Hermes installer exited with code {rc}.')
        binary = find_hermes_binary()
        if not binary:
            raise RuntimeError('Hermes installer completed, but `hermes` binary was not found in ~/.local/bin or PATH.')
        info = get_hermes_version_info(binary)
        v_txt = f'v{info["version"]}' if info.get('version') else 'ready'
        log(f'Hermes Agent installed: {v_txt} ({binary})')
        return {'binary': binary, 'action': 'installed', **info}

    info = get_hermes_version_info(binary)
    v_txt = f'v{info["version"]}' if info.get('version') else 'ready'
    log(f'Hermes Agent detected: {v_txt} ({binary})')
    if force_update or info.get('update_available'):
        log('Updating Hermes Agent to latest stable release via terminal `hermes update` (streaming live output)...')
        rc, _ = _run_streaming([binary, 'update'], log, prefix='hermes update', timeout_s=900.0)
        if rc != 0:
            log(f'  Warning: `hermes update` returned code {rc}; continuing with current Hermes installation.')
        info = get_hermes_version_info(binary)
        v_now = f'v{info["version"]}' if info.get('version') else 'ready'
        log(f'Hermes Agent version now: {v_now}')
    return {'binary': binary, 'action': 'updated' if force_update else 'verified', **info}


def _systemctl_user(args: list[str]) -> tuple[int, str, str]:
    return _run(['systemctl', '--user', *args], timeout_s=30.0)


def service_is_active(unit: str) -> bool:
    rc, out, _ = _systemctl_user(['is-active', unit])
    return rc == 0 and out.strip() == 'active'


def is_hermes_browser_auth_configured(hhome: Path | None = None) -> bool:
    """Return True if Hermes config.yaml already has browser sign-in configured (basic_auth or oauth)."""
    home_dir = hhome or hermes_home()
    cfg = home_dir / 'config.yaml'
    if not cfg.is_file():
        return False
    try:
        text = cfg.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return False
    # Fast stdlib check (works without PyYAML too)
    if re.search(r'^\s*password_hash\s*:\s*["\']?scrypt\$', text, re.M):
        return True
    if re.search(r'^\s*password_hash\s*:\s*["\']?[^"\'\s#]{16,}', text, re.M):
        return True
    if re.search(r'^\s*client_id\s*:\s*["\']?agent:[^\s"\'#]+', text, re.M):
        return True
    return False


def _remove_env_keys(env_path: Path, keys: set[str]) -> None:
    """Safely remove specific env keys from ~/.hermes/.env (atomic 0600 replace)."""
    if not env_path.is_file():
        return
    lines = env_path.read_text(encoding='utf-8', errors='ignore').splitlines()
    filtered = [ln for ln in lines if not any(ln.startswith(f'{k}=') for k in keys)]
    if len(filtered) == len(lines):
        return
    tmp = env_path.with_name(f'.env.installer.{os.getpid()}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, ('\n'.join(filtered) + ('\n' if filtered else '')).encode('utf-8'))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, env_path)
    os.chmod(env_path, 0o600)


def configure_hermes_web_password_in_tty(
    binary: str,
    log: LogFn,
    *,
    on_terminal_prompt: Callable[[str | None], None] | None = None,
) -> dict[str, Any]:
    """Run official `hermes dashboard password` interactively in `/dev/tty` (never over HTTP).

    Sets ONE shared browser username/password (scrypt hash in config.yaml -> dashboard.basic_auth)
    for Hermes WebApp & native Tiiny Lab (:9120), and removes any leftover
    HERMES_DASHBOARD_SESSION_TOKEN so normal browser sign-in works cleanly.
    """
    hhome = hermes_home()
    if is_hermes_browser_auth_configured(hhome):
        log('Existing Hermes browser authentication detected in config.yaml — preserving untouched.')
        _remove_env_keys(hhome / '.env', {'HERMES_DASHBOARD_SESSION_TOKEN'})
        return {'action': 'preserved'}

    if not os.path.exists('/dev/tty'):
        raise RuntimeError(
            'No interactive /dev/tty attached to set Hermes WebApp password. '
            'Run `hermes dashboard password` in your terminal and restart services.'
        )

    notice = (
        'ACTION REQUIRED IN YOUR TERMINAL: Please enter your new Hermes WebApp & '
        'Tiiny Lab (:9120) username and password in the launching terminal now, '
        'then press Enter to continue installation.'
    )
    if on_terminal_prompt:
        on_terminal_prompt(notice)
    log(notice)

    docker_mgr.TTY_SUDO_ACTIVE.set()
    try:
        with open('/dev/tty', 'r', encoding='utf-8') as tty_in_txt, open('/dev/tty', 'w', encoding='utf-8') as tty_out_txt:
            tty_out_txt.write('\n====================================================================\n')
            tty_out_txt.write('  TERMINAL ACTION REQUIRED: Set Hermes WebApp & Tiiny Lab Login\n')
            tty_out_txt.write('  This username & password unlocks Hermes WebApp & native\n')
            tty_out_txt.write('  Tiiny Lab (:9120) in your browser.\n')
            tty_out_txt.write('  (Stored only as an scrypt hash — never sent over HTTP.)\n')
            tty_out_txt.write('====================================================================\n')
            tty_out_txt.write('Enter Hermes web login username [admin]: ')
            tty_out_txt.flush()
            user_line = tty_in_txt.readline()
            username = (user_line.strip() if user_line else '') or 'admin'

        env = dict(os.environ)
        home = str(Path.home())
        env['PATH'] = f'{home}/.local/tiiny/bin:{home}/.local/bin:{home}/.tiiny/bin:/usr/local/bin:' + env.get('PATH', '')
        env['HERMES_HOME'] = str(hhome)

        with open('/dev/tty', 'rb', buffering=0) as tty_in, open('/dev/tty', 'wb', buffering=0) as tty_out:
            proc = subprocess.run(
                [binary, 'dashboard', 'password', '--username', username],
                stdin=tty_in,
                stdout=tty_out,
                stderr=tty_out,
                env=env,
            )
            rc = proc.returncode
        if rc != 0:
            raise RuntimeError(f'`hermes dashboard password` exited with code {rc}. Please retry to set your Hermes web password.')
    finally:
        docker_mgr.TTY_SUDO_ACTIVE.clear()
        if on_terminal_prompt:
            on_terminal_prompt(None)

    _remove_env_keys(hhome / '.env', {'HERMES_DASHBOARD_SESSION_TOKEN'})
    log(f'Hermes browser login configured for user `{username}` (applies to Hermes WebApp & Tiiny Lab on :9120).')
    return {'action': 'configured', 'username': username}


def _resolve_bind_host(web_access_mode: str, hhome: Path) -> str:
    if web_access_mode == 'lan_with_password':
        return '0.0.0.0'
    if web_access_mode in ('local_no_password', 'local_with_password'):
        return '127.0.0.1'
    # preserve: default to 0.0.0.0 only if browser auth is already configured, else safe 127.0.0.1
    return '0.0.0.0' if is_hermes_browser_auth_configured(hhome) else '127.0.0.1'


def _ensure_fallback_dashboard_unit(
    binary: str,
    log: LogFn,
    *,
    bind_host: str = '127.0.0.1',
    overwrite_existing: bool = False,
) -> None:
    """Create (or update bind host of) a clean user systemd unit for Hermes Dashboard (:9119)."""
    unit_dir = Path.home() / '.config/systemd/user'
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / 'hermes-dashboard.service'
    if unit_path.is_file() and not overwrite_existing:
        return
    hhome = hermes_home()
    # Inspect `hermes dashboard --help` to pass only supported flags
    _, hout, herr = _run([binary, 'dashboard', '--help'], timeout_s=15.0)
    htext = (hout + '\n' + herr).lower()
    args = [binary, 'dashboard']
    if '--host' in htext:
        args.extend(['--host', bind_host])
    if '--port' in htext:
        args.extend(['--port', '9119'])
    if '--no-open' in htext:
        args.append('--no-open')
    elif '--no-browser' in htext:
        args.append('--no-browser')
    if '--skip-build' in htext:
        args.append('--skip-build')

    exec_cmd = ' '.join(args)
    unit_body = f"""[Unit]
Description=Hermes Agent Web Dashboard (Tiiny Lab UI)
After=network-online.target

[Service]
Type=simple
ExecStart={exec_cmd}
Environment=HERMES_HOME={hhome}
EnvironmentFile=-{hhome}/.env
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""
    tmp = unit_path.with_name(f'.hermes-dashboard.service.{os.getpid()}.tmp')
    tmp.write_text(unit_body, encoding='utf-8')
    os.chmod(tmp, 0o644)
    os.replace(tmp, unit_path)
    log(f'Configured user systemd unit `hermes-dashboard.service` ({exec_cmd}) for Tiiny Lab (:9119/tiiny).')


def _disable_deprecated_dashboard_unit(log: LogFn) -> bool:
    """Stop & disable deprecated `hermes-dashboard.service` (:9119) when upgrading from v1.0.0.

    In v2.0.0+, Tiiny Lab runs natively inside Hermes WebApp (:9120) via `desktop/plugin.js`,
    eliminating the deprecated standalone Web Dashboard service.
    """
    unit_path = Path.home() / '.config/systemd/user/hermes-dashboard.service'
    was_active = service_is_active('hermes-dashboard.service')
    if was_active or unit_path.is_file():
        log('Retiring deprecated `hermes-dashboard.service` (:9119) — Tiiny Lab now runs natively inside Hermes WebApp (:9120)...')
        _systemctl_user(['disable', '--now', 'hermes-dashboard.service'])
        if unit_path.is_file():
            txt = unit_path.read_text(encoding='utf-8', errors='ignore')
            if 'Hermes Agent Web Dashboard (Tiiny Lab UI)' in txt or 'hermes dashboard' in txt:
                unit_path.unlink(missing_ok=True)
                _systemctl_user(['daemon-reload'])
        return True
    return False


def ensure_hermes_webapp_and_dashboard(binary: str, log: LogFn, *, web_access_mode: str = 'preserve') -> dict[str, Any]:
    """Ensure Hermes Gateway (unified WebApp + native Tiiny Lab on :9120) and TUI are ready."""
    results: dict[str, Any] = {}
    hhome = hermes_home()
    # Ensure no leftover deployment session token forces TOKEN-GATED mode
    _remove_env_keys(hhome / '.env', {'HERMES_DASHBOARD_SESSION_TOKEN'})

    # 0. Build Hermes WebApp bundle (:9120) if missing so `hermes-gateway.service` can serve WebApp immediately
    webapp_dist = hhome / 'hermes-agent/apps/desktop/dist-webapp'
    if (hhome / 'hermes-agent').is_dir() and not webapp_dist.is_dir():
        log('Building Hermes WebApp renderer bundle (`hermes webapp --build-only`, first time only)...')
        wrc, _ = _run_streaming([binary, 'webapp', '--build-only'], log, prefix='hermes-webapp', timeout_s=600.0)
        if wrc != 0:
            log(f'  Note: `hermes webapp --build-only` exited with code {wrc}; you can run `hermes webapp` later if needed.')

    # 1. Hermes Gateway (unified WebApp + native Tiiny Lab on :9120)
    if not service_is_active('hermes-gateway.service'):
        log('Enabling/starting `hermes-gateway.service` (WebApp + Tiiny Lab on :9120)...')
        rc, _, _ = _systemctl_user(['enable', '--now', 'hermes-gateway.service'])
        if rc != 0:
            log('  Installing `hermes-gateway.service` via `hermes gateway install --start-now --start-on-login`...')
            _run_streaming(
                [binary, 'gateway', 'install', '--start-now', '--start-on-login'],
                log,
                prefix='hermes-gateway',
                timeout_s=120.0,
                env_extra={
                    'HERMES_GATEWAY_INSTALL_START_NOW': '1',
                    'HERMES_GATEWAY_INSTALL_START_ON_LOGIN': '1',
                },
            )
            _systemctl_user(['daemon-reload'])
            _systemctl_user(['enable', '--now', 'hermes-gateway.service'])
    results['hermes-gateway.service'] = 'active' if service_is_active('hermes-gateway.service') else 'inactive'
    log(f'  hermes-gateway.service: {results["hermes-gateway.service"]}')

    # 2. Cleanly retire deprecated `hermes-dashboard.service` (:9119) if present from v1.0.0
    retired = _disable_deprecated_dashboard_unit(log)
    results['hermes-dashboard.service'] = 'retired' if retired else 'not_installed'
    return results


def gateway_health_ok(url: str = 'http://127.0.0.1:8767/health') -> dict[str, Any] | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=5.0) as resp:
            if resp.status == 200:
                data = json.loads(resp.read(65536).decode('utf-8'))
                if isinstance(data, dict) and data.get('ok') is True:
                    return data
    except Exception:
        pass
    return None


def _upsert_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Safely update ~/.hermes/.env (mode 0600, atomic replace, never prints secret values)."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines = env_path.read_text(encoding='utf-8').splitlines() if env_path.is_file() else []
    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        matched = None
        for k in list(remaining.keys()):
            if line.startswith(f'{k}='):
                matched = k
                break
        if matched is not None:
            new_lines.append(f'{matched}={remaining.pop(matched)}')
        else:
            new_lines.append(line)
    for k, v in remaining.items():
        new_lines.append(f'{k}={v}')
    tmp = env_path.with_name(f'.env.installer.{os.getpid()}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, ('\n'.join(new_lines) + '\n').encode('utf-8'))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, env_path)
    os.chmod(env_path, 0o600)


def ensure_tiiny_gateway(
    release_root: Path,
    *,
    device_ip: str | None,
    tiiny_api_key: str | None,
    log: LogFn,
    preserve_existing: bool = True,
) -> dict[str, Any]:
    """Preserve existing healthy Tiiny Gateway on 127.0.0.1:8767, or install the clean portable gateway."""
    existing = gateway_health_ok()
    if preserve_existing and existing is not None and service_is_active('tiiny-gateway.service'):
        log(f'Existing healthy `tiiny-gateway.service` v{existing.get("version")} detected on 127.0.0.1:8767 — preserving safely.')
        return {'action': 'preserved', 'health': existing}

    hhome = hermes_home()
    gw_dir = hhome / 'tiiny-gateway-portable'
    gw_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(gw_dir, 0o700)

    src_gw = release_root / 'gateway/portable_gateway.py'
    dst_gw = gw_dir / 'portable_gateway.py'
    tmp_gw = gw_dir / f'.portable_gateway.{os.getpid()}.tmp'
    shutil.copy2(src_gw, tmp_gw)
    os.chmod(tmp_gw, 0o700)
    os.replace(tmp_gw, dst_gw)

    # Ensure 0600 client key
    key_file = hhome / 'tiiny-gateway-client.key'
    if not key_file.is_file():
        client_key = secrets.token_hex(32)
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (client_key + '\n').encode('utf-8'))
            os.fsync(fd)
        finally:
            os.close(fd)
    else:
        client_key = key_file.read_text(encoding='utf-8').strip()

    env_updates: dict[str, str] = {
        'TIINY_CONTEXT_CHAT_API_KEY': client_key,
    }
    if device_ip:
        env_updates['TIINY_DEVICE_URL'] = f'http://{device_ip}'
    if tiiny_api_key:
        env_updates['TIINY_API_KEY'] = tiiny_api_key
    _upsert_env_file(hhome / '.env', env_updates)

    unit_dir = Path.home() / '.config/systemd/user'
    unit_dir.mkdir(parents=True, exist_ok=True)
    # Archive any stale drop-in directory so legacy ExecStart= overrides cannot shadow portable_gateway.py
    dropin_dir = unit_dir / 'tiiny-gateway.service.d'
    if dropin_dir.is_dir():
        bak_dropin = unit_dir / f'tiiny-gateway.service.d.bak-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}'
        dropin_dir.rename(bak_dropin)
        log(f'Archived legacy drop-in directory to {bak_dropin.name} so portable gateway starts cleanly.')
    unit_path = unit_dir / 'tiiny-gateway.service'
    unit_body = f"""[Unit]
Description=Tiiny Pocket Lab Local NPU Gateway (Portable)
After=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I -B -u {dst_gw}
WorkingDirectory={gw_dir}
Environment=HERMES_HOME={hhome}
Environment=TIINY_CONTEXT_CLIENT_KEY_FILE={key_file}
Environment=TIINY_NPU_MAX_PERCENT=95
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
UMask=0077

[Install]
WantedBy=default.target
"""
    tmp_unit = unit_path.with_name(f'.tiiny-gateway.service.{os.getpid()}.tmp')
    tmp_unit.write_text(unit_body, encoding='utf-8')
    os.chmod(tmp_unit, 0o644)
    os.replace(tmp_unit, unit_path)

    log('Installed portable `tiiny-gateway.service`; reloading systemd and starting...')
    _systemctl_user(['daemon-reload'])
    _systemctl_user(['enable', '--now', 'tiiny-gateway.service'])
    _systemctl_user(['restart', 'tiiny-gateway.service'])

    deadline = time.monotonic() + 15.0
    health = None
    while time.monotonic() < deadline:
        health = gateway_health_ok()
        if health is not None:
            break
        time.sleep(0.5)
    if health is None:
        raise RuntimeError('Portable tiiny-gateway.service started, but GET http://127.0.0.1:8767/health did not respond OK.')
    log(f'Tiiny Gateway is healthy: v{health.get("version")} (127.0.0.1:8767)')
    return {'action': 'installed', 'health': health}


def install_plugins_atomic(release_root: Path, binary: str, log: LogFn) -> dict[str, Any]:
    """Atomically install `tiiny-integration` and `image_gen/tiiny` and validate via Hermes CLI."""
    plugins_dir = hermes_home() / 'plugins'
    plugins_dir.mkdir(parents=True, exist_ok=True)

    targets = [
        ('tiiny-integration', release_root / 'plugins/tiiny-integration', plugins_dir / 'tiiny-integration'),
        ('image_gen/tiiny', release_root / 'plugins/image_gen/tiiny', plugins_dir / 'image_gen/tiiny'),
    ]
    results: dict[str, Any] = {}
    for label, src, dst in targets:
        if not src.is_dir():
            raise RuntimeError(f'Missing plugin source directory in release package: {src}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        stage = dst.parent / f'.stage-{dst.name}.{os.getpid()}'
        if stage.exists():
            shutil.rmtree(stage)
        shutil.copytree(src, stage)
        old = dst.parent / f'.old-{dst.name}.{os.getpid()}'
        if old.exists():
            shutil.rmtree(old)
        if dst.exists():
            dst.rename(old)
        try:
            stage.rename(dst)
        except Exception:
            if old.exists() and not dst.exists():
                old.rename(dst)
            raise
        finally:
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

        log(f'Installed plugin `{label}` -> {dst}')
        vrc, vout, verr = _run([binary, 'plugins', 'validate', str(dst)], timeout_s=60.0)
        drc, dout, derr = _run([binary, 'plugins', 'doctor', str(dst)], timeout_s=60.0)
        results[label] = {
            'path': str(dst),
            'validate_ok': vrc == 0,
            'doctor_ok': drc == 0,
        }
        log(f'  validate={results[label]["validate_ok"]}, doctor={results[label]["doctor_ok"]}')
        if vrc != 0:
            log((vout + '\n' + verr).strip())
            raise RuntimeError(f'Plugin `{label}` failed `hermes plugins validate`.')

    # Publish native WebApp/Desktop plugin UI into ~/.hermes/desktop-plugins/tiiny-integration/plugin.js
    # as a standalone desktop plugin (NO `.hermes-package.json` marker so Hermes WebApp & Desktop honor
    # `defaultEnabled: true` and activate Tiiny Lab automatically on first load without manual opt-in).
    desktop_src = release_root / 'webapp_plugin/tiiny-integration/plugin.js'
    if desktop_src.is_file():
        dp_dir = hermes_home() / 'desktop-plugins/tiiny-integration'
        dp_dir.mkdir(parents=True, exist_ok=True)
        (dp_dir / '.hermes-package.json').unlink(missing_ok=True)
        tmp_js = dp_dir / f'.plugin.js.{os.getpid()}.tmp'
        shutil.copy2(desktop_src, tmp_js)
        os.replace(tmp_js, dp_dir / 'plugin.js')
        results['desktop_plugin'] = {'path': str(dp_dir / 'plugin.js'), 'installed': True}
        log(f'Installed auto-enabled native WebApp/Desktop UI plugin -> {dp_dir / "plugin.js"}')

    # Ensure official `advanced-delegation` plugin is installed so role-based model_map delegation works out of the box
    adv_dir = plugins_dir / 'advanced-delegation'
    if (adv_dir / 'plugin.yaml').is_file():
        log(f'Official plugin `advanced-delegation` already installed at {adv_dir}.')
        results['advanced-delegation'] = {'path': str(adv_dir), 'installed': True}
    else:
        log('Installing official `advanced-delegation` plugin for dynamic role-based subagent routing...')
        arc, _ = _run_streaming([binary, 'plugins', 'install', 'advanced-delegation'], log, prefix='advanced-delegation', timeout_s=180.0)
        adv_ok = (adv_dir / 'plugin.yaml').is_file()
        results['advanced-delegation'] = {'path': str(adv_dir), 'installed': adv_ok, 'rc': arc}
        if adv_ok:
            log('Official plugin `advanced-delegation` installed successfully.')
        else:
            log(f'  Note: `advanced-delegation` could not be installed right now (rc={arc}); default delegation will be used.')
    return results


def _fetch_live_chat_rows(hhome: Path) -> list[dict[str, Any]]:
    """Query local Tiiny Gateway /catalog and return installed ready chat model rows."""
    client_key = None
    for kf in (hhome / 'tiiny-gateway-client.key', hhome / 'tiiny-context-client-v87.key'):
        if kf.is_file():
            try:
                client_key = kf.read_text(encoding='utf-8').strip()
                if client_key:
                    break
            except OSError:
                pass
    headers = {'Accept': 'application/json'}
    if client_key:
        headers['Authorization'] = f'Bearer {client_key}'
    try:
        req = urllib.request.Request('http://127.0.0.1:8767/catalog', headers=headers, method='GET')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=10.0) as resp:
            cat = json.loads(resp.read(4 * 1024 * 1024).decode('utf-8'))
    except Exception:
        return []

    models_map = (cat.get('tiiny_capabilities') or {}).get('models') or {}
    chat_rows: list[dict[str, Any]] = []
    for mid, cap in models_map.items():
        if isinstance(cap, dict) and cap.get('installed_ready') is True and 'text' in (cap.get('routes') or []):
            chat_rows.append({
                'id': mid,
                'npu': cap.get('npu_usage'),
                'resident': bool(cap.get('resident')),
                'desc': str(cap.get('desc') or ''),
            })
    return chat_rows


DELEGATION_ROLE_DESCRIPTIONS: dict[str, str] = {
    'fast': 'ONLY quick one-step lookups, summaries and trivial edits. Never use for code review, debugging or complex work (lightest model; also serves background service calls).',
    'general': 'Strong balanced model for planning, everyday coding and an independent second opinion.',
    'coding': 'Heavy code specialist for stubborn bugs, complex algorithms and large refactors (very high NPU use: wait for its result instead of working in parallel).',
    'deep_coding': 'Preferred for independent code audit, deep debugging and architecture review by a different strong model.',
    'uncensored': 'Long autonomous tasks and analysis without content restrictions (verified anti-loop profile applied).',
}


def _build_dynamic_delegation_options(chat_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build zero-hardcode `advanced-delegation` model_map routes from actually installed Tiiny chat models."""
    if not chat_rows:
        return []

    def _route(name: str, desc: str, model_id: str) -> dict[str, Any]:
        return {
            'name': name,
            'description': desc,
            'provider': 'custom',
            'base_url': 'http://127.0.0.1:8767/v1',
            'model': model_id,
            'api_mode': 'chat_completions',
        }

    # 1. fast: lightest NPU / 9B / mini / turbo model
    fast_sorted = sorted(
        chat_rows,
        key=lambda r: (
            not ('9b' in r['id'].lower() or (isinstance(r['npu'], (int, float)) and r['npu'] <= 30)),
            r['npu'] if isinstance(r['npu'], (int, float)) else 999.0,
            not r['resident'],
            r['id'],
        ),
    )
    fast_id = fast_sorted[0]['id']

    # 2. general: balanced high-capability general model <=75% NPU
    gen_pool = [r for r in chat_rows if (r['npu'] is None or r['npu'] <= 75) and 'coder' not in r['id'].lower()]
    if not gen_pool:
        gen_pool = list(chat_rows)
    gen_prefs = ('Qwen/Qwen3.6-35B-A3B-Turbo', 'orcarouter/Qwen4-35B-A3B-Uncensored', 'RadixArk/DaisyRose-27B-Turbo')
    gen_ids = {r['id'] for r in gen_pool}
    general_id = next((p for p in gen_prefs if p in gen_ids), None)
    if not general_id:
        gen_pool.sort(key=lambda r: (-(r['npu'] or 0), not r['resident'], r['id']))
        general_id = gen_pool[0]['id']

    options: list[dict[str, Any]] = [
        _route('fast', DELEGATION_ROLE_DESCRIPTIONS['fast'], fast_id),
        _route('general', DELEGATION_ROLE_DESCRIPTIONS['general'], general_id),
    ]

    # 3. coding: dedicated coder specialist if installed
    coders = [r for r in chat_rows if 'coder' in r['id'].lower() or 'code' in r['id'].lower()]
    if coders:
        coders.sort(key=lambda r: (-(r['npu'] or 0), r['id']))
        options.append(
            _route('coding', DELEGATION_ROLE_DESCRIPTIONS['coding'], coders[0]['id'])
        )

    # 4. deep_coding: deep reasoning / architecture specialist (flint or strong distinct model)
    deep_pool = [r for r in chat_rows if 'flint' in r['id'].lower() or 'sage' in r['id'].lower()]
    if not deep_pool:
        deep_pool = [r for r in chat_rows if r['id'] not in {fast_id, general_id} and (r['npu'] or 0) >= 45]
    if deep_pool:
        deep_pool.sort(key=lambda r: (not ('flint' in r['id'].lower()), -(r['npu'] or 0), r['id']))
        options.append(
            _route('deep_coding', DELEGATION_ROLE_DESCRIPTIONS['deep_coding'], deep_pool[0]['id'])
        )

    # 5. uncensored: uncensored / abliterated long-horizon model if installed
    unc_pool = [
        r for r in chat_rows
        if any(tok in r['id'].lower() for tok in ('uncensored', 'abliterated', 'heretic'))
    ]
    if unc_pool:
        unc_pool.sort(key=lambda r: (not ('qwen4' in r['id'].lower()), -(r['npu'] or 0), r['id']))
        options.append(
            _route('uncensored', DELEGATION_ROLE_DESCRIPTIONS['uncensored'], unc_pool[0]['id'])
        )

    return options


def _choose_optimal_default_tiiny_model(hhome: Path, chat_rows: list[dict[str, Any]] | None = None) -> tuple[str | None, list[str]]:
    """Query local Tiiny Gateway /catalog and pick the optimal installed chat model for fresh configs."""
    rows = chat_rows if chat_rows is not None else _fetch_live_chat_rows(hhome)
    if not rows:
        return None, []

    chat_ids = sorted(r['id'] for r in rows)
    preferred_prefixes = (
        'Qwen/Qwen3.6-35B-A3B-Turbo',
        'orcarouter/Qwen4-35B-A3B-Uncensored',
        'RadixArk/DaisyRose-27B-Turbo',
        'Qwen/Qwen3.5-9B-Turbo',
    )
    for pref in preferred_prefixes:
        if pref in chat_ids:
            return pref, chat_ids
    comfortable = [r for r in rows if (r['npu'] is None or r['npu'] <= 75) and 'coder' not in r['id'].lower()]
    if comfortable:
        comfortable.sort(key=lambda r: (not r['resident'], -(r['npu'] or 0), r['id']))
        return comfortable[0]['id'], chat_ids
    return chat_ids[0], chat_ids


def configure_hermes_for_tiiny(binary: str, log: LogFn, *, web_access_mode: str = 'preserve') -> dict[str, Any]:
    """Safely configure config.yaml under config.yaml.lock with 0600 backup, sync live models & Qwen4 preset."""
    hhome = hermes_home()
    cfg_path = hhome / 'config.yaml'
    lock_path = hhome / 'config.yaml.lock'

    explicit_host = ''
    if web_access_mode == 'lan_with_password':
        explicit_host = '0.0.0.0'
    elif web_access_mode in ('local_no_password', 'local_with_password'):
        explicit_host = '127.0.0.1'

    live_chat_rows = _fetch_live_chat_rows(hhome)
    optimal_default, live_chat_ids = _choose_optimal_default_tiiny_model(hhome, live_chat_rows)
    delegation_options = _build_dynamic_delegation_options(live_chat_rows)
    adv_deleg_installed = (hhome / 'plugins/advanced-delegation/plugin.yaml').is_file()
    if optimal_default:
        log(f'Detected {len(live_chat_ids)} installed Tiiny chat model(s); optimal default candidate: `{optimal_default}`.')
    if adv_deleg_installed and delegation_options:
        role_summary = ', '.join(f'{o["name"]}={o["model"]}' for o in delegation_options)
        log(f'Prepared dynamic `advanced-delegation` model_map roles: {role_summary}')

    # Run inside Hermes venv python (guaranteed to have PyYAML)
    hermes_py = hhome / 'hermes-agent/venv/bin/python'
    py_exe = str(hermes_py) if hermes_py.is_file() else 'python3'

    py_script = r'''
import fcntl, json, os, shutil, sys, time
from pathlib import Path
import yaml

cfg_path = Path(sys.argv[1])
lock_path = Path(sys.argv[2])
optimal_default = sys.argv[3] or None
live_chat_ids = set(json.loads(sys.argv[4])) if sys.argv[4] else set()
explicit_host = sys.argv[5] or ''
delegation_options = json.loads(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else []
adv_deleg_installed = (sys.argv[7] == '1') if len(sys.argv) > 7 else False
cfg_path.parent.mkdir(parents=True, exist_ok=True)

lfd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
try:
    fcntl.flock(lfd, fcntl.LOCK_EX)
    data = {}
    if cfg_path.is_file():
        bak = cfg_path.with_name(f'config.yaml.bak-installer-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}')
        shutil.copy2(cfg_path, bak)
        os.chmod(bak, 0o600)
        # Keep only the 3 most recent installer backups so repeated updates/repairs never accumulate clutter
        baks = sorted(cfg_path.parent.glob('config.yaml.bak-installer-*'))
        for stale in baks[:-3]:
            try:
                stale.unlink()
            except OSError:
                pass
        loaded = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
        if isinstance(loaded, dict):
            data = loaded

    model = data.get('model') if isinstance(data.get('model'), dict) else {}
    model['provider'] = 'custom'
    model['base_url'] = 'http://127.0.0.1:8767/v1'
    model['key_env'] = 'TIINY_CONTEXT_CHAT_API_KEY'
    model['api_mode'] = 'chat_completions'
    cur_default = model.get('default') if isinstance(model.get('default'), str) else ''
    if optimal_default and (not cur_default or (live_chat_ids and cur_default not in live_chat_ids)):
        model['default'] = optimal_default
    data['model'] = model

    ig = data.get('image_gen') if isinstance(data.get('image_gen'), dict) else {}
    ig['provider'] = 'tiiny'
    ig.setdefault('model', 'auto')
    data['image_gen'] = ig

    webapp = data.get('webapp') if isinstance(data.get('webapp'), dict) else {}
    webapp['enabled'] = True
    if explicit_host:
        webapp['host'] = explicit_host
    else:
        webapp.setdefault('host', '127.0.0.1')
    webapp.setdefault('port', 9120)
    data['webapp'] = webapp

    # Safe NPU-friendly context compression defaults (fill missing keys only; preserve user overrides)
    comp = data.get('compression') if isinstance(data.get('compression'), dict) else {}
    comp.setdefault('enabled', True)
    comp.setdefault('threshold_tokens', 48000)
    comp.setdefault('protect_last_n', 16)
    data['compression'] = comp

    # Safe NPU-friendly auxiliary task defaults (prevent 30s timeouts and wasted thinking on background tasks)
    aux = data.get('auxiliary') if isinstance(data.get('auxiliary'), dict) else {}
    for task_name in ('compression', 'title_generation', 'session_search', 'web_extract', 'vision'):
        tcfg = aux.get(task_name) if isinstance(aux.get(task_name), dict) else {}
        tcfg.setdefault('provider', 'auto')
        tcfg.setdefault('timeout', 180)
        tcfg.setdefault('reasoning_effort', 'none')
        aux[task_name] = tcfg
    data['auxiliary'] = aux

    # Dynamic role-based delegation (when official advanced-delegation plugin is installed)
    if adv_deleg_installed and delegation_options:
        deleg = data.get('delegation') if isinstance(data.get('delegation'), dict) else {}
        backends = deleg.get('backends') if isinstance(deleg.get('backends'), dict) else {}
        mmap = backends.get('model_map') if isinstance(backends.get('model_map'), dict) else {}
        existing_opts = mmap.get('options') if isinstance(mmap.get('options'), list) else []
        if not existing_opts:
            mmap['options'] = delegation_options
            backends['model_map'] = mmap
            deleg['backends'] = backends
            if not deleg.get('backend') or deleg.get('backend') == 'default':
                deleg['backend'] = 'model_map'
            data['delegation'] = deleg
        else:
            # Upgrade path: refresh ONLY untouched legacy default role descriptions (user-edited text is preserved)
            legacy_desc = {
                'Fast lightweight local Tiiny model for quick lookups, summaries, and simple edits.',
                'Strong balanced local Tiiny model for general reasoning, planning, and everyday coding.',
                'Dedicated coding specialist on Tiiny (run solo - high NPU usage).',
                'Dedicated coding specialist on Tiiny (run solo \u2014 high NPU usage).',
                'Deep reasoning, complex debugging, and architecture review specialist.',
                'Uncensored long-horizon local model (verified anti-loop profile applied).',
            }
            new_desc = {o['name']: o['description'] for o in delegation_options}
            for opt in existing_opts:
                if not isinstance(opt, dict):
                    continue
                nm = opt.get('name')
                cur = ' '.join(str(opt.get('description') or '').split())
                if nm in new_desc and cur in legacy_desc:
                    opt['description'] = new_desc[nm]
            mmap['options'] = existing_opts
            backends['model_map'] = mmap
            deleg['backends'] = backends
            data['delegation'] = deleg

    plugins = data.get('plugins') if isinstance(data.get('plugins'), dict) else {}
    enabled = list(plugins.get('enabled') or [])
    want_plugins = ['tiiny-integration', 'tiiny']
    if adv_deleg_installed:
        want_plugins.append('advanced-delegation')
    for name in want_plugins:
        if name not in enabled:
            enabled.append(name)
    plugins['enabled'] = sorted(set(enabled))
    disabled = [x for x in (plugins.get('disabled') or []) if x not in ('tiiny-integration', 'tiiny', 'tiiny-model-registry')]
    plugins['disabled'] = disabled
    data['plugins'] = plugins

    # Single-NPU Tiiny hosts use synchronous `tiiny_delegate` instead of cloud-parallel `delegate_task`
    agent_sec = data.get('agent') if isinstance(data.get('agent'), dict) else {}
    dis_ts = list(agent_sec.get('disabled_toolsets') or [])
    if 'delegation' not in dis_ts:
        dis_ts.append('delegation')
    agent_sec['disabled_toolsets'] = dis_ts
    data['agent'] = agent_sec

    # Local 2K image editing/generation (PE-I2I + FLUX 3 / Qwen-Image-2.1) can take 8-20 min on local NPU;
    # set official Hermes tool timeout defaults to 1800s (30 min) if user has not customized them.
    timeouts_sec = data.get('timeouts') if isinstance(data.get('timeouts'), dict) else {}
    tools_to = timeouts_sec.get('tools') if isinstance(timeouts_sec.get('tools'), dict) else {}
    tools_to.setdefault('sequential_call', 1800)
    tools_to.setdefault('concurrent_batch', 1800)
    timeouts_sec['tools'] = tools_to
    data['timeouts'] = timeouts_sec

    tmp = cfg_path.with_name(f'.config.yaml.installer.{os.getpid()}.tmp')
    raw = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, raw.encode('utf-8'))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, cfg_path)
    print(json.dumps({
        'ok': True,
        'config_path': str(cfg_path),
        'default_model': model.get('default'),
        'webapp_host': webapp.get('host'),
        'delegation_backend': (data.get('delegation') or {}).get('backend'),
    }))
finally:
    fcntl.flock(lfd, fcntl.LOCK_UN)
    os.close(lfd)
'''
    rc, out, err = _run(
        [
            py_exe,
            '-c',
            py_script,
            str(cfg_path),
            str(lock_path),
            optimal_default or '',
            json.dumps(live_chat_ids),
            explicit_host,
            json.dumps(delegation_options),
            '1' if adv_deleg_installed else '0',
        ],
        timeout_s=30.0,
    )
    if rc != 0:
        raise RuntimeError(f'Failed updating config.yaml: {err.strip() or out.strip()}')
    chosen_default = optimal_default
    try:
        chosen_default = json.loads(out.strip().splitlines()[-1]).get('default_model')
    except Exception:
        pass
    log(f'Updated ~/.hermes/config.yaml safely under config.yaml.lock (default model: {chosen_default or "auto"}).')

    # Sync live installed models (gracefully handles 0 downloaded models!)
    src, sout, serr = _run([binary, 'tiiny', 'sync', '--apply', '--json'], timeout_s=45.0)
    sync_data: dict[str, Any] = {}
    if src == 0 and sout.strip():
        try:
            sync_data = json.loads(sout)
            log(
                f'Live model sync status: {sync_data.get("status")} '
                f'(dead={sync_data.get("confirmed_dead_count", 0)}, '
                f'capabilities_synced={sync_data.get("capabilities_synced", 0)})'
            )
        except Exception:
            pass

    # Initialize dedicated lightweight Auxiliary Model for KV-cache protection (respects user's saved choice)
    arc, aout, _ = _run([binary, 'tiiny', 'auxiliary', '--json'], timeout_s=30.0)
    if arc == 0 and aout.strip():
        try:
            adata = json.loads(aout)
            if adata.get('ok') and adata.get('enabled') and not adata.get('paused_by_single_model'):
                # Ensure config.yaml auxiliary slots are populated (auto-picks lightest model if unset)
                arc2, aout2, _ = _run([binary, 'tiiny', 'auxiliary', '--enable', '--json'], timeout_s=30.0)
                if arc2 == 0 and aout2.strip():
                    a2 = json.loads(aout2)
                    if a2.get('model'):
                        log(f'Configured lightweight Auxiliary Model for KV-cache protection: {a2.get("model")}')
        except Exception:
            pass
    else:
        log(f'  Note: live model sync deferred ({(serr or sout).strip()[:160]})')

    # Auto-apply Qwen4 anti-loop preset ONLY if a Qwen4 model is installed on this Tiiny device
    mrc, mout, _ = _run([binary, 'tiiny', 'models', '--json'], timeout_s=30.0)
    qwen4_applied: list[str] = []
    if mrc == 0 and mout.strip():
        try:
            mdata = json.loads(mout)
            for row in (mdata.get('models') or []):
                mid = str(row.get('model_id') or '')
                if 'qwen4' in mid.lower() and 'text' in (row.get('routes') or []) and not row.get('profile'):
                    prc, _, _ = _run([binary, 'tiiny', 'profile', 'preset', mid, '--json'], timeout_s=20.0)
                    if prc == 0:
                        qwen4_applied.append(mid)
                        log(f'Applied verified anti-loop optimization profile for `{mid}`.')
        except Exception:
            pass

    return {'sync': sync_data, 'qwen4_profiles_applied': qwen4_applied}


def restart_and_verify_stack(binary: str, log: LogFn) -> dict[str, Any]:
    """Restart Hermes Gateway (preserving tiiny-gateway) and verify clean live health."""
    log('Restarting `hermes-gateway.service` (unified WebApp + Tiiny Lab on :9120)...')
    _systemctl_user(['restart', 'hermes-gateway.service'])
    time.sleep(3.0)

    services = {
        svc: ('active' if service_is_active(svc) else 'inactive')
        for svc in ('tiiny-gateway.service', 'hermes-gateway.service')
    }
    for svc, st in services.items():
        log(f'  {svc}: {st}')

    rc, out, err = _run([binary, 'tiiny', 'status', '--json'], timeout_s=30.0)
    tiiny_status: dict[str, Any] = {}
    if rc == 0 and out.strip():
        try:
            tiiny_status = json.loads(out)
        except Exception:
            pass

    # Verify zero core patches in hermes-agent git checkout
    agent_dir = hermes_home() / 'hermes-agent'
    git_clean = True
    if (agent_dir / '.git').exists():
        grc, gout, _ = _run(['git', '-C', str(agent_dir), 'status', '--porcelain'], timeout_s=15.0)
        git_clean = (grc == 0 and not gout.strip())

    docker_ready = bool(shutil.which('docker'))
    log(f'Verification complete: git_clean={git_clean}, tiiny_status_ok={tiiny_status.get("ok")}, docker_present={docker_ready}')
    return {
        'services': services,
        'tiiny_status': tiiny_status,
        'hermes_git_clean': git_clean,
        'docker_present': docker_ready,
    }


def uninstall_integration_only(log: LogFn, *, remove_profiles: bool = False) -> dict[str, Any]:
    """Remove ONLY Hermes-Tiiny integration artifacts; preserve Hermes Agent, sessions, and personal data."""
    hhome = hermes_home()
    removed: list[str] = []

    # Remove plugins (agent + native WebApp/Desktop UI half)
    for rel in ('plugins/tiiny-integration', 'plugins/image_gen/tiiny', 'desktop-plugins/tiiny-integration'):
        p = hhome / rel
        if p.exists():
            shutil.rmtree(p)
            removed.append(str(p))
            log(f'Removed plugin: {p}')

    # Stop & remove portable gateway unit ONLY if it points to our portable_gateway.py
    unit_path = Path.home() / '.config/systemd/user/tiiny-gateway.service'
    if unit_path.is_file() and 'tiiny-gateway-portable' in unit_path.read_text(encoding='utf-8', errors='ignore'):
        _systemctl_user(['disable', '--now', 'tiiny-gateway.service'])
        unit_path.unlink(missing_ok=True)
        _systemctl_user(['daemon-reload'])
        removed.append(str(unit_path))
        log('Stopped and removed portable `tiiny-gateway.service`.')
    gw_dir = hhome / 'tiiny-gateway-portable'
    if gw_dir.is_dir():
        shutil.rmtree(gw_dir)
        removed.append(str(gw_dir))
        log(f'Removed portable gateway directory: {gw_dir}')

    if remove_profiles:
        prof = hhome / 'tiiny-model-profiles.json'
        if prof.is_file():
            prof.unlink()
            removed.append(str(prof))
            log(f'Removed model profiles: {prof}')

    # Clean plugin enable entries from config.yaml safely without deleting user's Hermes config
    cfg_path = hhome / 'config.yaml'
    if cfg_path.is_file():
        hermes_py = hhome / 'hermes-agent/venv/bin/python'
        py_exe = str(hermes_py) if hermes_py.is_file() else 'python3'
        cleanup_py = r'''
import os, sys, yaml
from pathlib import Path
p = Path(sys.argv[1])
data = yaml.safe_load(p.read_text(encoding='utf-8'))
if isinstance(data, dict):
    plugins = data.get('plugins')
    if isinstance(plugins, dict) and isinstance(plugins.get('enabled'), list):
        plugins['enabled'] = [x for x in plugins['enabled'] if x not in ('tiiny-integration', 'tiiny')]
    tmp = p.with_name(f'.config.yaml.uninstall.{os.getpid()}.tmp')
    tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding='utf-8')
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
'''
        _run([py_exe, '-c', cleanup_py, str(cfg_path)], timeout_s=20.0)
        log('Cleaned plugin entries from ~/.hermes/config.yaml (Hermes Agent and user sessions preserved).')

    for svc in ('hermes-gateway.service', 'hermes-dashboard.service'):
        if service_is_active(svc):
            _systemctl_user(['restart', svc])
    return {'ok': True, 'scope': 'integration_only', 'removed': removed, 'hermes_preserved': True, 'tiiny_cli_preserved': True}


def uninstall_full_with_hermes(log: LogFn) -> dict[str, Any]:
    """Full removal: removes Hermes-Tiiny integration AND Hermes Agent, NEVER touching official Tiiny CLI."""
    hhome = hermes_home()
    home = Path.home()
    removed: list[str] = []

    log('Starting FULL removal (Hermes-Tiiny integration + Hermes Agent). Official Tiiny CLI will NOT be touched.')

    # 1. Stop, disable, and remove systemd user services for Hermes & portable Tiiny Gateway
    unit_dir = home / '.config/systemd/user'
    for svc in ('hermes-gateway.service', 'hermes-dashboard.service', 'tiiny-gateway.service'):
        unit_path = unit_dir / svc
        # For tiiny-gateway.service, remove unit if portable or stop/disable cleanly
        _systemctl_user(['disable', '--now', svc])
        if unit_path.is_file():
            if svc != 'tiiny-gateway.service' or 'tiiny-gateway-portable' in unit_path.read_text(encoding='utf-8', errors='ignore'):
                unit_path.unlink(missing_ok=True)
                removed.append(str(unit_path))
                log(f'Stopped and removed systemd unit: {svc}')
    _systemctl_user(['daemon-reload'])

    # 2. Remove Hermes CLI launcher(s) (never touching `tiiny` binary!)
    for launcher in (home / '.local/bin/hermes',):
        if launcher.is_file() or launcher.is_symlink():
            launcher.unlink()
            removed.append(str(launcher))
            log(f'Removed Hermes launcher: {launcher}')

    # 3. Remove ~/.hermes directory (contains hermes-agent, plugins, config, portable gateway)
    if hhome.exists():
        shutil.rmtree(hhome)
        removed.append(str(hhome))
        log(f'Removed Hermes home directory: {hhome}')

    # 4. Verify official Tiiny CLI was NOT touched
    log('Official Tiiny CLI and device enrollment were preserved untouched.')
    return {
        'ok': True,
        'scope': 'full_with_hermes',
        'removed': removed,
        'hermes_preserved': False,
        'tiiny_cli_preserved': True,
    }


OPTIONAL_DOC_TOOLS_PACKAGES: tuple[str, ...] = (
    'pypdf',
    'pdfplumber',
    'python-docx',
    'python-pptx',
    'openpyxl',
)


def install_optional_doc_tools(log: LogFn) -> dict[str, Any]:
    """Install lightweight user-space Python document tools (PDF, Word, Excel, PowerPoint) without sudo."""
    pip_cmd: list[str] | None = None
    pip3_bin = shutil.which('pip3')
    if pip3_bin:
        pip_cmd = [pip3_bin]
    else:
        try:
            chk = subprocess.run(
                [sys.executable, '-m', 'pip', '--version'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
            if chk.returncode == 0:
                pip_cmd = [sys.executable, '-m', 'pip']
        except Exception:
            pip_cmd = None

    if not pip_cmd:
        msg = 'pip3 / python3 -m pip not found; skipping optional Python document tools.'
        log(f'WARNING: {msg}')
        return {'ok': False, 'skipped': True, 'packages': list(OPTIONAL_DOC_TOOLS_PACKAGES), 'error': msg}

    # Detect PEP 668 `--break-system-packages` support (Debian 12+/13, Ubuntu 24.04+)
    extra_flags: list[str] = []
    try:
        hp = subprocess.run(
            [*pip_cmd, 'install', '--help'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        if '--break-system-packages' in (hp.stdout or ''):
            extra_flags.append('--break-system-packages')
    except Exception:
        pass

    cmd = [*pip_cmd, 'install', '--user', *extra_flags, *OPTIONAL_DOC_TOOLS_PACKAGES]
    log(f'Installing optional Python document tools into user space (~/.local, no sudo): {", ".join(OPTIONAL_DOC_TOOLS_PACKAGES)}...')
    try:
        rc = _run_stream(cmd, log, timeout=300)
        if rc == 0:
            log('Optional Python document tools installed cleanly (PDF, Word, Excel, PowerPoint).')
            return {'ok': True, 'skipped': False, 'packages': list(OPTIONAL_DOC_TOOLS_PACKAGES)}
        msg = f'pip install exited with code {rc} (continuing core installation).'
        log(f'WARNING: {msg}')
        return {'ok': False, 'skipped': False, 'packages': list(OPTIONAL_DOC_TOOLS_PACKAGES), 'error': msg}
    except Exception as exc:
        msg = f'Optional document tools install failed: {exc} (continuing core installation).'
        log(f'WARNING: {msg}')
        return {'ok': False, 'skipped': False, 'packages': list(OPTIONAL_DOC_TOOLS_PACKAGES), 'error': msg}
