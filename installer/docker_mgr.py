"""Optional Docker Code Sandbox manager with safe launching-terminal `sudo` bridge.

Security invariant:
  - `sudo` passwords are NEVER requested in HTTP/browser forms, NEVER read by Python,
    and NEVER transmitted over the network.
  - Whenever `sudo` is needed (from either Console Mode OR Web Installer Mode), `sudo`
    attaches directly to the launching terminal's `/dev/tty` while `TTY_SUDO_ACTIVE`
    pauses any background terminal shortcut reader.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable

LogFn = Callable[[str], None]

SANDBOX_IMAGE = 'python:3.12-slim'
SANDBOX_CONTAINER_PREFIX = 'hermes-tiiny-sandbox'
SANDBOX_LABEL = 'hermes.tiiny.sandbox=1'

# Coordinated with web_ui's terminal shortcut reader so `sudo` gets exclusive access to /dev/tty
TTY_SUDO_ACTIVE = threading.Event()


def _quiet_run(argv: list[str], *, timeout_s: float = 8.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s)
        return p.returncode, p.stdout or '', p.stderr or ''
    except Exception as exc:
        return 1, '', str(exc)


def check_docker_status() -> dict[str, Any]:
    """Inspect Docker CLI, daemon accessibility, sandbox image presence, and other containers."""
    installed = bool(shutil.which('docker'))
    if not installed:
        return {
            'installed': False,
            'accessible': False,
            'status': 'not_installed',
            'label': 'Not installed (optional — for isolated code sandbox)',
            'sandbox_image_present': False,
            'sandbox_containers_count': 0,
            'other_containers_count': 0,
        }

    rc, _, err = _quiet_run(['docker', 'info'], timeout_s=4.0)
    if rc != 0:
        low = err.lower()
        if 'permission denied' in low:
            return {
                'installed': True,
                'accessible': False,
                'status': 'permission_denied',
                'label': 'Installed (add user to docker group for sandbox)',
                'sandbox_image_present': False,
                'sandbox_containers_count': 0,
                'other_containers_count': 0,
            }
        return {
            'installed': True,
            'accessible': False,
            'status': 'daemon_stopped',
            'label': 'Installed (Docker daemon not running)',
            'sandbox_image_present': False,
            'sandbox_containers_count': 0,
            'other_containers_count': 0,
        }

    img_rc, img_out, _ = _quiet_run(['docker', 'images', '-q', SANDBOX_IMAGE], timeout_s=5.0)
    sandbox_img = img_rc == 0 and bool(img_out.strip())

    c_rc, c_out, _ = _quiet_run(['docker', 'ps', '-a', '--format', '{{.Names}}'], timeout_s=5.0)
    sandbox_cnt = 0
    other_cnt = 0
    if c_rc == 0:
        for line in c_out.splitlines():
            name = line.strip()
            if not name:
                continue
            if name.startswith(SANDBOX_CONTAINER_PREFIX):
                sandbox_cnt += 1
            else:
                other_cnt += 1

    return {
        'installed': True,
        'accessible': True,
        'status': 'ready',
        'label': 'Ready (daemon accessible)',
        'sandbox_image_present': sandbox_img,
        'sandbox_containers_count': sandbox_cnt,
        'other_containers_count': other_cnt,
    }


def _run_sudo_in_tty(shell_cmd: str, *, banner_title: str, log: LogFn) -> int:
    """Execute a command via `sudo` attached directly to `/dev/tty` (never touches password in Python/HTTP)."""
    if not shutil.which('sudo'):
        raise RuntimeError('`sudo` is not installed on this host. Run the Docker command manually as root.')
    if not os.path.exists('/dev/tty'):
        raise RuntimeError('No interactive /dev/tty is attached to this session for `sudo` password entry.')

    TTY_SUDO_ACTIVE.set()
    try:
        try:
            with open('/dev/tty', 'w', encoding='utf-8') as tty_out:
                tty_out.write('\n====================================================================\n')
                tty_out.write(f'  TERMINAL ACTION REQUIRED: {banner_title}\n')
                tty_out.write('  Enter your sudo password below (never sent to browser / HTTP).\n')
                tty_out.write('====================================================================\n')
                tty_out.flush()
        except OSError:
            print(f'\n=== TERMINAL ACTION REQUIRED: {banner_title} ===\n', flush=True)

        log(f'Waiting for `sudo` confirmation in the launching terminal ({banner_title})...')
        with open('/dev/tty', 'rb', buffering=0) as tty_in, open('/dev/tty', 'wb', buffering=0) as tty_out:
            proc = subprocess.run(
                ['sudo', '/bin/bash', '-euo', 'pipefail', '-c', shell_cmd],
                stdin=tty_in,
                stdout=tty_out,
                stderr=tty_out,
            )
        return proc.returncode
    finally:
        TTY_SUDO_ACTIVE.clear()


def install_or_enable_docker_sandbox(journal: Any, log: LogFn) -> dict[str, Any]:
    """Install Docker Engine (if missing), enable daemon + docker group via TTY sudo, and pull sandbox image."""
    st_before = check_docker_status()
    user = os.environ.get('USER') or Path.home().name
    state = journal.load()
    installed_engine_now = False
    relogin_needed = False

    if not st_before['installed']:
        log('Installing Docker Engine via official get.docker.com script (`sudo` prompt in terminal)...')
        cmd = (
            'curl -fsSL https://get.docker.com | sh && '
            'systemctl enable --now docker && '
            f'usermod -aG docker {user}'
        )
        rc = _run_sudo_in_tty(cmd, banner_title='Install Docker Engine for Isolated Code Sandbox', log=log)
        if rc != 0:
            raise RuntimeError(f'Docker installation via sudo failed or was cancelled (exit code {rc}).')
        installed_engine_now = True
        relogin_needed = True
        state.docker_installed_by_installer = True
        journal.save(state)
        log('Docker Engine installed and user added to `docker` group.')
    elif not st_before['accessible']:
        log('Enabling Docker daemon and granting `docker` group membership (`sudo` prompt in terminal)...')
        cmd = f'systemctl enable --now docker && usermod -aG docker {user}'
        rc = _run_sudo_in_tty(cmd, banner_title='Enable Docker Daemon & Group Access', log=log)
        if rc != 0:
            raise RuntimeError(f'Enabling Docker via sudo failed or was cancelled (exit code {rc}).')
        relogin_needed = True
        log('Docker daemon enabled and user added to `docker` group.')

    # Pull lightweight sandbox image (use direct `docker` if accessible, else `sudo docker`)
    st_mid = check_docker_status()
    if not st_mid['sandbox_image_present']:
        log(f'Pulling isolated sandbox base image `{SANDBOX_IMAGE}`...')
        if st_mid['accessible']:
            prc, _, perr = _quiet_run(['docker', 'pull', SANDBOX_IMAGE], timeout_s=300.0)
            if prc == 0:
                state.sandbox_image_pulled_by_installer = True
                journal.save(state)
                log(f'Sandbox base image `{SANDBOX_IMAGE}` is ready.')
            else:
                log(f'Warning: could not pull `{SANDBOX_IMAGE}` now: {perr.strip()[:160]}')
        else:
            prc = _run_sudo_in_tty(
                f'docker pull {SANDBOX_IMAGE}',
                banner_title=f'Pull Sandbox Base Image ({SANDBOX_IMAGE})',
                log=log,
            )
            if prc == 0:
                state.sandbox_image_pulled_by_installer = True
                journal.save(state)
                log(f'Sandbox base image `{SANDBOX_IMAGE}` pulled successfully.')

    st_after = check_docker_status()
    if relogin_needed and not st_after['accessible']:
        log(
            f'Note: Docker is installed, and `{user}` was added to the `docker` group. '
            'Log out and log back in (or reboot) once for background Hermes services to inherit the new `docker` group.'
        )
    return {
        'ok': True,
        'installed_engine_now': installed_engine_now,
        'relogin_recommended': relogin_needed and not st_after['accessible'],
        'docker_info': st_after,
    }


def cleanup_sandbox_artifacts(journal: Any, log: LogFn, *, remove_image: bool = True) -> dict[str, Any]:
    """Safely remove ONLY Hermes/Tiiny sandbox containers and optional sandbox base image (never touches user containers)."""
    st = check_docker_status()
    removed_containers: list[str] = []
    removed_image = False
    if not st['installed'] or not st['accessible']:
        log('Docker daemon is not accessible — skipped sandbox container cleanup.')
        return {'ok': True, 'removed_containers': [], 'removed_image': False}

    # Remove ONLY labeled or prefixed sandbox containers
    for filt in (['--filter', f'label={SANDBOX_LABEL}'], ['--filter', f'name=^{SANDBOX_CONTAINER_PREFIX}']):
        rc, out, _ = _quiet_run(['docker', 'ps', '-aq', *filt], timeout_s=10.0)
        if rc == 0:
            for cid in [x.strip() for x in out.splitlines() if x.strip()]:
                if cid not in removed_containers:
                    rrc, _, _ = _quiet_run(['docker', 'rm', '-f', cid], timeout_s=15.0)
                    if rrc == 0:
                        removed_containers.append(cid)
    if removed_containers:
        log(f'Removed {len(removed_containers)} Hermes/Tiiny sandbox container(s).')

    if remove_image and st['sandbox_image_present']:
        # Remove SANDBOX_IMAGE only if no other containers are currently using it
        irc, _, ierr = _quiet_run(['docker', 'rmi', SANDBOX_IMAGE], timeout_s=20.0)
        if irc == 0:
            removed_image = True
            state = journal.load()
            state.sandbox_image_pulled_by_installer = False
            journal.save(state)
            log(f'Removed sandbox base image `{SANDBOX_IMAGE}` (other Docker images & containers untouched).')
        else:
            log(f'Kept `{SANDBOX_IMAGE}` because another container or tag references it ({ierr.strip()[:120]}).')

    return {'ok': True, 'removed_containers': removed_containers, 'removed_image': removed_image}


def uninstall_docker_engine(journal: Any, log: LogFn) -> dict[str, Any]:
    """System-wide Docker Engine removal via TTY sudo (requires explicit double confirmation from caller)."""
    cleanup_sandbox_artifacts(journal, log, remove_image=True)
    cmd = (
        'systemctl disable --now docker docker.socket containerd 2>/dev/null || true; '
        'if command -v apt-get >/dev/null 2>&1; then '
        '  apt-get purge -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker.io docker-doc docker-compose podman-docker 2>/dev/null || true; '
        '  apt-get autoremove -y 2>/dev/null || true; '
        'elif command -v dnf >/dev/null 2>&1; then '
        '  dnf remove -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker 2>/dev/null || true; '
        'elif command -v pacman >/dev/null 2>&1; then '
        '  pacman -Rns --noconfirm docker 2>/dev/null || true; '
        'fi; '
        'rm -rf /var/lib/docker /var/lib/containerd'
    )
    rc = _run_sudo_in_tty(cmd, banner_title='Uninstall Docker Engine System-Wide', log=log)
    if rc != 0:
        raise RuntimeError(f'Docker Engine removal via sudo failed or was cancelled (exit code {rc}).')
    state = journal.load()
    state.docker_installed_by_installer = False
    state.sandbox_image_pulled_by_installer = False
    journal.save(state)
    log('Docker Engine removed system-wide.')
    return {'ok': True, 'docker_removed': True}
