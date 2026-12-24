"""Official Hermes v1.0.4+ `llm_request` middleware for Tiiny Pocket Lab (v1.2.0).

Applies live per-model profiles (`~/.hermes/tiiny-model-profiles.json`) and optional
`single_model` NPU residency mode transparently to EVERY Hermes chat, WebApp (:9120),
CLI, TUI, and subagent call targeting Tiiny Gateway (`127.0.0.1:8767`):
  - Zero effect on non-Tiiny providers (OpenAI, Anthropic, OpenRouter, Google, etc.).
  - Strict precedence: Explicit user/caller parameter > Saved model profile > Device default.
  - Translates `reasoning_effort: "none"/"off"` into `chat_template_kwargs: {"enable_thinking": false}`
    for ANY Tiiny model whose live `/catalog` declares `thinking.toggleable == true` (including Qwen4!).
  - Safely maps undeclared levels (e.g. `medium` on Qwen4) to the model's valid profile level if configured.
  - When `residency_mode == "single_model"`, safely unloads other idle resident models on `tiinyhost.local`
    ONLY when Gateway is idle (`active=False, queued=0, uncertain=False`) and all other running instances
    have `active_request_count == 0` and `pending == []`.
"""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
import sqlite3
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .core.config_sync import (
    is_tiiny_base_url,
    normalize_reasoning_effort_for_model,
    read_default_model_from_config,
    read_default_reasoning_effort_from_config,
    resolve_model_reasoning_options,
    set_default_model_in_config,
    set_default_reasoning_effort_in_config,
)
from .core.dynamic_registry import DynamicRegistry
from .core.gateway_client import GatewayError
from .core.model_profiles import EXTENDED_EXTRA_BODY_KEYS, OPENAI_TOPLEVEL_KEYS
from .service import resolve_client, resolve_hermes_home, resolve_profile_store

logger = logging.getLogger(__name__)

_CACHE: dict[str, Any] = {'fetched_at': 0.0, 'registry': None}
_CACHE_TTL_S = 30.0
_OFF_TOKENS = frozenset(('none', 'off'))
_DEFAULT_MODEL_CACHE: dict[str, Any] = {'path': '', 'mtime_ns': -1, 'default': None}
_DEFAULT_REASONING_CACHE: dict[str, Any] = {'path': '', 'mtime_ns': -1, 'effort': None}


def _is_primary_chat_session(session_id: str | None, hermes_home: Path) -> bool:
    """Return True iff `session_id` belongs to a top-level user chat (NOT a subagent or internal call)."""
    sid = str(session_id or '').strip()
    if not sid:
        return False
    low = sid.lower()
    if low.startswith(('subagent', 'delegate')):
        return False
    db_path = hermes_home / 'state.db'
    if db_path.is_file():
        conn = None
        try:
            conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=0.5)
            row = conn.execute('SELECT parent_session_id FROM sessions WHERE id = ?', (sid,)).fetchone()
            if row is not None:
                return not bool(row[0])
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    # Before the first DB row flush, WebApp top-level chats always use `local-...` IDs
    return sid.startswith('local-')


def _is_reserved_auxiliary_model(target_model: str, store: Any) -> bool:
    """Return True iff `target_model` is the currently enabled reserved Auxiliary KV-cache shield model."""
    try:
        aux_cfg = store.get_auxiliary_settings() if hasattr(store, 'get_auxiliary_settings') else None
    except Exception:
        return False
    return bool(
        isinstance(aux_cfg, dict)
        and aux_cfg.get('enabled')
        and aux_cfg.get('model')
        and str(aux_cfg.get('model')).strip() == target_model
    )


def _session_recorded_model(session_id: str | None, hermes_home: Path) -> str | None:
    """Return the `sessions.model` stored in state.db for `session_id`, or None if unavailable."""
    sid = str(session_id or '').strip()
    if not sid:
        return None
    db_path = hermes_home / 'state.db'
    if not db_path.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=0.5)
        row = conn.execute('SELECT model FROM sessions WHERE id = ?', (sid,)).fetchone()
        if row and isinstance(row[0], str) and row[0].strip():
            return row[0].strip()
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return None


def _maybe_remember_last_chat_model(
    target_model: str,
    *,
    rec: Any,
    store: Any,
    registry: DynamicRegistry | None,
    session_id: str | None,
    config_path: Path | None = None,
) -> None:
    """Persist the last Tiiny chat model used in a primary chat session into config.yaml `model.default`."""
    try:
        if not session_id:
            return
        if not hasattr(store, 'get_remember_last_chat_model') or not store.get_remember_last_chat_model():
            return
        if _is_reserved_auxiliary_model(target_model, store):
            return
        if rec is None or not rec.installed_ready:
            return
        if 'text' not in rec.routes or 'prompt_enhance' in rec.routes:
            return
        hhome = config_path.parent if config_path is not None else resolve_hermes_home()
        sess_model = _session_recorded_model(session_id, hhome)
        is_bg_aux_call = (not _is_primary_chat_session(session_id, hhome)) or (
            bool(sess_model) and sess_model != target_model
        )
        if is_bg_aux_call:
            return
        cfg_p = config_path or (hhome / 'config.yaml')
        if not cfg_p.is_file() or cfg_p.is_symlink():
            return
        st = cfg_p.stat()
        cfg_key = str(cfg_p)
        if _DEFAULT_MODEL_CACHE['path'] == cfg_key and _DEFAULT_MODEL_CACHE['mtime_ns'] == st.st_mtime_ns:
            cur_default = _DEFAULT_MODEL_CACHE['default']
        else:
            cur_default = read_default_model_from_config(cfg_p)
            _DEFAULT_MODEL_CACHE['path'] = cfg_key
            _DEFAULT_MODEL_CACHE['mtime_ns'] = st.st_mtime_ns
            _DEFAULT_MODEL_CACHE['default'] = cur_default
        if cur_default == target_model:
            return
        res = set_default_model_in_config(cfg_p, target_model, registry=registry)
        if res.get('ok'):
            try:
                st2 = cfg_p.stat()
                _DEFAULT_MODEL_CACHE['path'] = cfg_key
                _DEFAULT_MODEL_CACHE['mtime_ns'] = st2.st_mtime_ns
                _DEFAULT_MODEL_CACHE['default'] = target_model
            except OSError:
                _DEFAULT_MODEL_CACHE['mtime_ns'] = -1
    except Exception as exc:
        logger.debug('tiiny-integration remember_last_chat_model skipped: %s', exc)


def _maybe_remember_reasoning_effort(
    request: dict[str, Any],
    target_model: str,
    *,
    rec: Any,
    store: Any,
    registry: DynamicRegistry | None,
    session_id: str | None,
    config_path: Path | None = None,
) -> None:
    """Persist the last reasoning_effort used in a primary chat session into config.yaml `agent.reasoning_effort`.

    Only runs for top-level user chats on models that support reasoning (so switching to a non-reasoning
    model like Qwen3-Coder-Next or running auxiliary calls never overwrites the user's saved effort).
    """
    try:
        if not session_id:
            return
        if not hasattr(store, 'get_remember_reasoning_effort') or not store.get_remember_reasoning_effort():
            return
        if _is_reserved_auxiliary_model(target_model, store):
            return
        if rec is None or not rec.installed_ready:
            return
        if 'text' not in rec.routes or 'prompt_enhance' in rec.routes:
            return
        info = resolve_model_reasoning_options(rec)
        if not info['supported']:
            return
        hhome = config_path.parent if config_path is not None else resolve_hermes_home()
        sess_model = _session_recorded_model(session_id, hhome)
        is_bg_aux_call = (not _is_primary_chat_session(session_id, hhome)) or (
            bool(sess_model) and sess_model != target_model
        )
        if is_bg_aux_call:
            return

        extra_body = request.get('extra_body') if isinstance(request.get('extra_body'), dict) else {}
        raw_eff = request.get('reasoning_effort')
        if raw_eff is None:
            raw_eff = extra_body.get('reasoning_effort')
        if raw_eff is None:
            ctk = extra_body.get('chat_template_kwargs')
            if isinstance(ctk, dict) and isinstance(ctk.get('enable_thinking'), bool):
                raw_eff = 'on' if ctk['enable_thinking'] else 'none'
        if raw_eff is None:
            return
        raw_str = str(raw_eff).strip().lower()
        if not raw_str or raw_str in ('auto', 'default'):
            return
        norm_eff = normalize_reasoning_effort_for_model(raw_str, rec)
        if not norm_eff:
            return

        cfg_p = config_path or (hhome / 'config.yaml')
        if not cfg_p.is_file() or cfg_p.is_symlink():
            return
        st = cfg_p.stat()
        cfg_key = str(cfg_p)
        if _DEFAULT_REASONING_CACHE['path'] == cfg_key and _DEFAULT_REASONING_CACHE['mtime_ns'] == st.st_mtime_ns:
            cur_eff = _DEFAULT_REASONING_CACHE['effort']
        else:
            cur_eff = read_default_reasoning_effort_from_config(cfg_p)
            _DEFAULT_REASONING_CACHE['path'] = cfg_key
            _DEFAULT_REASONING_CACHE['mtime_ns'] = st.st_mtime_ns
            _DEFAULT_REASONING_CACHE['effort'] = cur_eff
        if cur_eff == norm_eff:
            return
        res = set_default_reasoning_effort_in_config(cfg_p, norm_eff, registry=registry, model_id=target_model)
        if res.get('ok'):
            try:
                st2 = cfg_p.stat()
                _DEFAULT_REASONING_CACHE['path'] = cfg_key
                _DEFAULT_REASONING_CACHE['mtime_ns'] = st2.st_mtime_ns
                _DEFAULT_REASONING_CACHE['effort'] = norm_eff
            except OSError:
                _DEFAULT_REASONING_CACHE['mtime_ns'] = -1
    except Exception as exc:
        logger.debug('tiiny-integration remember_reasoning_effort skipped: %s', exc)


def _get_cached_registry() -> DynamicRegistry | None:
    now = time.monotonic()
    if _CACHE['registry'] is not None and (now - _CACHE['fetched_at']) <= _CACHE_TTL_S:
        return _CACHE['registry']
    try:
        gw = resolve_client()
        reg = DynamicRegistry(gw.catalog(), gw.models())
        _CACHE['registry'] = reg
        _CACHE['fetched_at'] = now
        return reg
    except (GatewayError, OSError, ValueError):
        return _CACHE['registry']


def _load_tiiny_api_key() -> str:
    val = os.environ.get('TIINY_API_KEY', '').strip()
    if val:
        return val
    env_file = resolve_hermes_home() / '.env'
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding='utf-8').splitlines():
                if line.startswith('TIINY_API_KEY='):
                    return line.split('=', 1)[1].strip().strip('\'"')
        except OSError:
            pass
    return ''


def _tiiny_mgmt_request(base: str, path: str, *, payload: dict[str, Any] | None = None, timeout_s: float = 10.0) -> Any:
    url = base.rstrip('/') + path
    headers = {'Accept': 'application/json'}
    api_key = _load_tiiny_api_key()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    data = None
    method = 'GET'
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        headers['Content-Type'] = 'application/json'
        method = 'POST'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read(2 * 1024 * 1024)
        return json.loads(raw.decode('utf-8')) if raw else None


def enforce_single_model_residency(
    target_model: str,
    *,
    mgmt_base_url: str | None = None,
    gateway_client: Any = None,
) -> list[str]:
    """Safely unload other idle resident models so ONLY target_model runs in NPU.

    Fail-safe: never interrupts active requests, never stops when Gateway is busy/uncertain.
    Returns list of unloaded model IDs.
    """
    unloaded: list[str] = []
    mgmt_base = (mgmt_base_url or os.environ.get('TIINY_MGMT_URL', 'http://tiinyhost.local')).strip()
    try:
        gw = gateway_client or resolve_client()
        health = gw.health()
        if not (health.get('ok') is True and health.get('active') is False and health.get('queued') == 0 and health.get('uncertain') is False):
            return unloaded

        snap = _tiiny_mgmt_request(mgmt_base, '/api/v1/models/running', timeout_s=8.0)
        if not isinstance(snap, dict):
            return unloaded
        inst = snap.get('instances') or {}
        if inst.get('pending') or snap.get('pending'):
            return unloaded
        running_rows = inst.get('running') or []
        if not isinstance(running_rows, list):
            return unloaded

        # Verify ALL running instances are completely idle (active_request_count == 0)
        others: list[str] = []
        for row in running_rows:
            if not isinstance(row, dict):
                return unloaded
            if int(row.get('active_request_count') or 0) > 0:
                return unloaded
            mid = row.get('model_id') or row.get('id')
            if isinstance(mid, str) and mid and mid != target_model:
                others.append(mid)

        for other in others:
            enc = urllib.parse.quote(other, safe='')
            _tiiny_mgmt_request(mgmt_base, f'/api/v1/models/{enc}/stop', payload={'model_id': other}, timeout_s=15.0)
            unloaded.append(other)

        if unloaded:
            # Wait briefly (up to 6s) for stopped models to clear from running list
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                snap2 = _tiiny_mgmt_request(mgmt_base, '/api/v1/models/running', timeout_s=5.0)
                still = {
                    (r.get('model_id') or r.get('id'))
                    for r in ((snap2 or {}).get('instances') or {}).get('running') or []
                    if isinstance(r, dict)
                }
                if not (still & set(unloaded)):
                    break
                time.sleep(0.3)
            _CACHE['fetched_at'] = 0.0  # Invalidate registry cache after residency change
    except Exception as exc:
        logger.debug('tiiny-integration single_model unload skipped: %s', exc)
    return unloaded


def rewrite_tiiny_request(
    request: dict[str, Any],
    *,
    model: str | None = None,
    base_url: str | None = None,
    session_id: str | None = None,
    profile_store: Any = None,
    registry: DynamicRegistry | None = None,
    single_model_fn: Any = None,
    config_path: Path | None = None,
) -> dict[str, Any] | None:
    """Core pure-ish request rewriter used by `apply_tiiny_profile_middleware`."""
    if not isinstance(request, dict) or not is_tiiny_base_url(base_url):
        return None

    target_model = str(request.get('model') or model or '').strip()
    if not target_model:
        return None

    store = profile_store or resolve_profile_store()
    try:
        profile = store.get(target_model)
        residency_mode = store.get_residency_mode()
    except Exception:
        profile = None
        residency_mode = 'multi_fit'

    # Respect explicit no-eviction header if present
    extra_headers = request.get('extra_headers') if isinstance(request.get('extra_headers'), dict) else {}
    has_no_eviction = any(
        k.lower() == 'x-tiiny-placement-policy' and str(v) == 'no-eviction-v1'
        for k, v in extra_headers.items()
    )
    # Note: Tiiny Portable Gateway enforces `single_model` authoritatively under npu_lock with full
    # TiinyOS authentication (for parent chats, subagents, enhancers, and image models alike).
    # Keep explicit `single_model_fn` hook for unit tests / custom callers.
    if residency_mode == 'single_model' and not has_no_eviction and single_model_fn is not None:
        single_model_fn(target_model)

    reg = registry if registry is not None else _get_cached_registry()
    rec = reg.records.get(target_model) if reg is not None else None

    _maybe_remember_last_chat_model(
        target_model,
        rec=rec,
        store=store,
        registry=reg,
        session_id=session_id,
        config_path=config_path,
    )
    _maybe_remember_reasoning_effort(
        request,
        target_model,
        rec=rec,
        store=store,
        registry=reg,
        session_id=session_id,
        config_path=config_path,
    )

    updated = copy.deepcopy(request)
    extra_body = dict(updated.get('extra_body')) if isinstance(updated.get('extra_body'), dict) else {}
    changed = False
    reasons: list[str] = []

    # 0. Auxiliary Model Smart Fit-Guard & optional Unload-After (KV-cache protection without 94% model thrashing)
    try:
        aux_cfg = store.get_auxiliary_settings() if hasattr(store, 'get_auxiliary_settings') else None
    except Exception:
        aux_cfg = None
    if (
        isinstance(aux_cfg, dict)
        and residency_mode == 'multi_fit'
        and aux_cfg.get('enabled')
        and aux_cfg.get('model')
        and target_model == aux_cfg.get('model')
        and reg is not None
        and rec is not None
    ):
        hhome = config_path.parent if config_path is not None else resolve_hermes_home()
        sess_model = _session_recorded_model(session_id, hhome)
        is_bg_aux_call = (not _is_primary_chat_session(session_id, hhome)) or (
            bool(sess_model) and sess_model != target_model
        )
        if is_bg_aux_call:
            if not rec.resident:
                resident_ids = reg.resident_models()
                resident_npu = sum(float(reg.records[m].npu_usage or 0.0) for m in resident_ids if m in reg.records)
                aux_npu = float(rec.npu_usage or 0.0)
                try:
                    chat_lim = float(store.get_npu_limits()['chat_limit_percent'])
                except Exception:
                    chat_lim = 95.0
                if resident_ids and (resident_npu + aux_npu) > chat_lim:
                    # Smart Fit-Guard: auxiliary model cannot fit alongside current heavy model (e.g. 94% Qwen3-Coder-Next).
                    # Route to the already-resident chat model instead of triggering a 45s double-eviction thrash!
                    res_chat = next(
                        (
                            m for m in resident_ids
                            if m in reg.records
                            and 'text' in reg.records[m].routes
                            and 'prompt_enhance' not in reg.records[m].routes
                        ),
                        None,
                    )
                    if res_chat:
                        updated['model'] = res_chat
                        target_model = res_chat
                        rec = reg.records[res_chat]
                        try:
                            profile = store.get(target_model)
                        except Exception:
                            profile = None
                        changed = True
                        reasons.append(f'smart_fit_guard:{aux_cfg["model"]}->{res_chat}')
                elif not aux_cfg.get('keep_resident', True):
                    # Fits alongside primary model AND user opted to unload auxiliary immediately after use
                    hdrs = dict(updated.get('extra_headers')) if isinstance(updated.get('extra_headers'), dict) else {}
                    hdrs['X-Tiiny-Unload-After'] = '1'
                    updated['extra_headers'] = hdrs
                    changed = True
                    reasons.append('auxiliary_unload_after')

    # 1. Inject saved per-model sampling/output defaults ONLY where caller did not set them
    if isinstance(profile, dict):
        for key in OPENAI_TOPLEVEL_KEYS:
            if key in profile and profile[key] is not None:
                if updated.get(key) is None and extra_body.get(key) is None:
                    updated[key] = profile[key]
                    changed = True
                    reasons.append(f'profile.{key}')
        for key in EXTENDED_EXTRA_BODY_KEYS:
            if key in profile and profile[key] is not None:
                if updated.get(key) is None and extra_body.get(key) is None:
                    extra_body[key] = profile[key]
                    changed = True
                    reasons.append(f'profile.extra_body.{key}')

    # 2. Smart Thinking translation & Qwen4 compatibility
    top_effort = updated.get('reasoning_effort')
    eb_effort = extra_body.get('reasoning_effort')
    effective_effort = top_effort if top_effort is not None else eb_effort
    ctk = dict(extra_body.get('chat_template_kwargs')) if isinstance(extra_body.get('chat_template_kwargs'), dict) else {}
    has_explicit_ctk = 'enable_thinking' in ctk

    toggleable = False
    declared_levels: set[str] = set()
    if rec is not None:
        toggleable = ('off' in rec.thinking_modes and 'on' in rec.thinking_modes)
        declared_levels = {m[6:] for m in rec.thinking_modes if m.startswith('level:')}

    # 2a. Translate top-level/extra_body reasoning_effort: "none"/"off" -> chat_template_kwargs.enable_thinking=False
    #     for toggleable models (fixes Qwen4 & any new TiinyOS 0.1.62+ toggleable models!)
    if isinstance(effective_effort, str) and effective_effort.strip().lower() in _OFF_TOKENS and toggleable and not has_explicit_ctk:
        updated.pop('reasoning_effort', None)
        extra_body.pop('reasoning_effort', None)
        ctk['enable_thinking'] = False
        extra_body['chat_template_kwargs'] = ctk
        changed = True
        reasons.append('translate_off_to_enable_thinking_false')
    # 2a-toggle. For toggle-only models (no multi-level effort, e.g. Qwen3.5-9B-Turbo), translate any
    #            enabled reasoning_effort into chat_template_kwargs.enable_thinking=True instead of sending
    #            an unsupported reasoning_effort level.
    elif (
        isinstance(effective_effort, str)
        and effective_effort.strip().lower() not in (_OFF_TOKENS | {'auto', 'default'})
        and toggleable
        and not declared_levels
        and not has_explicit_ctk
    ):
        updated.pop('reasoning_effort', None)
        extra_body.pop('reasoning_effort', None)
        ctk['enable_thinking'] = True
        extra_body['chat_template_kwargs'] = ctk
        changed = True
        reasons.append('translate_effort_to_enable_thinking_true')
    # 2a-none. For non-thinking / non-configurable models (e.g. Qwen3-Coder-Next, Inkling-2-Mini),
    #          strip any stray reasoning_effort so TiinyOS never sees an unsupported parameter.
    elif isinstance(effective_effort, str) and rec is not None and not toggleable and not declared_levels:
        updated.pop('reasoning_effort', None)
        extra_body.pop('reasoning_effort', None)
        changed = True
        reasons.append('strip_unsupported_reasoning_effort')
    # 2b. If caller sent an undeclared level (e.g., Hermes default 'medium' to Qwen4 whose levels are low/high/xhigh),
    #     map cleanly to saved profile's valid default_thinking OR nearest declared level instead of crashing with 502/422!
    elif (
        isinstance(effective_effort, str)
        and effective_effort.strip().lower() not in (_OFF_TOKENS | {'auto', 'default'})
        and declared_levels
        and effective_effort.strip() not in declared_levels
    ):
        updated.pop('reasoning_effort', None)
        extra_body.pop('reasoning_effort', None)
        prof_th = str(profile.get('default_thinking') or '') if isinstance(profile, dict) else ''
        if prof_th == 'off' and toggleable:
            ctk['enable_thinking'] = False
            extra_body['chat_template_kwargs'] = ctk
            changed = True
            reasons.append('map_undeclared_level_to_profile:off')
        elif prof_th == 'on' and toggleable:
            ctk['enable_thinking'] = True
            extra_body['chat_template_kwargs'] = ctk
            changed = True
            reasons.append('map_undeclared_level_to_profile:on')
        elif prof_th.startswith('level:') and prof_th[6:] in declared_levels:
            extra_body['reasoning_effort'] = prof_th[6:]
            changed = True
            reasons.append(f'map_undeclared_level_to_profile:{prof_th}')
        else:
            # Universal fallback for ANY new model without a saved profile (prevents Tiiny HTTP 502)
            req_l = effective_effort.strip().lower()
            pref_order = (
                ('low', 'minimal', 'medium', 'high', 'xhigh')
                if req_l in ('minimal', 'low', 'medium')
                else ('high', 'xhigh', 'max', 'medium', 'low')
            )
            fallback_lvl = next((lv for lv in pref_order if lv in declared_levels), sorted(declared_levels)[0])
            extra_body['reasoning_effort'] = fallback_lvl
            changed = True
            reasons.append(f'clamp_undeclared_level:{req_l}->{fallback_lvl}')
    # 2c. No Thinking requested by caller -> apply saved profile default_thinking if configured
    elif effective_effort is None and not has_explicit_ctk and isinstance(profile, dict) and profile.get('default_thinking'):
        prof_th = str(profile['default_thinking'])
        if rec is not None and prof_th in rec.thinking_wire_fields:
            wf = rec.thinking_wire_fields[prof_th]
            if 'chat_template_kwargs' in wf and isinstance(wf['chat_template_kwargs'], dict):
                ctk.update(wf['chat_template_kwargs'])
                extra_body['chat_template_kwargs'] = ctk
                changed = True
                reasons.append(f'profile.thinking:{prof_th}')
            elif 'reasoning_effort' in wf:
                extra_body['reasoning_effort'] = wf['reasoning_effort']
                changed = True
                reasons.append(f'profile.thinking:{prof_th}')

    if not changed:
        return None
    if extra_body:
        updated['extra_body'] = extra_body
    return {
        'request': updated,
        'source': 'tiiny-integration',
        'reason': ','.join(reasons),
    }


def apply_tiiny_profile_middleware(
    *,
    request: dict[str, Any] | None = None,
    model: str | None = None,
    base_url: str | None = None,
    session_id: str | None = None,
    **_extra: Any,
) -> dict[str, Any] | None:
    """Official Hermes v1.0.4+ `llm_request` middleware entrypoint (forward-compatible **kwargs)."""
    if not isinstance(request, dict):
        return None
    return rewrite_tiiny_request(request, model=model, base_url=base_url, session_id=session_id)
