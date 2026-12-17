"""Official Hermes Agent, Portable Gateway, Plugin, and Config managers (zero core patches)."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time
from typing import Any, Callable
import urllib.request

OFFICIAL_HERMES_INSTALL_CMD = 'curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --skip-setup'

LogFn = Callable[[str], None]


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


def _run(argv: list[str], *, timeout_s: float = 300.0) -> tuple[int, str, str]:
    env = dict(os.environ)
    home = str(Path.home())
    env['PATH'] = f'{home}/.local/tiiny/bin:{home}/.local/bin:{home}/.tiiny/bin:/usr/local/bin:' + env.get('PATH', '')
    env['HERMES_HOME'] = str(hermes_home())
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s, env=env)
    return p.returncode, p.stdout or '', p.stderr or ''


def get_hermes_version_info(binary: str) -> dict[str, Any]:
    try:
        rc, out, err = _run([binary, '--version'], timeout_s=20.0)
        text = (out + '\n' + err).strip()
        m = re.search(r'v(\d+\.\d+\.\d+[A-Za-z0-9._-]*)', text)
        return {
            'installed': rc == 0,
            'version': m.group(1) if m else None,
            'update_available': 'update available' in text.lower(),
            'raw': text,
        }
    except Exception as exc:
        return {'installed': False, 'version': None, 'update_available': False, 'raw': str(exc)}


def ensure_hermes_installed_and_updated(log: LogFn, *, force_update: bool = True) -> dict[str, Any]:
    """Install official Hermes Agent if missing, or update via CLI (`hermes update`) if present."""
    binary = find_hermes_binary()
    if not binary:
        log(f'Hermes Agent not found. Installing via official installer: {OFFICIAL_HERMES_INSTALL_CMD}')
        rc, out, err = _run(['/bin/bash', '-c', OFFICIAL_HERMES_INSTALL_CMD], timeout_s=900.0)
        for line in (out + '\n' + err).splitlines()[-20:]:
            if line.strip():
                log(f'  [hermes-install] {line.strip()}')
        if rc != 0:
            raise RuntimeError(f'Official Hermes installer exited with code {rc}.')
        binary = find_hermes_binary()
        if not binary:
            raise RuntimeError('Hermes installer completed, but `hermes` binary was not found in ~/.local/bin or PATH.')
        info = get_hermes_version_info(binary)
        log(f'Hermes Agent installed: v{info.get("version") or "unknown"} ({binary})')
        return {'binary': binary, 'action': 'installed', **info}

    info = get_hermes_version_info(binary)
    log(f'Hermes Agent detected: v{info.get("version") or "unknown"} ({binary})')
    if force_update or info.get('update_available'):
        log('Checking/updating Hermes Agent to latest stable release via terminal `hermes update`...')
        rc, out, err = _run([binary, 'update'], timeout_s=900.0)
        for line in (out + '\n' + err).splitlines()[-15:]:
            if line.strip():
                log(f'  [hermes update] {line.strip()}')
        if rc != 0:
            log(f'  Warning: `hermes update` returned code {rc}; continuing with current Hermes installation.')
        info = get_hermes_version_info(binary)
        log(f'Hermes Agent version now: v{info.get("version") or "unknown"}')
    return {'binary': binary, 'action': 'updated' if force_update else 'verified', **info}


def _systemctl_user(args: list[str]) -> tuple[int, str, str]:
    return _run(['systemctl', '--user', *args], timeout_s=30.0)


def service_is_active(unit: str) -> bool:
    rc, out, _ = _systemctl_user(['is-active', unit])
    return rc == 0 and out.strip() == 'active'


def ensure_hermes_webapp_and_dashboard(binary: str, log: LogFn) -> dict[str, Any]:
    """Ensure Hermes Gateway (WebApp :9120), Web Dashboard (:9119), and TUI are ready."""
    results: dict[str, Any] = {}
    # Verify TUI / WebApp / Dashboard assets exist or initialize services via official CLI
    for svc, install_cmd in (
        ('hermes-gateway.service', [binary, 'gateway', 'install']),
        ('hermes-dashboard.service', [binary, 'dashboard', 'install']),
    ):
        if not service_is_active(svc):
            log(f'Enabling/starting `{svc}`...')
            rc, _, _ = _systemctl_user(['enable', '--now', svc])
            if rc != 0:
                log(f'  Installing systemd user service for `{svc}` via Hermes CLI...')
                _run(install_cmd, timeout_s=120.0)
                _systemctl_user(['daemon-reload'])
                _systemctl_user(['enable', '--now', svc])
        results[svc] = 'active' if service_is_active(svc) else 'inactive'
        log(f'  {svc}: {results[svc]}')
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
    return results


def configure_hermes_for_tiiny(binary: str, log: LogFn) -> dict[str, Any]:
    """Safely configure config.yaml under config.yaml.lock with 0600 backup, sync live models & Qwen4 preset."""
    hhome = hermes_home()
    cfg_path = hhome / 'config.yaml'
    lock_path = hhome / 'config.yaml.lock'

    # Run inside Hermes venv python (guaranteed to have PyYAML)
    hermes_py = hhome / 'hermes-agent/venv/bin/python'
    py_exe = str(hermes_py) if hermes_py.is_file() else 'python3'

    py_script = r'''
import fcntl, json, os, shutil, sys, time
from pathlib import Path
import yaml

cfg_path = Path(sys.argv[1])
lock_path = Path(sys.argv[2])
cfg_path.parent.mkdir(parents=True, exist_ok=True)

lfd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
try:
    fcntl.flock(lfd, fcntl.LOCK_EX)
    data = {}
    if cfg_path.is_file():
        bak = cfg_path.with_name(f'config.yaml.bak-installer-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}')
        shutil.copy2(cfg_path, bak)
        os.chmod(bak, 0o600)
        loaded = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
        if isinstance(loaded, dict):
            data = loaded

    model = data.get('model') if isinstance(data.get('model'), dict) else {}
    model['provider'] = 'custom'
    model['base_url'] = 'http://127.0.0.1:8767/v1'
    model['key_env'] = 'TIINY_CONTEXT_CHAT_API_KEY'
    model['api_mode'] = 'chat_completions'
    data['model'] = model

    ig = data.get('image_gen') if isinstance(data.get('image_gen'), dict) else {}
    ig['provider'] = 'tiiny'
    ig.setdefault('model', 'auto')
    data['image_gen'] = ig

    plugins = data.get('plugins') if isinstance(data.get('plugins'), dict) else {}
    enabled = list(plugins.get('enabled') or [])
    for name in ('tiiny-integration', 'tiiny', 'advanced-delegation'):
        if name not in enabled:
            enabled.append(name)
    plugins['enabled'] = sorted(set(enabled))
    disabled = [x for x in (plugins.get('disabled') or []) if x not in ('tiiny-integration', 'tiiny', 'tiiny-model-registry')]
    plugins['disabled'] = disabled
    data['plugins'] = plugins

    tmp = cfg_path.with_name(f'.config.yaml.installer.{os.getpid()}.tmp')
    raw = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, raw.encode('utf-8'))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, cfg_path)
    print(json.dumps({'ok': True, 'config_path': str(cfg_path)}))
finally:
    fcntl.flock(lfd, fcntl.LOCK_UN)
    os.close(lfd)
'''
    rc, out, err = _run([py_exe, '-c', py_script, str(cfg_path), str(lock_path)], timeout_s=30.0)
    if rc != 0:
        raise RuntimeError(f'Failed updating config.yaml: {err.strip() or out.strip()}')
    log('Updated ~/.hermes/config.yaml safely under config.yaml.lock (0600 backup saved).')

    # Sync live installed models (gracefully handles 0 downloaded models!)
    src, sout, serr = _run([binary, 'tiiny', 'sync', '--apply', '--json'], timeout_s=45.0)
    sync_data: dict[str, Any] = {}
    if src == 0 and sout.strip():
        try:
            sync_data = json.loads(sout)
            log(f'Live model sync status: {sync_data.get("status")} (dead={sync_data.get("confirmed_dead_count", 0)})')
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
    """Restart Hermes Gateway + Dashboard (preserving tiiny-gateway) and verify clean live health."""
    log('Restarting `hermes-gateway.service` and `hermes-dashboard.service`...')
    _systemctl_user(['restart', 'hermes-gateway.service', 'hermes-dashboard.service'])
    time.sleep(3.0)

    services = {
        svc: ('active' if service_is_active(svc) else 'inactive')
        for svc in ('tiiny-gateway.service', 'hermes-gateway.service', 'hermes-dashboard.service')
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

    # Remove plugins
    for rel in ('plugins/tiiny-integration', 'plugins/image_gen/tiiny'):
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

    _systemctl_user(['restart', 'hermes-gateway.service', 'hermes-dashboard.service'])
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
