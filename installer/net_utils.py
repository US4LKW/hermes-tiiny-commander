"""Network & URL helpers for remote-safe Linux installation (LAN IP + .local hostname)."""
from __future__ import annotations

import ipaddress
import socket
import subprocess
from typing import Any


def detect_hostname_local() -> str:
    """Return `<short-hostname>.local` suitable for LAN mDNS URLs."""
    raw = (socket.gethostname() or 'localhost').strip()
    short = raw.split('.')[0] or 'localhost'
    if short == 'localhost':
        return 'localhost'
    return f'{short}.local'


def detect_primary_lan_ip() -> str:
    """Return the primary non-loopback IPv4 address of this Linux host."""
    # 1. Non-blocking UDP socket route probe (does not transmit any packet)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('1.1.1.1', 80))
            ip = sock.getsockname()[0]
            addr = ipaddress.IPv4Address(ip)
            if not addr.is_loopback:
                return str(addr)
    except OSError:
        pass

    # 2. Fallback: parse `hostname -I`
    try:
        out = subprocess.check_output(['hostname', '-I'], text=True, timeout=5)
        for token in out.split():
            try:
                addr = ipaddress.IPv4Address(token)
                if not addr.is_loopback and not addr.is_link_local:
                    return str(addr)
            except ValueError:
                continue
    except Exception:
        pass

    return '127.0.0.1'


def is_valid_ipv4(value: str) -> bool:
    """Strictly validate a user-supplied IPv4 address."""
    try:
        addr = ipaddress.IPv4Address(value.strip())
        return not addr.is_multicast and not addr.is_unspecified
    except ValueError:
        return False


def pick_free_port(preferred: int = 8787) -> int:
    """Return `preferred` if free on 0.0.0.0, otherwise pick an ephemeral free port."""
    for candidate in (preferred, 8788, 8789, 8790, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(('0.0.0.0', candidate))
                return int(s.getsockname()[1])
        except OSError:
            continue
    return preferred


def build_service_urls(port: int, path: str = '', query: str = '') -> dict[str, Any]:
    """Build BOTH hostname (.local) and primary LAN IP URLs for remote/SSH users."""
    host_local = detect_hostname_local()
    lan_ip = detect_primary_lan_ip()
    suffix = path + (f'?{query}' if query else '')
    return {
        'hostname': host_local,
        'lan_ip': lan_ip,
        'port': port,
        'hostname_url': f'http://{host_local}:{port}{suffix}',
        'ip_url': f'http://{lan_ip}:{port}{suffix}',
    }
