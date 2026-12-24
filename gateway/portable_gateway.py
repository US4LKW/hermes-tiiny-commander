#!/usr/bin/env python3
"""Portable Tiiny Pocket Lab Local Gateway (v0.8.4-portable).

Clean, self-contained, zero-hardcode single-NPU serialization gateway for Linux hosts:
  - Binds strictly to 127.0.0.1:<port> (default 8767).
  - Serializes inference requests over the single Tiiny Pocket Lab NPU (FIFO queue).
  - Proxies directly to the enrolled Tiiny Pocket Lab REST/OpenAI API (never SSH, never firmware).
  - Exposes exact contracts consumed by `tiiny-integration` and `image_gen/tiiny`:
      * GET  /health
      * GET  /catalog                      (live normalized `tiiny_capabilities` schema 1)
      * GET  /v1/models                    (live OpenAI model list + `tiiny_context` markers)
      * GET  /v1/tiiny/settlement-contract (schema 4, durable SQLite journal_id)
      * GET  /v1/tiiny/placement-contract  (no-eviction-v1 policy metadata)
      * POST /v1/chat/completions          (streaming & non-streaming + optional v4 receipts)
      * POST /v1/images/generations        (multimodal image generation)
      * GET  /v1/tiiny/settlement-receipt  (v4 receipt lookup)
      * POST /v1/tiiny/settlement-ack      (v4 receipt acknowledgement)
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import secrets
import select
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

VERSION = '0.8.4'
PORTABLE_TAG = '0.8.4-portable'
DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8767
MAX_REQ_BYTES = 64 * 1024 * 1024

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s tiiny-gateway %(message)s',
)
LOG = logging.getLogger('tiiny-gateway')


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _client_disconnected(sock: Any) -> bool:
    """Non-blocking check whether a connected HTTP client socket has been closed (user hit Stop/Cancel)."""
    if sock is None:
        return False
    try:
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        if errored:
            return True
        if readable:
            data = sock.recv(1, socket.MSG_PEEK)
            return data == b''
        return False
    except OSError:
        return True


class ReceiptJournal:
    """Durable SQLite v4 receipt journal (zero silent loss, idempotent ACK)."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        self.db_path = self.state_dir / 'receipts.sqlite3'
        self._lock = threading.Lock()
        self.journal_id = self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=FULL')
        return conn

    def _init_db(self) -> str:
        with self._connect() as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)'
            )
            conn.execute(
                '''
                CREATE TABLE IF NOT EXISTS receipts (
                    operation_token TEXT PRIMARY KEY,
                    operation_proof_sha256 TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    http_status INTEGER,
                    receipt_sha256 TEXT,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    ack_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                '''
            )
            row = conn.execute("SELECT v FROM meta WHERE k='journal_id'").fetchone()
            if row and isinstance(row[0], str) and row[0].startswith('j1.'):
                jid = row[0]
            else:
                jid = f'j1.{secrets.token_hex(16)}'
                conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('journal_id', ?)", (jid,))
            conn.commit()
        os.chmod(self.db_path, 0o600)
        return jid

    def begin(self, token: str, proof: str, model: str) -> None:
        now = time.time()
        p_hash = hashlib.sha256(proof.encode('utf-8')).hexdigest()
        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                INSERT OR IGNORE INTO receipts
                (operation_token, operation_proof_sha256, model, status, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', ?, ?)
                ''',
                (token, p_hash, model, now, now),
            )
            conn.commit()

    def settle(self, token: str, *, status: str, http_status: int) -> str:
        now = time.time()
        receipt_sha = _sha256_json({
            'journal_id': self.journal_id,
            'operation_token': token,
            'status': status,
            'http_status': http_status,
            'settled_at': round(now, 6),
        })
        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                UPDATE receipts
                   SET status=?, http_status=?, receipt_sha256=?, updated_at=?
                 WHERE operation_token=?
                ''',
                (status, http_status, receipt_sha, now, token),
            )
            conn.commit()
        return receipt_sha

    def lookup(self, token: str, proof: str) -> dict[str, Any] | None:
        p_hash = hashlib.sha256(proof.encode('utf-8')).hexdigest()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                '''
                SELECT operation_proof_sha256, model, status, http_status, receipt_sha256, acknowledged, ack_sha256
                  FROM receipts WHERE operation_token=?
                ''',
                (token,),
            ).fetchone()
        if not row or not hmac.compare_digest(row[0], p_hash):
            return None
        return {
            'schema': 4,
            'journal_id': self.journal_id,
            'operation_token': token,
            'model': row[1],
            'status': row[2],
            'http_status': row[3],
            'receipt_sha256': row[4],
            'acknowledged': bool(row[5]),
            'ack_sha256': row[6],
        }

    def acknowledge(self, token: str, proof: str, receipt_sha256: str) -> dict[str, Any] | None:
        ev = self.lookup(token, proof)
        if not ev or ev['status'] not in ('settled', 'cancelled'):
            return None
        if ev['receipt_sha256'] != receipt_sha256:
            return None
        ack_sha = ev['ack_sha256'] or _sha256_json({
            'journal_id': self.journal_id,
            'operation_token': token,
            'receipt_sha256': receipt_sha256,
            'acknowledged': True,
        })
        with self._lock, self._connect() as conn:
            conn.execute(
                'UPDATE receipts SET acknowledged=1, ack_sha256=?, updated_at=? WHERE operation_token=?',
                (ack_sha, time.time(), token),
            )
            conn.commit()
        return {
            'schema': 4,
            'journal_id': self.journal_id,
            'operation_token': token,
            'receipt_sha256': receipt_sha256,
            'acknowledged': True,
            'ack_sha256': ack_sha,
        }


class GatewayRuntime:
    """Shared runtime state, single-NPU FIFO queue, and live device API proxy."""

    def __init__(
        self,
        *,
        device_url: str,
        api_key: str,
        client_keys: set[str],
        state_dir: Path,
        npu_limit: float = 95.0,
        image_npu_limit: float = 85.0,
        profile_path: Path | None = None,
        enable_auto_cap_sync: bool = False,
    ) -> None:
        self.device_url = device_url.rstrip('/')
        self.api_key = api_key
        self.client_keys = {k for k in client_keys if k}
        self.npu_limit = float(npu_limit)
        self.image_npu_limit = float(image_npu_limit)
        self.profile_path = Path(profile_path) if profile_path is not None else (Path(state_dir).parent / 'tiiny-model-profiles.json')
        self.hermes_home = self.profile_path.parent
        self.enable_auto_cap_sync = bool(enable_auto_cap_sync)
        self._cap_sync_lock = threading.Lock()
        self._last_synced_cap_sig: str | None = None
        self._cap_sync_in_flight = False
        self._stop_event = threading.Event()
        self._limits_lock = threading.Lock()
        self._limits_stat: tuple[int, int] | None = None
        self._cached_limits: tuple[float, float] = (self.npu_limit, self.image_npu_limit)
        self._cached_residency_mode: str = 'multi_fit'
        self._cached_image_timeout_s: float = 1500.0
        self._cached_external_busy_policy: str = 'notify_fast'
        self.journal = ReceiptJournal(state_dir)
        self.npu_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.active = False
        self.queued = 0
        self.phase = 'idle'
        self.request_id: str | None = None
        self.uncertain = False
        self.live_progress: dict[str, Any] | None = None
        self._unlock_lock = threading.Lock()
        self._last_unlock_at = 0.0
        self._hw_lock = threading.Lock()
        self._hw_fetched_at = 0.0
        self._hw_cache: dict[str, Any] | None = None
        self._occ_cache: list[dict[str, Any]] = []
        self._fw_lock = threading.Lock()
        self._fw_fetched_at = 0.0
        self._fw_version: str | None = None
        self._storage_lock = threading.Lock()
        self._storage_fetched_at = 0.0
        self._storage_cache: dict[str, Any] | None = None

    def _find_hermes_cli(self) -> str | None:
        found = shutil.which('hermes')
        if found:
            return found
        cand = Path.home() / '.local/bin/hermes'
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
        return None

    def _compute_chat_caps_sig(self, cap_models: dict[str, dict[str, Any]], oai_data: list[dict[str, Any]]) -> str:
        ctx_by_id = {str(r.get('id') or ''): r.get('context_window') for r in oai_data if isinstance(r, dict)}
        sig_rows = []
        for mid in sorted(cap_models.keys()):
            rec = cap_models[mid]
            if not isinstance(rec, dict) or not rec.get('installed_ready') or 'text' not in (rec.get('routes') or []):
                continue
            modes = sorted(((rec.get('thinking') or {}).get('resolved_modes') or {}).keys())
            sig_rows.append((mid, ctx_by_id.get(mid), modes, rec.get('model_type'), rec.get('input')))
        return _sha256_json(sig_rows)

    def maybe_schedule_capability_sync(self, cap_models: dict[str, dict[str, Any]], oai_data: list[dict[str, Any]]) -> None:
        """Auto-sync Hermes config.yaml per-model Thinking/Effort/Vision metadata whenever installed chat models change."""
        if not self.enable_auto_cap_sync or not oai_data:
            return
        with self.state_lock:
            if self.active or self.queued > 0:
                return
        if not (self.hermes_home / 'config.yaml').is_file():
            return
        sig = self._compute_chat_caps_sig(cap_models, oai_data)
        with self._cap_sync_lock:
            if sig == self._last_synced_cap_sig or self._cap_sync_in_flight:
                return
            self._cap_sync_in_flight = True

        def _worker() -> None:
            try:
                hermes_bin = self._find_hermes_cli()
                if not hermes_bin:
                    return
                p = subprocess.run(
                    [hermes_bin, 'tiiny', 'sync', '--capabilities-only', '--json'],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=45.0,
                )
                if p.returncode == 0 and p.stdout.strip():
                    try:
                        res = json.loads(p.stdout)
                    except Exception:
                        res = {}
                    if res.get('ok'):
                        with self._cap_sync_lock:
                            self._last_synced_cap_sig = sig
                        if res.get('modified'):
                            LOG.info(
                                'Auto-synced live Tiiny model capabilities into Hermes config.yaml (%d chat models).',
                                int(res.get('capabilities_synced') or len(oai_data)),
                            )
            except Exception as exc:
                LOG.debug('Background capability sync skipped: %s', type(exc).__name__)
            finally:
                with self._cap_sync_lock:
                    self._cap_sync_in_flight = False

        threading.Thread(target=_worker, daemon=True, name='tiiny-cap-sync').start()

    def start_background_model_watcher(self, interval_s: float = 60.0) -> None:
        """Gentle 60s idle watcher so newly downloaded/deleted TiinyOS models auto-sync into WebApp & TUI."""
        if not self.enable_auto_cap_sync:
            return

        def _loop() -> None:
            # Short initial delay after gateway boot so server socket is already serving /catalog
            if self._stop_event.wait(5.0):
                return
            while not self._stop_event.is_set():
                try:
                    with self.state_lock:
                        busy = self.active or self.queued > 0
                    if not busy:
                        self.fetch_live_catalog_and_models()
                except Exception:
                    pass
                if self._stop_event.wait(interval_s):
                    break

        threading.Thread(target=_loop, daemon=True, name='tiiny-model-watcher').start()

    def get_effective_gateway_settings(self) -> tuple[float, float, str, float]:
        """Return live `(chat_limit_percent, image_limit_percent, residency_mode, image_timeout_s)`, hot-reloading with zero restart."""
        with self._limits_lock:
            try:
                st = self.profile_path.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig == self._limits_stat:
                    return (
                        self._cached_limits[0],
                        self._cached_limits[1],
                        self._cached_residency_mode,
                        self._cached_image_timeout_s,
                    )
                raw = json.loads(self.profile_path.read_text(encoding='utf-8'))
                gw = raw.get('gateway_settings') if isinstance(raw, dict) else None
                chat_lim = self.npu_limit
                img_lim = self.image_npu_limit
                res_mode = 'multi_fit'
                img_to = 1500.0
                ext_pol = 'notify_fast'
                if isinstance(gw, dict):
                    c = gw.get('npu_chat_limit_percent')
                    if isinstance(c, (int, float)) and not isinstance(c, bool) and 50.0 <= float(c) <= 100.0:
                        chat_lim = round(float(c), 1)
                    i = gw.get('npu_image_limit_percent')
                    if isinstance(i, (int, float)) and not isinstance(i, bool) and 50.0 <= float(i) <= 100.0:
                        img_lim = round(float(i), 1)
                    rm = str(gw.get('residency_mode') or '').strip().lower()
                    if rm in ('multi_fit', 'single_model'):
                        res_mode = rm
                    ito = gw.get('image_generation_timeout_seconds')
                    if isinstance(ito, (int, float)) and not isinstance(ito, bool) and 120.0 <= float(ito) <= 3600.0:
                        img_to = float(int(round(float(ito))))
                    ep = str(gw.get('external_busy_policy') or '').strip().lower()
                    if ep in ('notify_fast', 'wait_queue'):
                        ext_pol = ep
                if (chat_lim, img_lim) != self._cached_limits:
                    LOG.info('Applied live NPU limits: chat=%.1f%% image=%.1f%%', chat_lim, img_lim)
                if res_mode != self._cached_residency_mode:
                    LOG.info('Applied live NPU residency mode: %s', res_mode)
                if img_to != self._cached_image_timeout_s:
                    LOG.info('Applied live image generation timeout: %.0fs', img_to)
                if ext_pol != self._cached_external_busy_policy:
                    LOG.info('Applied live external busy policy: %s', ext_pol)
                self._cached_limits = (chat_lim, img_lim)
                self._cached_residency_mode = res_mode
                self._cached_image_timeout_s = img_to
                self._cached_external_busy_policy = ext_pol
                self._limits_stat = sig
                return chat_lim, img_lim, res_mode, img_to
            except FileNotFoundError:
                self._limits_stat = None
                self._cached_limits = (self.npu_limit, self.image_npu_limit)
                self._cached_residency_mode = 'multi_fit'
                self._cached_image_timeout_s = 1500.0
                self._cached_external_busy_policy = 'notify_fast'
                return self.npu_limit, self.image_npu_limit, 'multi_fit', 1500.0
            except Exception:
                return (
                    self._cached_limits[0],
                    self._cached_limits[1],
                    self._cached_residency_mode,
                    self._cached_image_timeout_s,
                )

    def get_effective_npu_limits(self) -> tuple[float, float]:
        """Return live `(chat_limit_percent, image_limit_percent)`, auto-reloading from profile store with zero restart."""
        chat_lim, img_lim, _, _ = self.get_effective_gateway_settings()
        return chat_lim, img_lim

    def get_effective_external_busy_policy(self) -> str:
        self.get_effective_gateway_settings()
        with self._limits_lock:
            return self._cached_external_busy_policy

    def set_live_progress(
        self,
        phase: str,
        model: str,
        *,
        percent: float | None = None,
        message: str = '',
    ) -> None:
        now = time.time()
        with self.state_lock:
            prev_started = (
                self.live_progress.get('started_at')
                if isinstance(self.live_progress, dict)
                and self.live_progress.get('phase') == phase
                and self.live_progress.get('model') == model
                else now
            )
            pct_val = round(max(0.0, min(100.0, float(percent))), 1) if isinstance(percent, (int, float)) else None
            self.live_progress = {
                'active': True,
                'phase': str(phase),
                'model': str(model),
                'percent': pct_val,
                'message': str(message or '')[:200],
                'started_at': prev_started,
                'updated_at': now,
            }

    def clear_live_progress(self) -> None:
        with self.state_lock:
            self.live_progress = None

    def fetch_device_firmware_version(self) -> str | None:
        """Fetch Tiiny Pocket Lab firmware/service version from `/upgrade/api/v2/device` (5-min TTL cache)."""
        now = time.monotonic()
        with self._fw_lock:
            if self._fw_fetched_at > 0 and (now - self._fw_fetched_at) < 300.0:
                return self._fw_version
        ver: str | None = None
        try:
            code, raw = self.upstream_json('/upgrade/api/v2/device', timeout_s=2.0)
            if code == 200 and isinstance(raw, dict):
                data = raw.get('data') if isinstance(raw.get('data'), dict) else raw
                vers = data.get('versions') if isinstance(data.get('versions'), dict) else {}
                cur = str(vers.get('current') or '').strip()
                if cur:
                    ver = cur
        except Exception:
            ver = None
        with self._fw_lock:
            self._fw_fetched_at = time.monotonic()
            if ver:
                self._fw_version = ver
            return self._fw_version

    def fetch_device_storage(self) -> dict[str, Any] | None:
        """Fetch Tiiny Pocket Lab storage stats from `/api/v1/sys/storage` (60s TTL cache)."""
        now = time.monotonic()
        with self._storage_lock:
            if self._storage_fetched_at > 0 and (now - self._storage_fetched_at) < 60.0:
                return self._storage_cache
        storage: dict[str, Any] | None = None
        try:
            code, raw = self.upstream_json('/api/v1/sys/storage', timeout_s=2.5)
            if code == 200 and isinstance(raw, dict):
                data = raw.get('data') if isinstance(raw.get('data'), dict) else raw
                total_b = data.get('total_bytes')
                used_b = data.get('used_bytes')
                rem_b = data.get('remaining_bytes')
                if isinstance(total_b, (int, float)) and total_b > 0 and isinstance(used_b, (int, float)):
                    gib = 1024.0 ** 3
                    free_b = rem_b if isinstance(rem_b, (int, float)) else max(0.0, float(total_b) - float(used_b))
                    storage = {
                        'used_gb': round(float(used_b) / gib, 1),
                        'total_gb': round(float(total_b) / gib, 1),
                        'free_gb': round(float(free_b) / gib, 1),
                        'used_percent': round(100.0 * float(used_b) / float(total_b), 1),
                    }
        except Exception:
            storage = None
        with self._storage_lock:
            self._storage_fetched_at = time.monotonic()
            if storage is not None:
                self._storage_cache = storage
            return self._storage_cache

    @staticmethod
    def _parse_active_occupants(raw_occ: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not isinstance(raw_occ, list):
            return out
        for entry in raw_occ:
            if not isinstance(entry, dict):
                continue
            app_id = str(entry.get('app_id') or 'External').strip() or 'External'
            act_models = entry.get('activate_model')
            if not isinstance(act_models, list):
                continue
            for am in act_models:
                if not isinstance(am, dict):
                    continue
                req_cnt = int(am.get('active_request_count') or 0)
                tasks = am.get('active_tasks') if isinstance(am.get('active_tasks'), list) else []
                if req_cnt <= 0 and not tasks:
                    continue
                mname = str(am.get('model_name') or am.get('model_id') or '').strip()
                t0 = tasks[0] if (tasks and isinstance(tasks[0], dict)) else {}
                modality = str(t0.get('modality') or '').strip() or 'inference'
                disp = str(t0.get('display_type') or t0.get('app_id') or app_id).strip() or app_id
                started = t0.get('started_at') if isinstance(t0.get('started_at'), (int, float)) else am.get('started_at')
                out.append({
                    'app_id': app_id,
                    'display_type': disp,
                    'model_name': mname,
                    'modality': modality,
                    'active_request_count': max(req_cnt, len(tasks)),
                    'started_at': float(started) if isinstance(started, (int, float)) else None,
                })
        return out

    def _find_tiiny_cli(self) -> str | None:
        found = shutil.which('tiiny')
        if found:
            return found
        home = Path.home()
        for c in (home / '.local/tiiny/bin/tiiny', home / '.local/bin/tiiny', home / '.tiiny/bin/tiiny'):
            if c.is_file() and os.access(c, os.X_OK):
                return str(c)
        return None

    def maybe_unlock_device_on_502(self) -> bool:
        """Attempt non-interactive `tiiny login` once per 60s when Tiiny returns HTTP 502 after reboot."""
        now = time.monotonic()
        with self._unlock_lock:
            if (now - self._last_unlock_at) < 60.0:
                return False
            self._last_unlock_at = now
        cli = self._find_tiiny_cli()
        if not cli:
            return False
        try:
            LOG.info('Upstream returned HTTP 502; attempting automatic `tiiny login` device unlock...')
            p = subprocess.run(
                [cli, 'login'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=20.0,
            )
            if p.returncode == 0:
                LOG.info('Automatic `tiiny login` unlock succeeded.')
                return True
            LOG.warning('Automatic `tiiny login` exited with code %d', p.returncode)
        except Exception as exc:
            LOG.warning('Automatic `tiiny login` unlock failed: %s', type(exc).__name__)
        return False

    def auth_ok(self, auth_header: str | None) -> bool:
        if not self.client_keys:
            return True
        if not auth_header or not auth_header.startswith('Bearer '):
            return False
        token = auth_header[7:].strip()
        return any(hmac.compare_digest(token, k) for k in self.client_keys)

    def fetch_hardware_telemetry(self, *, force: bool = False) -> dict[str, Any] | None:
        """Fetch live sanitized hardware metrics and active NPU occupants from `/api/v1/npu/status` (2.5s TTL cache)."""
        now = time.monotonic()
        if not force:
            with self._hw_lock:
                if (now - self._hw_fetched_at) < 2.5:
                    return self._hw_cache
        telemetry: dict[str, Any] | None = None
        occupants: list[dict[str, Any]] = []
        try:
            code, raw = self.upstream_json('/api/v1/npu/status', timeout_s=2.5)
            if code == 200 and isinstance(raw, dict):
                devs = raw.get('devices') or []
                d0 = devs[0] if (isinstance(devs, list) and devs and isinstance(devs[0], dict)) else {}
                util = d0.get('util_percent')
                mem_used = d0.get('mem_used_mb')
                mem_total = d0.get('mem_total_mb')
                mem_pct = None
                if isinstance(mem_used, (int, float)) and isinstance(mem_total, (int, float)) and mem_total > 0:
                    mem_pct = round(100.0 * float(mem_used) / float(mem_total), 1)
                cpu_obj = raw.get('cpu') if isinstance(raw.get('cpu'), dict) else {}
                sys_mem_obj = raw.get('memory') if isinstance(raw.get('memory'), dict) else {}
                npu_obj = raw.get('npu') if isinstance(raw.get('npu'), dict) else {}
                occupants = self._parse_active_occupants(raw.get('occupants'))
                telemetry = {
                    'hm_smi_available': bool(raw.get('hm_smi_available')),
                    'util_percent': round(float(util), 1) if isinstance(util, (int, float)) else None,
                    'mem_used_mb': round(float(mem_used), 1) if isinstance(mem_used, (int, float)) else None,
                    'mem_total_mb': round(float(mem_total), 1) if isinstance(mem_total, (int, float)) else None,
                    'mem_percent': mem_pct,
                    'temp_c': d0.get('temp_c') if isinstance(d0.get('temp_c'), (int, float)) else None,
                    'power_w': d0.get('power_w') if isinstance(d0.get('power_w'), (int, float)) else None,
                    'device_model': str(d0.get('model') or '') or None,
                    'cpu_percent': round(float(cpu_obj['total_percent']), 1) if isinstance(cpu_obj.get('total_percent'), (int, float)) else None,
                    'sys_mem_percent': round(float(sys_mem_obj['usage_percent']), 1) if isinstance(sys_mem_obj.get('usage_percent'), (int, float)) else None,
                    'npu_status': str(npu_obj.get('status') or '') or None,
                    'storage': self.fetch_device_storage(),
                }
        except Exception:
            telemetry = None
            occupants = []
        with self._hw_lock:
            self._hw_fetched_at = time.monotonic()
            self._hw_cache = telemetry
            self._occ_cache = occupants
        return telemetry

    def get_external_occupants(self, *, fresh: bool = False) -> list[dict[str, Any]]:
        if fresh:
            self.fetch_hardware_telemetry(force=True)
        with self._hw_lock:
            return list(self._occ_cache)

    def health_dict(self) -> dict[str, Any]:
        chat_lim, img_lim, res_mode, img_to = self.get_effective_gateway_settings()
        ext_pol = self.get_effective_external_busy_policy()
        hw = self.fetch_hardware_telemetry()
        fw = self.fetch_device_firmware_version()
        with self._hw_lock:
            occ_snapshot = list(self._occ_cache)
        with self.state_lock:
            ext_occ = [] if self.active else occ_snapshot
            lp = dict(self.live_progress) if isinstance(self.live_progress, dict) else None
            return {
                'ok': True,
                'version': VERSION,
                'portable_version': PORTABLE_TAG,
                'device_firmware_version': fw,
                'residency_mode': res_mode,
                'phase': self.phase,
                'active': self.active,
                'queued': self.queued,
                'request_id': self.request_id,
                'uncertain': self.uncertain,
                'external_busy': bool(ext_occ),
                'external_occupants': ext_occ,
                'external_busy_policy': ext_pol,
                'live_progress': lp,
                'npu_limit_percent': chat_lim,
                'external_wait_seconds': 300,
                'image_npu_limit_percent': img_lim,
                'heavy_image_npu_limit_percent': img_lim,
                'image_timeout_seconds': int(img_to),
                'heavy_image_settle_seconds': 10.0,
                'media_cleanup_settle_seconds': 12.0,
                'media_lifecycle': 'release_request_owned_after_success',
                'hardware': hw,
            }

    def upstream_json(self, path: str, *, payload: dict[str, Any] | None = None, timeout_s: float = 30.0, _retried_unlock: bool = False) -> tuple[int, Any]:
        url = self.device_url + path
        headers = {'Accept': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        data = None
        method = 'GET'
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
            method = 'POST'
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                raw = resp.read(MAX_REQ_BYTES + 1)
                return resp.status, (json.loads(raw.decode('utf-8')) if raw else {})
        except urllib.error.HTTPError as exc:
            if exc.code == 502 and not _retried_unlock and self.maybe_unlock_device_on_502():
                return self.upstream_json(path, payload=payload, timeout_s=timeout_s, _retried_unlock=True)
            raw = exc.read(65536)
            try:
                body = json.loads(raw.decode('utf-8', errors='replace'))
            except Exception:
                body = {'error': {'message': raw.decode('utf-8', errors='replace')}}
            return exc.code, body

    def upstream_json_cancellable(
        self,
        path: str,
        *,
        payload: dict[str, Any],
        timeout_s: float = 240.0,
        client_sock: Any = None,
        model_id: str = '',
        _retried_unlock: bool = False,
    ) -> tuple[int, Any, bool]:
        """POST JSON upstream while polling `client_sock` for disconnects so cancelled chats free NPU immediately.

        Returns `(http_status, body_obj, aborted_or_timed_out)`.
        """
        u = urllib.parse.urlsplit(self.device_url)
        conn_cls = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
        conn = conn_cls(u.hostname, u.port or (443 if u.scheme == 'https' else 80), timeout=timeout_s)
        raw_req = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        hdrs = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self.api_key:
            hdrs['Authorization'] = f'Bearer {self.api_key}'

        done = threading.Event()
        result: dict[str, Any] = {}

        def _worker() -> None:
            try:
                conn.request('POST', path, body=raw_req, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read(MAX_REQ_BYTES + 1)
                try:
                    parsed = json.loads(raw.decode('utf-8', errors='replace')) if raw else {}
                except Exception:
                    parsed = {'error': {'message': raw.decode('utf-8', errors='replace')[:500]}}
                result['status'] = resp.status
                result['body'] = parsed
            except Exception as exc:
                result['exc'] = exc
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
                done.set()

        t = threading.Thread(target=_worker, daemon=True, name='tiiny-upstream-req')
        t.start()

        deadline = time.monotonic() + float(timeout_s)
        while not done.wait(0.4):
            if _client_disconnected(client_sock):
                LOG.warning('Client disconnected during %s (%s); aborting upstream request to free NPU!', path, model_id or '?')
                try:
                    conn.close()
                except Exception:
                    pass
                return 499, {'error': {'message': 'Client cancelled request'}}, True
            if time.monotonic() >= deadline:
                LOG.warning('Upstream %s (%s) timed out after %.0fs; aborting to free NPU!', path, model_id or '?', timeout_s)
                try:
                    conn.close()
                except Exception:
                    pass
                return 504, {'error': {'message': f'Upstream Tiiny request timed out after {int(timeout_s)}s'}}, True

        if 'exc' in result:
            exc = result['exc']
            if isinstance(exc, TimeoutError):
                return 504, {'error': {'message': f'Upstream Tiiny request timed out after {int(timeout_s)}s'}}, True
            raise exc
        status = int(result.get('status') or 502)
        body = result.get('body')
        if status == 502 and not _retried_unlock and self.maybe_unlock_device_on_502():
            return self.upstream_json_cancellable(
                path,
                payload=payload,
                timeout_s=timeout_s,
                client_sock=client_sock,
                model_id=model_id,
                _retried_unlock=True,
            )
        return status, body, False

    def _running_instances(self) -> list[dict[str, Any]]:
        code, resp = self.upstream_json('/api/v1/models/running', timeout_s=10.0)
        if code != 200 or not isinstance(resp, dict):
            return []
        rows = ((resp.get('instances') or {}).get('running')) or resp.get('running') or []
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def _running_model_ids(self) -> set[str]:
        out: set[str] = set()
        for r in self._running_instances():
            mid = r.get('model_id') or r.get('id')
            if isinstance(mid, str) and mid:
                out.add(mid)
        return out

    def is_ephemeral_media_model(self, model_id: str, path: str) -> bool:
        """True for image generation models and prompt enhancers (PE-T2I/PE-I2I) that should be unloaded after use."""
        if path == '/v1/images/generations':
            return True
        low = (model_id or '').lower()
        return 'pe-t2i' in low or 'pe-i2i' in low

    def stop_model_quiet(self, model_id: str, *, wait_s: float = 10.0) -> bool:
        """Stop a model on TiinyOS and wait briefly until it clears `/api/v1/models/running`."""
        if not model_id:
            return True
        try:
            enc = urllib.parse.quote(model_id, safe='')
            self.upstream_json(f'/api/v1/models/{enc}/stop', payload={'model_id': model_id}, timeout_s=20.0)
        except Exception as exc:
            LOG.debug('Quiet stop for %s skipped: %s', model_id, type(exc).__name__)
            return False
        if wait_s <= 0:
            return True
        deadline = time.monotonic() + float(wait_s)
        while time.monotonic() < deadline:
            try:
                if model_id not in self._running_model_ids():
                    LOG.info('Released Tiiny model from NPU: %s', model_id)
                    return True
            except Exception:
                break
            time.sleep(0.35)
        return model_id not in self._running_model_ids()

    def _select_npu_eviction_victims(
        self,
        *,
        running_rows: list[dict[str, Any]],
        npu_by_id: dict[str, float],
        target_model: str,
        target_npu: float,
        budget_limit: float,
        residency_mode: str = 'multi_fit',
    ) -> list[str]:
        """Select resident models to evict: ALL others in single_model mode, or minimal LRU in multi_fit."""
        entries: list[tuple[float, float, str]] = []
        total_used = 0.0
        for row in running_rows:
            mid = row.get('model_id') or row.get('id')
            if not isinstance(mid, str) or not mid or mid == target_model:
                continue
            row_npu = row.get('npu_usage')
            if not isinstance(row_npu, (int, float)):
                row_npu = npu_by_id.get(mid, 0.0)
            npu_val = float(row_npu or 0.0)
            total_used += npu_val
            last_ts = float(row.get('last_inference_time') or 0.0)
            entries.append((last_ts, -npu_val, mid))

        if residency_mode == 'single_model':
            entries.sort()
            return [mid for _, _, mid in entries]

        if (total_used + target_npu) <= budget_limit:
            return []

        # Evict oldest-used (LRU) first, breaking ties by largest NPU footprint
        entries.sort()
        victims: list[str] = []
        remaining = total_used
        for _, neg_npu, mid in entries:
            victims.append(mid)
            remaining -= (-neg_npu)
            if (remaining + target_npu) <= budget_limit:
                break
        return victims

    def _evict_models_sync(self, victims: list[str], *, wait_s: float = 20.0) -> None:
        if not victims:
            return
        for v in victims:
            self.stop_model_quiet(v, wait_s=0.0)
        evict_deadline = time.monotonic() + float(wait_s)
        while time.monotonic() < evict_deadline:
            if not (self._running_model_ids() & set(victims)):
                break
            time.sleep(0.4)

    def ensure_model_loaded(
        self,
        model_id: str,
        *,
        is_image: bool = False,
        no_eviction: bool = False,
    ) -> tuple[bool, bool, int, str]:
        """Ensure an installed Tiiny model is loaded on NPU while enforcing residency_mode and NPU ceilings.

        Returns `(ok, launched_by_us, error_http_status, error_message)`.
        """
        if not model_id or model_id == 'default':
            return True, False, 200, ''

        chat_lim, img_lim, residency_mode, _ = self.get_effective_gateway_settings()

        # Fast path: already running in NPU (still evict other models if single_model mode is active!)
        running_rows = self._running_instances()
        running_ids = {
            (r.get('model_id') or r.get('id'))
            for r in running_rows
            if isinstance(r.get('model_id') or r.get('id'), str)
        }
        if model_id in running_ids:
            if residency_mode == 'single_model' and not no_eviction:
                others = sorted(m for m in running_ids if m != model_id)
                if others:
                    LOG.info(
                        'Evicting other resident model(s) %s (single_model mode) while keeping %s active...',
                        others,
                        model_id,
                    )
                    self._evict_models_sync(others, wait_s=20.0)
            return True, False, 200, ''

        # Check whether the model is actually installed on this Tiiny device and collect NPU footprints
        mcode, mgmt = self.upstream_json('/api/v1/models', timeout_s=15.0)
        if mcode != 200:
            return False, False, 502, f'Could not query Tiiny models (HTTP {mcode}).'
        raw_list = (mgmt.get('models') or mgmt.get('data') or []) if isinstance(mgmt, dict) else (mgmt if isinstance(mgmt, list) else [])
        installed_row = None
        npu_by_id: dict[str, float] = {}
        for r in raw_list:
            if not isinstance(r, dict):
                continue
            rmid = r.get('model_id') or r.get('id')
            if isinstance(rmid, str) and isinstance(r.get('npu_usage'), (int, float)):
                npu_by_id[rmid] = float(r['npu_usage'])
            if rmid == model_id:
                installed_row = r
        if installed_row is None:
            return False, False, 404, f'Model "{model_id}" is not installed on Tiiny Pocket Lab.'
        st = str(installed_row.get('status') or '').lower()
        if st not in ('downloaded', 'running', 'loaded', 'ready'):
            return False, False, 409, f'Model "{model_id}" is not ready (status={st}).'

        target_npu = float(npu_by_id.get(model_id, 0.0))
        # Use live user-configurable NPU ceilings (defaults: 95% chat, 85% image for VAE/activation headroom)
        budget_limit = img_lim if is_image else chat_lim

        # 1. Enforce residency_mode (`single_model` evicts ALL others) and strict Gateway NPU ceilings
        victims = self._select_npu_eviction_victims(
            running_rows=running_rows,
            npu_by_id=npu_by_id,
            target_model=model_id,
            target_npu=target_npu,
            budget_limit=budget_limit,
            residency_mode=residency_mode,
        )

        # 2. Also union with TiinyOS's own unload_candidate recommendation if any
        enc = urllib.parse.quote(model_id, safe='')
        ucode, uinfo = self.upstream_json(f'/api/v1/models/{enc}/unload_candidate', timeout_s=15.0)
        if ucode == 200 and isinstance(uinfo, dict) and uinfo.get('unload_required'):
            for v in (uinfo.get('model_id') or []):
                if isinstance(v, str) and v and v not in victims:
                    victims.append(v)

        if victims:
            if no_eviction:
                return False, False, 409, f'Model "{model_id}" requires evicting {victims} (mode={residency_mode}, limit {budget_limit}%), blocked by no-eviction-v1.'
            if residency_mode == 'single_model':
                LOG.info('Evicting resident model(s) %s (single_model mode) for %s (%.1f%%)...', victims, model_id, target_npu)
            else:
                LOG.info('Evicting resident model(s) %s to stay within %.1f%% NPU ceiling for %s (%.1f%%)...', victims, budget_limit, model_id, target_npu)
            self._evict_models_sync(victims, wait_s=20.0)

        LOG.info('Loading installed Tiiny model into NPU: %s (%.1f%%, ceiling %.1f%%)...', model_id, target_npu, budget_limit)
        self.set_live_progress('loading', model_id, 0.0, 'Starting model...')
        try:
            stream_ok, stream_err = self._launch_model_stream(enc, model_id, timeout_s=180.0)
            if not stream_ok:
                if stream_err:
                    LOG.debug('launch/stream fallback for %s (%s); using standard /launch', model_id, stream_err)
                lcode, lresp = self.upstream_json(f'/api/v1/models/{enc}/launch', payload={'model_id': model_id}, timeout_s=180.0)
                if lcode not in (200, 201, 202):
                    msg = (lresp.get('detail') or lresp.get('message') or str(lresp)) if isinstance(lresp, dict) else str(lresp)
                    return False, False, 502, f'Failed to launch model "{model_id}" (HTTP {lcode}): {msg[:300]}'

            # Wait until model appears in running list (usually instant right after /launch returns)
            deadline = time.monotonic() + 120.0
            while time.monotonic() < deadline:
                if model_id in self._running_model_ids():
                    self.set_live_progress('loading', model_id, 100.0, 'Model ready')
                    if is_image:
                        # Brief settle for freshly launched diffusion runtime before first inference
                        time.sleep(1.0)
                    LOG.info('Tiiny model ready in NPU: %s', model_id)
                    return True, True, 200, ''
                time.sleep(0.5)
            return False, True, 504, f'Timed out waiting for model "{model_id}" to become running on Tiiny NPU.'
        finally:
            self.clear_live_progress()

    def _launch_model_stream(self, enc_model_id: str, model_id: str, *, timeout_s: float = 180.0) -> tuple[bool, str]:
        """Try TiinyOS `POST /api/v1/models/{id}/launch/stream` SSE for live load %; returns `(ok, fallback_reason)`."""
        u = urllib.parse.urlsplit(self.device_url)
        conn_cls = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
        conn = conn_cls(u.hostname, u.port or (443 if u.scheme == 'https' else 80), timeout=timeout_s)
        hdrs = {'Content-Type': 'application/json', 'Accept': 'text/event-stream'}
        if self.api_key:
            hdrs['Authorization'] = f'Bearer {self.api_key}'
        body = json.dumps({'model_id': model_id}, ensure_ascii=False).encode('utf-8')
        try:
            conn.request('POST', f'/api/v1/models/{enc_model_id}/launch/stream', body=body, headers=hdrs)
            resp = conn.getresponse()
            if resp.status not in (200, 201, 202):
                return False, f'HTTP {resp.status}'
            cur_event = ''
            saw_done = False
            while True:
                raw_line = resp.readline(65536)
                if not raw_line:
                    break
                line = raw_line.decode('utf-8', errors='replace').strip()
                if not line:
                    continue
                if line.startswith('event:'):
                    cur_event = line[6:].strip().lower()
                    continue
                if line.startswith('data:'):
                    payload_txt = line[5:].strip()
                    if not payload_txt or payload_txt == '[DONE]':
                        saw_done = True
                        continue
                    try:
                        obj = json.loads(payload_txt)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    pct = obj.get('progress')
                    if not isinstance(pct, (int, float)) and isinstance(obj.get('result'), dict):
                        pct = obj['result'].get('progress')
                    msg = str(obj.get('startup_message') or obj.get('stage') or obj.get('status') or '').strip()
                    if isinstance(pct, (int, float)):
                        self.set_live_progress('loading', model_id, float(pct), msg or 'Loading model...')
                    elif msg:
                        self.set_live_progress('loading', model_id, None, msg)
                    if cur_event == 'error' or str(obj.get('status') or '').lower() == 'error':
                        return False, str(obj.get('message') or obj.get('error') or 'stream error')
                    if cur_event == 'done' or str(obj.get('status') or '').lower() == 'running':
                        saw_done = True
            return (True, '') if saw_done else (False, 'incomplete_stream')
        except Exception as exc:
            return False, type(exc).__name__
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def upstream_image_stream_cancellable(
        self,
        *,
        payload: dict[str, Any],
        timeout_s: float = 1500.0,
        client_sock: Any = None,
        model_id: str = '',
    ) -> tuple[int, Any, bool]:
        """Try TiinyOS `POST /v1/image/generate/stream` for live render % with automatic fallback to `/v1/images/generations`."""
        u = urllib.parse.urlsplit(self.device_url)
        conn_cls = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
        conn = conn_cls(u.hostname, u.port or (443 if u.scheme == 'https' else 80), timeout=timeout_s)
        raw_req = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        hdrs = {'Content-Type': 'application/json', 'Accept': 'text/event-stream'}
        if self.api_key:
            hdrs['Authorization'] = f'Bearer {self.api_key}'

        self.set_live_progress('image', model_id or 'image', 0.0, 'Rendering image...')
        done = threading.Event()
        result: dict[str, Any] = {}

        def _worker() -> None:
            try:
                conn.request('POST', '/v1/image/generate/stream', body=raw_req, headers=hdrs)
                resp = conn.getresponse()
                if resp.status in (404, 405, 501):
                    result['fallback'] = f'HTTP {resp.status}'
                    return
                if resp.status != 200:
                    raw = resp.read(65536).decode('utf-8', errors='replace')
                    try:
                        parsed = json.loads(raw) if raw else {}
                    except Exception:
                        parsed = {'error': {'message': raw[:500]}}
                    result['status'] = resp.status
                    result['body'] = parsed
                    return
                ct = (resp.getheader('Content-Type') or '').lower()
                if 'application/json' in ct:
                    raw = resp.read(MAX_REQ_BYTES + 1).decode('utf-8', errors='replace')
                    result['status'] = 200
                    result['body'] = json.loads(raw) if raw else {}
                    return
                final_obj: Any = None
                while True:
                    raw_line = resp.readline(MAX_REQ_BYTES + 1)
                    if not raw_line:
                        break
                    line = raw_line.decode('utf-8', errors='replace').strip()
                    if not line.startswith('data:'):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == '[DONE]':
                        continue
                    try:
                        obj = json.loads(data_str)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    # Extract live render percentage from common Tiiny SSE shapes
                    pct = obj.get('progress')
                    if not isinstance(pct, (int, float)):
                        pct = obj.get('percent')
                    if isinstance(pct, (int, float)):
                        pct_val = float(pct) * 100.0 if 0.0 < float(pct) <= 1.0 and obj.get('progress') is not None else float(pct)
                    elif isinstance(obj.get('step'), (int, float)) and isinstance(obj.get('total_steps'), (int, float)) and obj['total_steps'] > 0:
                        pct_val = 100.0 * float(obj['step']) / float(obj['total_steps'])
                    else:
                        pct_val = None
                    msg = str(obj.get('message') or obj.get('stage') or obj.get('status') or '').strip()
                    if pct_val is not None or msg:
                        self.set_live_progress('image', model_id or 'image', pct_val, msg or 'Rendering image...')
                    if isinstance(obj.get('data'), list) and obj['data']:
                        final_obj = obj
                    elif isinstance(obj.get('result'), dict) and isinstance(obj['result'].get('data'), list):
                        final_obj = obj['result']
                    elif isinstance(obj.get('error'), (dict, str)) and not final_obj:
                        result['status'] = 500
                        result['body'] = obj if isinstance(obj.get('error'), dict) else {'error': {'message': str(obj.get('error'))}}
                if final_obj is not None:
                    result['status'] = 200
                    result['body'] = final_obj
                elif 'status' not in result:
                    result['fallback'] = 'no_image_data_in_stream'
            except Exception as exc:
                result['exc'] = exc
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
                done.set()

        t = threading.Thread(target=_worker, daemon=True, name='tiiny-image-stream')
        t.start()

        aborted = False
        deadline = time.monotonic() + float(timeout_s)
        try:
            while not done.wait(0.4):
                if _client_disconnected(client_sock):
                    aborted = True
                    LOG.warning('Client disconnected during streaming image gen (%s); aborting upstream!', model_id or '?')
                    try:
                        up_sock = getattr(conn, 'sock', None)
                        if up_sock is not None:
                            try:
                                up_sock.shutdown(socket.SHUT_RDWR)
                            except Exception:
                                pass
                        conn.close()
                    except Exception:
                        pass
                    return 499, {'error': {'message': 'Client disconnected'}}, True
                if time.monotonic() >= deadline:
                    aborted = True
                    try:
                        conn.close()
                    except Exception:
                        pass
                    return 504, {'error': {'message': f'Image generation timed out after {int(timeout_s)}s'}}, True
        finally:
            self.clear_live_progress()

        if result.get('fallback'):
            LOG.debug('image/generate/stream fallback (%s); using standard /v1/images/generations', result['fallback'])
            return self.upstream_json_cancellable(
                '/v1/images/generations',
                payload=payload,
                timeout_s=timeout_s,
                client_sock=client_sock,
                model_id=model_id,
            )
        if 'exc' in result:
            LOG.debug('image/generate/stream error (%s); falling back to /v1/images/generations', type(result['exc']).__name__)
            return self.upstream_json_cancellable(
                '/v1/images/generations',
                payload=payload,
                timeout_s=timeout_s,
                client_sock=client_sock,
                model_id=model_id,
            )
        return int(result.get('status', 502)), result.get('body', {}), aborted

    def _build_thinking_modes(self, thinking_meta: Any) -> dict[str, Any]:
        modes: dict[str, dict[str, Any]] = {'default': {'wire_fields': {}}}
        if isinstance(thinking_meta, dict) and thinking_meta.get('supported'):
            if thinking_meta.get('toggleable'):
                modes['off'] = {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}}
                modes['on'] = {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}}
            elif thinking_meta.get('enabled_by_default'):
                modes['on'] = {'wire_fields': {}}
            for lvl in (thinking_meta.get('levels') or []):
                if isinstance(lvl, str) and lvl.strip():
                    modes[f'level:{lvl.strip()}'] = {'wire_fields': {'reasoning_effort': lvl.strip()}}
        else:
            modes['off'] = {'wire_fields': {}}
        return {'resolved_modes': modes}

    def fetch_live_catalog_and_models(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Query live Tiiny management + OpenAI endpoints and synthesize normalized v0.8.4 views."""
        _, mgmt_models = self.upstream_json('/api/v1/models', timeout_s=15.0)
        _, running_resp = self.upstream_json('/api/v1/models/running', timeout_s=10.0)
        _, oai_models = self.upstream_json('/v1/models', timeout_s=15.0)

        running_ids: set[str] = set()
        if isinstance(running_resp, dict):
            rows = ((running_resp.get('instances') or {}).get('running')) or running_resp.get('running') or []
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict):
                        mid = r.get('model_id') or r.get('id')
                        if isinstance(mid, str) and mid:
                            running_ids.add(mid)

        oai_by_id: dict[str, dict[str, Any]] = {}
        if isinstance(oai_models, dict) and isinstance(oai_models.get('data'), list):
            for r in oai_models['data']:
                if isinstance(r, dict) and isinstance(r.get('id'), str):
                    oai_by_id[r['id']] = r

        raw_list = []
        if isinstance(mgmt_models, dict):
            raw_list = mgmt_models.get('models') or mgmt_models.get('data') or []
        elif isinstance(mgmt_models, list):
            raw_list = mgmt_models

        cap_models: dict[str, dict[str, Any]] = {}
        installed_list: list[dict[str, Any]] = []
        oai_data_out: list[dict[str, Any]] = []

        for row in raw_list:
            if not isinstance(row, dict):
                continue
            mid = row.get('model_id') or row.get('id')
            if not isinstance(mid, str) or not mid:
                continue
            status = str(row.get('status') or 'downloaded').lower()
            if status not in ('downloaded', 'running', 'loaded', 'ready', 'loading', 'starting', 'stopping', 'unloading'):
                continue
            is_resident = mid in running_ids or status == 'running'
            npu_usage = row.get('npu_usage')
            mtype = str(row.get('type') or row.get('model_type') or '').lower()
            caps = {str(c).lower() for c in (row.get('capabilities') or []) if isinstance(c, str)}
            out_mod = str(row.get('output') or '').lower()
            low = mid.lower()

            routes: list[str] = []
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
            elif 'main' in caps or mid in oai_by_id or mtype in ('chat', 'llm', 'text', 'vlm', 'text generation', 'image-text-to-text', ''):
                routes = ['text', 'tool_use']

            oai_row = oai_by_id.get(mid) or {}
            ctx_tokens = (
                oai_row.get('context_window')
                or oai_row.get('context_length')
                or oai_row.get('max_model_len')
                or row.get('context_window')
                or row.get('context_length')
                or row.get('max_context_length')
            )
            if not isinstance(ctx_tokens, int) or ctx_tokens <= 0:
                # Parse declared context window from Model Store description (e.g. "256K tokens") before 128K fallback
                desc_txt = str(row.get('desc') or '')
                if '256k' in desc_txt.lower():
                    ctx_tokens = 262144
                elif '128k' in desc_txt.lower():
                    ctx_tokens = 131072
                elif '64k' in desc_txt.lower():
                    ctx_tokens = 65536
                elif '32k' in desc_txt.lower():
                    ctx_tokens = 32768
                else:
                    ctx_tokens = 131072

            raw_desc = str(row.get('desc') or '').strip()
            raw_type = str(row.get('type') or row.get('model_type') or '').strip()
            raw_params = str(row.get('params') or '').strip()
            raw_input = str(row.get('input') or '').strip()
            raw_output = str(row.get('output') or '').strip()
            raw_supported = [str(s).strip() for s in (row.get('supported') or []) if isinstance(s, str) and s.strip()]
            raw_image_size = str(row.get('image_size') or '').strip()
            raw_steps = row.get('steps')
            def_steps = int(raw_steps) if isinstance(raw_steps, int) and not isinstance(raw_steps, bool) and raw_steps > 0 else None
            raw_gs = row.get('guidance_scale')
            def_gs = float(raw_gs) if isinstance(raw_gs, (int, float)) and not isinstance(raw_gs, bool) else None
            raw_lt = row.get('load_time')
            load_time = float(raw_lt) if isinstance(raw_lt, (int, float)) and not isinstance(raw_lt, bool) and raw_lt >= 0 else None

            thinking = self._build_thinking_modes(oai_row.get('thinking') or row.get('thinking'))
            rec_core = {
                'model': mid,
                'schema': 1,
                'installed_ready': True,
                'status': 'running' if is_resident else 'downloaded',
                'resident': is_resident,
                'routes': routes,
                'npu_usage': float(npu_usage) if isinstance(npu_usage, (int, float)) else None,
                'thinking': thinking,
                'model_type': raw_type,
                'params': raw_params,
                'input': raw_input,
                'output': raw_output,
                'supported': raw_supported,
                'desc': raw_desc,
                'image_size': raw_image_size,
                'default_steps': def_steps,
                'default_guidance_scale': def_gs,
                'load_time': load_time,
                'execution_authorized': False,
                'requires_fresh_admission': True,
            }
            rec_core['revision'] = _sha256_json(rec_core)
            cap_models[mid] = rec_core
            installed_list.append({
                'id': mid,
                'model_id': mid,
                'status': rec_core['status'],
                'resident': is_resident,
                'npu_usage': rec_core['npu_usage'],
                'routes': routes,
                'type': raw_type,
                'params': raw_params,
                'supported': raw_supported,
                'desc': raw_desc,
                'image_size': raw_image_size,
                'default_steps': def_steps,
                'default_guidance_scale': def_gs,
                'load_time': load_time,
            })

            if 'text' in routes:
                bind_rev = _sha256_json({'model_id': mid, 'declared_tokens': ctx_tokens})
                entry = dict(oai_row)
                entry['id'] = mid
                entry['object'] = 'model'
                entry['resident'] = is_resident
                entry['context_window'] = ctx_tokens
                entry['context_length'] = ctx_tokens
                if raw_type:
                    entry['type'] = raw_type
                if raw_params:
                    entry['params'] = raw_params
                if raw_supported:
                    entry['supported'] = raw_supported
                if raw_desc:
                    entry['desc'] = raw_desc
                if rec_core['npu_usage'] is not None:
                    entry['npu_usage'] = rec_core['npu_usage']
                entry['tiiny_context'] = {
                    'schema': 1,
                    'model_id': mid,
                    'state': 'DECLARED',
                    'execution_authorized': False,
                    'binding_schema': 1,
                    'binding_revision': bind_rev,
                    'declared_tokens': ctx_tokens,
                    'management_reported_input_limit_tokens': ctx_tokens,
                }
                oai_data_out.append(entry)

        cat_rev = _sha256_json(cap_models)
        catalog_doc = {
            'schema': 1,
            'installed': installed_list,
            'tiiny_capabilities': {
                'schema': 1,
                'source': 'live_management',
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': cat_rev,
                'models': cap_models,
            },
        }
        models_doc = {
            'object': 'list',
            'data': sorted(oai_data_out, key=lambda x: x['id']),
        }
        self.maybe_schedule_capability_sync(cap_models, models_doc['data'])
        return catalog_doc, models_doc


def make_handler(rt: GatewayRuntime) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.info('%s - %s', self.address_string(), fmt % args)

        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(raw)

        def _require_auth(self) -> bool:
            if not rt.auth_ok(self.headers.get('Authorization')):
                self._send_json(401, {'error': {'message': 'Unauthorized', 'type': 'auth_error'}})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path == '/health':
                self._send_json(200, rt.health_dict())
                return
            if not self._require_auth():
                return
            try:
                if path == '/catalog':
                    cat, _ = rt.fetch_live_catalog_and_models()
                    self._send_json(200, cat)
                elif path == '/v1/models':
                    _, mods = rt.fetch_live_catalog_and_models()
                    self._send_json(200, mods)
                elif path == '/v1/tiiny/settlement-contract':
                    self._send_json(200, {
                        'schema': 4,
                        'enabled': True,
                        'journal_id': rt.journal.journal_id,
                    })
                elif path == '/v1/tiiny/placement-contract':
                    self._send_json(200, {
                        'schema': 1,
                        'policy': 'no-eviction-v1',
                        'header': 'X-Tiiny-Placement-Policy',
                    })
                elif path == '/v1/tiiny/settlement-receipt':
                    tok = self.headers.get('X-Tiiny-Operation-Id', '').strip()
                    proof = self.headers.get('X-Tiiny-Operation-Proof', '').strip()
                    ev = rt.journal.lookup(tok, proof) if tok and proof else None
                    if ev is None:
                        self._send_json(404, {'error': {'message': 'Receipt not found'}})
                    else:
                        self._send_json(200, ev)
                else:
                    self._send_json(404, {'error': {'message': f'Unknown route: {path}'}})
            except Exception as exc:
                LOG.warning('GET %s failed: %s', path, type(exc).__name__)
                self._send_json(502, {'error': {'message': f'Upstream Tiiny error: {type(exc).__name__}'}})

        def do_POST(self) -> None:  # noqa: N802
            if not self._require_auth():
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == '/v1/tiiny/settlement-ack':
                tok = self.headers.get('X-Tiiny-Operation-Id', '').strip()
                proof = self.headers.get('X-Tiiny-Operation-Proof', '').strip()
                rsha = self.headers.get('X-Tiiny-Receipt-SHA256', '').strip()
                ack = rt.journal.acknowledge(tok, proof, rsha) if (tok and proof and rsha) else None
                if ack is None:
                    self._send_json(409, {'error': {'message': 'Receipt not eligible for acknowledgement'}})
                else:
                    self._send_json(200, ack)
                return

            if path not in ('/v1/chat/completions', '/v1/images/generations'):
                self._send_json(404, {'error': {'message': f'Unknown route: {path}'}})
                return

            try:
                length = int(self.headers.get('Content-Length') or '0')
            except ValueError:
                self._send_json(400, {'error': {'message': 'Invalid Content-Length'}})
                return
            if length <= 0 or length > MAX_REQ_BYTES:
                self._send_json(413, {'error': {'message': 'Request body out of bounds'}})
                return

            raw_body = self.rfile.read(length)
            try:
                body = json.loads(raw_body.decode('utf-8'))
                if not isinstance(body, dict):
                    raise ValueError('Body must be JSON object')
            except Exception:
                self._send_json(400, {'error': {'message': 'Invalid JSON payload'}})
                return

            model_id = str(body.get('model') or '')
            # Belt-and-suspenders TiinyOS 0.1.62+ compatibility: top-level reasoning_effort="none"/"off"
            # cannot turn thinking off on Tiiny (causes HTTP 502 on Qwen4); translate to chat_template_kwargs.
            if path == '/v1/chat/completions':
                re_val = body.get('reasoning_effort')
                if isinstance(re_val, str) and re_val.strip().lower() in ('none', 'off'):
                    body.pop('reasoning_effort', None)
                    ctk = body.get('chat_template_kwargs') if isinstance(body.get('chat_template_kwargs'), dict) else {}
                    ctk.setdefault('enable_thinking', False)
                    body['chat_template_kwargs'] = ctk
                    raw_body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            op_token = self.headers.get('X-Tiiny-Operation-Id', '').strip()
            op_proof = self.headers.get('X-Tiiny-Operation-Proof', '').strip()
            track_receipt = bool(op_token and op_proof)
            if track_receipt:
                rt.journal.begin(op_token, op_proof, model_id)

            is_stream = bool(body.get('stream')) and path == '/v1/chat/completions'
            req_id = f'req.{secrets.token_hex(6)}'

            with rt.state_lock:
                rt.queued += 1
            try:
                with rt.npu_lock:
                    # Check whether Tiiny NPU is currently occupied by an external client (TiinyOS App, CLI, Blender, etc.)
                    ext_occ = rt.get_external_occupants(fresh=True)
                    if ext_occ:
                        ext_pol = rt.get_effective_external_busy_policy()
                        grace_s = 4.0 if ext_pol == 'notify_fast' else 300.0
                        wait_deadline = time.monotonic() + grace_s
                        while ext_occ and time.monotonic() < wait_deadline:
                            if _client_disconnected(self.connection):
                                with rt.state_lock:
                                    rt.queued = max(0, rt.queued - 1)
                                if track_receipt:
                                    rt.journal.settle(op_token, status='cancelled', http_status=499)
                                return
                            if ext_pol == 'wait_queue':
                                first = ext_occ[0]
                                rt.set_live_progress(
                                    'waiting_external',
                                    first.get('model_name') or first.get('app_id') or 'External',
                                    None,
                                    f"Waiting for external {first.get('display_type') or first.get('app_id')} task...",
                                )
                            time.sleep(0.5)
                            ext_occ = rt.get_external_occupants(fresh=True)
                        rt.clear_live_progress()
                        if ext_occ:
                            with rt.state_lock:
                                rt.queued = max(0, rt.queued - 1)
                            desc_parts = [
                                f"{o.get('display_type') or o.get('app_id') or 'External'}"
                                + (f" · {o['model_name']}" if o.get('model_name') else '')
                                + (f" ({o['modality']})" if o.get('modality') else '')
                                for o in ext_occ[:3]
                            ]
                            occ_summary = '; '.join(desc_parts)
                            busy_msg = (
                                f'Tiiny AI Pocket Lab is currently busy with an external task ({occ_summary}). '
                                'Please wait until it finishes or cancel the task in the other app, then try again.'
                            )
                            if track_receipt:
                                rt.journal.settle(op_token, status='settled', http_status=503)
                            self._send_json(503, {
                                'error': {
                                    'message': busy_msg,
                                    'type': 'tiiny_external_busy',
                                    'external_occupants': ext_occ,
                                }
                            })
                            return

                    with rt.state_lock:
                        rt.queued = max(0, rt.queued - 1)
                        rt.active = True
                        rt.phase = 'image' if path == '/v1/images/generations' else 'chat'
                        rt.request_id = req_id

                    launched_by_us = False
                    unload_after_hdr = self.headers.get('X-Tiiny-Unload-After', '').strip().lower() in ('1', 'true', 'yes')
                    ephemeral_media = rt.is_ephemeral_media_model(model_id, path) or unload_after_hdr
                    ephemeral_released = False
                    aborted_upstream = False
                    try:
                        no_evict = self.headers.get('X-Tiiny-Placement-Policy', '').strip() == 'no-eviction-v1'
                        ok_load, launched_by_us, err_code, err_msg = rt.ensure_model_loaded(
                            model_id,
                            is_image=(path == '/v1/images/generations'),
                            no_eviction=no_evict,
                        )
                        if not ok_load:
                            if track_receipt:
                                rt.journal.settle(op_token, status='settled', http_status=err_code)
                            self._send_json(err_code, {'error': {'message': err_msg, 'type': 'model_load_error'}})
                            return

                        if is_stream:
                            self._proxy_stream(path, raw_body)
                            if track_receipt:
                                rt.journal.settle(op_token, status='settled', http_status=200)
                        else:
                            # Image renders (especially 2K flux-3 or Qwen-Image-2.1) use the live user-configurable
                            # timeout (default 1500s / 25 min); client-disconnect detection still aborts in ~0.4s on Stop.
                            _, _, _, live_img_timeout = rt.get_effective_gateway_settings()
                            req_timeout = live_img_timeout if path == '/v1/images/generations' else 300.0
                            if path == '/v1/images/generations':
                                code, resp_obj, aborted_upstream = rt.upstream_image_stream_cancellable(
                                    payload=body,
                                    timeout_s=req_timeout,
                                    client_sock=self.connection,
                                    model_id=model_id,
                                )
                            else:
                                code, resp_obj, aborted_upstream = rt.upstream_json_cancellable(
                                    path,
                                    payload=body,
                                    timeout_s=req_timeout,
                                    client_sock=self.connection,
                                    model_id=model_id,
                                )
                            if (
                                not aborted_upstream
                                and path == '/v1/images/generations'
                                and launched_by_us
                                and code in (500, 502, 503)
                            ):
                                LOG.warning(
                                    'Cold-launched image model %s returned HTTP %d; retrying once after 2.5s settle...',
                                    model_id,
                                    code,
                                )
                                time.sleep(2.5)
                                code, resp_obj, aborted_upstream = rt.upstream_json_cancellable(
                                    path,
                                    payload=body,
                                    timeout_s=req_timeout,
                                    client_sock=self.connection,
                                    model_id=model_id,
                                )
                            # Release ephemeral image / prompt-enhancer models BEFORE returning HTTP 200
                            # (or force-stop them immediately if the client cancelled or upstream timed out!)
                            if ephemeral_media and (launched_by_us or aborted_upstream):
                                rt.stop_model_quiet(model_id, wait_s=12.0)
                                ephemeral_released = True
                            if track_receipt:
                                rt.journal.settle(
                                    op_token,
                                    status=('cancelled' if aborted_upstream else 'settled'),
                                    http_status=code,
                                )
                            if code != 499:
                                self._send_json(code, resp_obj)
                    finally:
                        if ephemeral_media and (launched_by_us or aborted_upstream) and not ephemeral_released:
                            rt.stop_model_quiet(model_id, wait_s=10.0)
                        with rt.state_lock:
                            rt.active = False
                            rt.phase = 'idle'
                            rt.request_id = None
            except Exception as exc:
                if track_receipt:
                    rt.journal.settle(op_token, status='cancelled', http_status=502)
                LOG.warning('POST %s failed: %s', path, type(exc).__name__)
                try:
                    self._send_json(502, {'error': {'message': f'Upstream Tiiny error: {type(exc).__name__}'}})
                except Exception:
                    pass

        def _proxy_stream(self, path: str, raw_body: bytes, *, _retried_unlock: bool = False) -> None:
            u = urllib.parse.urlsplit(rt.device_url)
            conn_cls = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
            conn = conn_cls(u.hostname, u.port or (443 if u.scheme == 'https' else 80), timeout=600.0)
            hdrs = {'Content-Type': 'application/json', 'Accept': 'text/event-stream'}
            if rt.api_key:
                hdrs['Authorization'] = f'Bearer {rt.api_key}'
            stream_done = threading.Event()
            client_aborted = threading.Event()

            def _watch_client() -> None:
                while not stream_done.wait(0.4):
                    if _client_disconnected(self.connection):
                        client_aborted.set()
                        LOG.warning('Client disconnected during streaming %s; aborting upstream to free NPU!', path)
                        try:
                            up_sock = getattr(conn, 'sock', None)
                            if up_sock is not None:
                                try:
                                    up_sock.shutdown(socket.SHUT_RDWR)
                                except Exception:
                                    pass
                            conn.close()
                        except Exception:
                            pass
                        return

            watcher = threading.Thread(target=_watch_client, daemon=True, name='tiiny-stream-watch')
            watcher.start()
            try:
                conn.request('POST', path, body=raw_body, headers=hdrs)
                up = conn.getresponse()
                if up.status == 502 and not _retried_unlock and rt.maybe_unlock_device_on_502():
                    stream_done.set()
                    conn.close()
                    self._proxy_stream(path, raw_body, _retried_unlock=True)
                    return
                self.send_response(up.status)
                self.send_header('Content-Type', up.getheader('Content-Type', 'text/event-stream'))
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Connection', 'close')
                self.end_headers()
                while True:
                    chunk = up.read(4096)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except Exception:
                if client_aborted.is_set():
                    return
                raise
            finally:
                stream_done.set()
                try:
                    conn.close()
                except Exception:
                    pass

    return Handler


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding='utf-8').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            k, v = line.split('=', 1)
            out[k.strip()] = v.strip().strip('\'"')
    return out


def main() -> int:
    home = Path(os.environ.get('HERMES_HOME') or (Path.home() / '.hermes'))
    env_vals = _load_env_file(home / '.env')
    device_url = (
        os.environ.get('TIINY_DEVICE_URL')
        or env_vals.get('TIINY_DEVICE_URL')
        or 'http://tiinyhost.local'
    ).strip()
    api_key = (
        os.environ.get('TIINY_API_KEY')
        or env_vals.get('TIINY_API_KEY')
        or ''
    ).strip()

    client_keys: set[str] = set()
    key_file = Path(os.environ.get('TIINY_CONTEXT_CLIENT_KEY_FILE') or (home / 'tiiny-gateway-client.key'))
    if key_file.is_file():
        k = key_file.read_text(encoding='utf-8').strip()
        if k:
            client_keys.add(k)
    if api_key:
        client_keys.add(api_key)
    chat_key = (os.environ.get('TIINY_CONTEXT_CHAT_API_KEY') or env_vals.get('TIINY_CONTEXT_CHAT_API_KEY') or '').strip()
    if chat_key:
        client_keys.add(chat_key)

    port = int(os.environ.get('TIINY_GATEWAY_PORT') or DEFAULT_PORT)
    npu_limit = float(os.environ.get('TIINY_NPU_MAX_PERCENT') or 95.0)
    image_npu_limit = float(os.environ.get('TIINY_IMAGE_NPU_MAX_PERCENT') or 85.0)
    state_dir = Path(os.environ.get('TIINY_GATEWAY_STATE_DIR') or (home / 'tiiny-gateway-state'))
    profile_path = Path(os.environ.get('TIINY_MODEL_PROFILES_PATH') or (home / 'tiiny-model-profiles.json'))

    rt = GatewayRuntime(
        device_url=device_url,
        api_key=api_key,
        client_keys=client_keys,
        state_dir=state_dir,
        npu_limit=npu_limit,
        image_npu_limit=image_npu_limit,
        profile_path=profile_path,
        enable_auto_cap_sync=True,
    )
    server = ThreadingHTTPServer((DEFAULT_HOST, port), make_handler(rt))
    rt.start_background_model_watcher(interval_s=60.0)
    LOG.info('Tiiny Portable Gateway %s listening on http://%s:%d -> %s', PORTABLE_TAG, DEFAULT_HOST, port, device_url)

    def _stop(_sig: int, _frame: Any) -> None:
        LOG.info('Received shutdown signal; stopping gateway cleanly')
        rt._stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
