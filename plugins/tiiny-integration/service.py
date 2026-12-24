"""Live Tiiny Gateway service facade for Hermes plugin tools, slash commands, CLI, and Dashboard.

Strictly read-only by default. Config mutations occur ONLY when `apply=True` is
explicitly requested AND two consecutive live inventory reads confirm deletion.
Model profiles live strictly in `~/.hermes/tiiny-model-profiles.json` (0600, flock-protected)
and are validated against live `/catalog` declarations.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from typing import Any
import urllib.error
import urllib.request

from .core import _CORE_DIR  # noqa: F401 - ensures core modules resolve cleanly
from .core.config_sync import (
    build_tiiny_provider_capabilities,
    choose_lightest_auxiliary_model,
    normalize_reasoning_effort_for_model,
    read_default_model_from_config,
    read_default_reasoning_effort_from_config,
    resolve_model_reasoning_options,
    set_default_model_in_config,
    set_default_reasoning_effort_in_config,
    sync_auxiliary_model_to_config,
    sync_config_if_needed,
    sync_hermes_tool_timeout_to_config,
    sync_tiiny_model_capabilities_to_config,
)
from .core.dynamic_registry import DynamicRegistry
from .core.gateway_client import GatewayClient, GatewayError
from .core.model_profiles import (
    DEFAULT_AUXILIARY_ENABLED,
    DEFAULT_AUXILIARY_KEEP_RESIDENT,
    DEFAULT_DELEGATE_TOOLS_MODE,
    DEFAULT_EXTERNAL_BUSY_POLICY,
    DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS,
    DEFAULT_IMAGE_TIMEOUT_SECONDS,
    DEFAULT_NPU_CHAT_LIMIT_PERCENT,
    DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
    DEFAULT_REMEMBER_LAST_CHAT_MODEL,
    DEFAULT_REMEMBER_REASONING_EFFORT,
    ModelProfileStore,
    VALID_DELEGATE_TOOLS_MODES,
    VALID_EXTERNAL_BUSY_POLICIES,
    recommended_preset_for_model,
)

_AUTO_CAP_SYNC_CACHE: dict[str, Any] = {'digest': None}


def _capabilities_digest(registry: DynamicRegistry, base_url: str) -> str:
    import hashlib
    prov, ov = build_tiiny_provider_capabilities(registry, base_url=base_url)
    raw = json.dumps({'p': prov, 'o': ov}, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _maybe_auto_sync_capabilities(
    registry: DynamicRegistry,
    gw: GatewayClient,
    *,
    config_path: Path | None = None,
) -> None:
    """Non-destructively sync live Tiiny per-model capabilities into config.yaml whenever installed models change.

    Also auto-heals `model.default` if the configured Tiiny default model is confirmed deleted across two
    consecutive live inventory reads. Never touches `delegation`, credentials, or other providers.
    """
    try:
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        if not cfg.is_file() or not registry.chat_models():
            return
        base_v1 = f'{gw.base_url.rstrip("/")}/v1'
        dig1 = _capabilities_digest(registry, base_v1)
        cur_def = read_default_model_from_config(cfg)
        def_missing = bool(cur_def and cur_def not in registry.records)
        if dig1 == _AUTO_CAP_SYNC_CACHE.get('digest') and not def_missing:
            return
        health = gw.health()
        if not (isinstance(health, dict) and health.get('ok') is True and health.get('uncertain') is False):
            return
        reg2 = DynamicRegistry(gw.catalog(), gw.models())
        if not reg2.chat_models() or _capabilities_digest(reg2, base_v1) != dig1:
            return
        res = sync_tiiny_model_capabilities_to_config(
            cfg,
            registry,
            base_url=base_v1,
            dry_run=False,
            confirm_registry=reg2,
        )
        if res.get('ok'):
            _AUTO_CAP_SYNC_CACHE['digest'] = dig1
    except Exception:
        pass


def resolve_hermes_home() -> Path:
    env = os.environ.get('HERMES_HOME', '').strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / '.hermes'


def resolve_profile_store(profile_path: Path | None = None) -> ModelProfileStore:
    return ModelProfileStore(profile_path or (resolve_hermes_home() / 'tiiny-model-profiles.json'))


def resolve_gateway_url() -> str:
    return os.environ.get('TIINY_GATEWAY_URL', 'http://127.0.0.1:8767').strip() or 'http://127.0.0.1:8767'


def resolve_client(*, base_url: str | None = None, key_path: Path | None = None, bearer_key: str | None = None) -> GatewayClient:
    url = base_url or resolve_gateway_url()
    if bearer_key is not None:
        return GatewayClient(base_url=url, key_path=None, bearer_key=bearer_key, control_timeout_s=15.0)
    env_key_file = (
        os.environ.get('TIINY_GATEWAY_KEY_FILE', '').strip()
        or os.environ.get('TIINY_CONTEXT_CLIENT_KEY_FILE', '').strip()
    )
    candidate_paths: list[Path] = []
    if key_path is not None:
        candidate_paths.append(Path(key_path))
    if env_key_file:
        candidate_paths.append(Path(env_key_file).expanduser())
    hhome = resolve_hermes_home()
    candidate_paths.append(hhome / 'tiiny-gateway-client.key')
    candidate_paths.append(hhome / 'tiiny-context-client-v87.key')
    for p in candidate_paths:
        if p.is_file():
            return GatewayClient(base_url=url, key_path=p, control_timeout_s=15.0)
    for env_name in ('TIINY_CONTEXT_CHAT_API_KEY', 'TIINY_API_KEY'):
        val = os.environ.get(env_name, '').strip()
        if val:
            return GatewayClient(base_url=url, key_path=None, bearer_key=val, control_timeout_s=15.0)
    env_file = hhome / '.env'
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding='utf-8').splitlines():
                for env_name in ('TIINY_CONTEXT_CHAT_API_KEY=', 'TIINY_API_KEY='):
                    if line.startswith(env_name):
                        val = line.split('=', 1)[1].strip().strip('\'"')
                        if val:
                            return GatewayClient(base_url=url, key_path=None, bearer_key=val, control_timeout_s=15.0)
        except OSError:
            pass
    raise GatewayError('KEY_UNAVAILABLE', 'No Tiiny Gateway client key file or TIINY_API_KEY configured')


def get_tiiny_status(
    *,
    client: GatewayClient | None = None,
    config_path: Path | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Return live Tiiny Gateway health, NPU usage, resident models, v4 contract, and dry-run config health."""
    try:
        gw = client or resolve_client()
        health = gw.health()
        cat1, lst1 = gw.catalog(), gw.models()
        reg1 = DynamicRegistry(cat1, lst1)
        settlement = None
        try:
            sc = gw.settlement_contract()
            settlement = {'schema': sc.get('schema'), 'enabled': sc.get('enabled'), 'journal_id': sc.get('journal_id')}
        except GatewayError:
            settlement = {'schema': None, 'enabled': False}

        npu_limit = float(health.get('npu_limit_percent') or 95.0)
        resident_alloc = sum(
            float(reg1.records[m].npu_usage or 0.0) for m in reg1.resident_models()
        )
        npu_headroom = max(0.0, round(npu_limit - resident_alloc, 1))

        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        _maybe_auto_sync_capabilities(reg1, gw, config_path=cfg)
        config_health: dict[str, Any] = {'checked': False}
        if cfg.is_file():
            cat2, lst2 = gw.catalog(), gw.models()
            reg2 = DynamicRegistry(cat2, lst2)
            dry = sync_config_if_needed(cfg, reg1, reg2, gateway_health=health, dry_run=True)
            config_health = {
                'checked': True,
                'status': dry['status'],
                'targets_checked': dry['audit']['targets_checked'],
                'confirmed_dead_count': dry['audit']['confirmed_dead_count'],
                'unready_hold_count': dry['audit']['unready_hold_count'],
                'proposed_changes': dry['changes'],
            }

        store = resolve_profile_store(profile_path)
        saved_profiles = store.load()
        residency_mode = store.get_residency_mode()
        npu_limits = store.get_npu_limits()
        timeouts_cfg = store.get_timeouts()
        remember_last_chat = store.get_remember_last_chat_model()
        remember_reasoning = store.get_remember_reasoning_effort()
        default_model = read_default_model_from_config(cfg) if cfg.is_file() else None
        default_reasoning_effort = read_default_reasoning_effort_from_config(cfg) if cfg.is_file() else None
        default_rec = reg1.records.get(default_model) if default_model else None
        default_reasoning_options = resolve_model_reasoning_options(default_rec)
        if default_reasoning_options['supported'] and default_reasoning_effort:
            default_reasoning_effort = normalize_reasoning_effort_for_model(default_reasoning_effort, default_rec)
        aux_cfg = store.get_auxiliary_settings()
        rec_aux = choose_lightest_auxiliary_model(reg1, exclude_model=default_model)
        eff_aux_model = aux_cfg['model']
        eff_aux_rec = reg1.records.get(eff_aux_model) if eff_aux_model else None
        if eff_aux_model and eff_aux_rec is None:
            # Auto-heal deleted auxiliary model if confirmed missing
            eff_aux_model = rec_aux
            eff_aux_rec = reg1.records.get(eff_aux_model) if eff_aux_model else None
            if cfg.is_file() and aux_cfg['enabled'] and residency_mode == 'multi_fit' and rec_aux:
                healed_re = resolve_model_reasoning_options(eff_aux_rec)['default_lowest']
                store.set_auxiliary_settings(model=rec_aux, reasoning_effort=healed_re, clear_reasoning_effort=healed_re is None)
                sync_auxiliary_model_to_config(
                    cfg,
                    enabled=True,
                    model_id=rec_aux,
                    reasoning_effort=healed_re,
                    base_url=f'{gw.base_url.rstrip("/")}/v1',
                )
        elif eff_aux_model is None and aux_cfg['enabled'] and rec_aux:
            eff_aux_model = rec_aux
            eff_aux_rec = reg1.records.get(eff_aux_model)
        aux_reasoning_options = resolve_model_reasoning_options(eff_aux_rec)
        if aux_reasoning_options['supported']:
            raw_aux_re = aux_cfg.get('reasoning_effort')
            eff_aux_reasoning = (
                normalize_reasoning_effort_for_model(raw_aux_re, eff_aux_rec)
                if raw_aux_re
                else aux_reasoning_options['default_lowest']
            )
        else:
            eff_aux_reasoning = None
        aux_effective_active = bool(residency_mode == 'multi_fit' and aux_cfg['enabled'] and eff_aux_model)
        image_npu_limit = float(
            health.get('image_npu_limit_percent')
            or health.get('heavy_image_npu_limit_percent')
            or npu_limits['image_limit_percent']
        )
        hw_telemetry = health.get('hardware') if isinstance(health.get('hardware'), dict) else None
        active_deleg: dict[str, Any] | None = None
        try:
            dlive = get_tiiny_delegate_live()
            act = dlive.get('active') if isinstance(dlive, dict) else None
            if isinstance(act, dict) and act.get('status') == 'running':
                active_deleg = {
                    'run_id': act.get('run_id'),
                    'status': act.get('status'),
                    'phase': act.get('phase'),
                    'model_used': act.get('model_used'),
                    'role_used': act.get('role_used'),
                    'elapsed_seconds': act.get('elapsed_seconds'),
                }
        except Exception:
            active_deleg = None
        return {
            'ok': True,
            'gateway_url': gw.base_url,
            'active_delegation': active_deleg,
            'delegate_tools_mode': store.get_delegate_tools_mode(),
            'external_busy_policy': store.get_external_busy_policy(),
            'default_model': default_model,
            'default_reasoning_effort': default_reasoning_effort,
            'default_reasoning_options': default_reasoning_options,
            'remember_last_chat_model': remember_last_chat,
            'remember_reasoning_effort': remember_reasoning,
            'residency_mode': residency_mode,
            'auxiliary': {
                'enabled': aux_cfg['enabled'],
                'effective_active': aux_effective_active,
                'paused_by_single_model': residency_mode == 'single_model',
                'model': eff_aux_model,
                'recommended_model': rec_aux,
                'keep_resident': aux_cfg['keep_resident'],
                'reasoning_effort': eff_aux_reasoning,
                'reasoning_options': aux_reasoning_options,
            },
            'hardware': hw_telemetry,
            'npu_limits': {
                'chat_limit_percent': npu_limits['chat_limit_percent'],
                'image_limit_percent': npu_limits['image_limit_percent'],
                'defaults': {
                    'chat_limit_percent': DEFAULT_NPU_CHAT_LIMIT_PERCENT,
                    'image_limit_percent': DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
                },
            },
            'timeouts': {
                'image_generation_timeout_seconds': timeouts_cfg['image_generation_timeout_seconds'],
                'hermes_tool_timeout_seconds': timeouts_cfg['hermes_tool_timeout_seconds'],
                'defaults': {
                    'image_generation_timeout_seconds': DEFAULT_IMAGE_TIMEOUT_SECONDS,
                    'hermes_tool_timeout_seconds': DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS,
                },
            },
            'llm_middleware_active': True,
            'gateway_health': {
                'ok': health.get('ok'),
                'version': health.get('version'),
                'device_firmware_version': health.get('device_firmware_version'),
                'active': health.get('active'),
                'queued': health.get('queued'),
                'uncertain': health.get('uncertain'),
                'phase': health.get('phase'),
                'external_busy': bool(health.get('external_busy')),
                'external_occupants': health.get('external_occupants') if isinstance(health.get('external_occupants'), list) else [],
                'external_busy_policy': health.get('external_busy_policy') or store.get_external_busy_policy(),
                'live_progress': health.get('live_progress') if isinstance(health.get('live_progress'), dict) else None,
                'npu_limit_percent': npu_limit,
                'image_npu_limit_percent': image_npu_limit,
                'resident_allocated_percent': round(resident_alloc, 1),
                'available_headroom_percent': npu_headroom,
            },
            'settlement_v4': settlement,
            'installed_count': len(reg1.records),
            'chat_count': len(reg1.chat_models()),
            'resident_models': reg1.resident_models(),
            'modalities': {k: len(v) for k, v in sorted(reg1.modalities_summary().items())},
            'saved_profiles_count': len(saved_profiles),
            'config_health': config_health,
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def list_tiiny_models(
    *,
    modality: str | None = None,
    only_resident: bool = False,
    client: GatewayClient | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """List live installed Tiiny models with NPU usage, context limits, Thinking modes, and saved profiles."""
    try:
        gw = client or resolve_client()
        reg = DynamicRegistry(gw.catalog(), gw.models())
        _maybe_auto_sync_capabilities(reg, gw)
        saved_profiles = resolve_profile_store(profile_path).load()
        rows: list[dict[str, Any]] = []
        for mid, rec in sorted(reg.records.items()):
            if modality and modality not in rec.routes:
                continue
            if only_resident and not rec.resident:
                continue
            first_sent = ''
            if rec.description:
                first_para = rec.description.splitlines()[0].strip()
                first_sent = first_para[:200] + ('...' if len(first_para) > 200 else '')
            row_item: dict[str, Any] = {
                'model_id': rec.model_id,
                'status': rec.status,
                'resident': rec.resident,
                'installed_ready': rec.installed_ready,
                'routes': list(rec.routes),
                'model_type': rec.model_type,
                'params': rec.params,
                'supported': list(rec.supported),
                'reasoning_options': resolve_model_reasoning_options(rec),
                'summary': first_sent,
                'npu_usage': rec.npu_usage,
                'declared_context_window': rec.declared_context_window,
                'declared_input_limit': rec.declared_input_limit,
                'thinking_modes': list(rec.thinking_modes),
                'profile': saved_profiles.get(rec.model_id),
                'recommended_preset': recommended_preset_for_model(rec.model_id, reg),
            }
            if rec.load_time is not None:
                row_item['load_time_seconds'] = rec.load_time
            if 'image_generate' in rec.routes:
                row_item['image_parameters'] = _build_image_parameters(rec)
            rows.append(row_item)
        rows.sort(key=lambda r: (not r['resident'], not r['installed_ready'], r['model_id']))
        return {
            'ok': True,
            'catalogue_revision': reg.catalogue_revision,
            'count': len(rows),
            'resident_models': reg.resident_models(),
            'models': rows,
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def inspect_tiiny_model(
    model_id: str,
    *,
    client: GatewayClient | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Return full live passport (description, capabilities, NPU %, context, Thinking, how_to_use) for ANY installed Tiiny model."""
    try:
        mid = str(model_id or '').strip()
        if not mid:
            return {'ok': False, 'error_code': 'MODEL_ID_REQUIRED', 'error': 'model_id is required.'}
        gw = client or resolve_client()
        reg = DynamicRegistry(gw.catalog(), gw.models())
        rec = reg.records.get(mid)
        if rec is None:
            low = mid.lower()
            matches = [m for m in sorted(reg.records.keys()) if low in m.lower()]
            if len(matches) == 1:
                rec = reg.records[matches[0]]
                mid = rec.model_id
            else:
                return {
                    'ok': False,
                    'error_code': 'MODEL_NOT_FOUND',
                    'error': f'Model {mid!r} is not installed on Tiiny Pocket Lab.',
                    'suggestions': matches[:8],
                    'installed_count': len(reg.records),
                }
        saved_profiles = resolve_profile_store(profile_path).load()
        routes = list(rec.routes)
        if 'image_generate' in routes:
            how_to_use = (
                f'Call `tiiny_image_generate(prompt=..., model="{mid}", enhance="auto"|true|false)` '
                'to generate or edit images using this model.'
            )
        elif 'prompt_enhance' in routes:
            how_to_use = (
                f'Pass `enhancer_model="{mid}", enhance=true` to `tiiny_image_generate` '
                'to expand short image or edit prompts before generation.'
            )
        elif 'text' in routes:
            how_to_use = (
                f'Chat/reasoning model accessible via active Hermes chat, synchronous `tiiny_delegate(task=..., model="{mid}")` '
                '(or role="coding"|"deep_coding"|"reviewer"|"general"), and tunable via `tiiny_profile`.'
            )
        else:
            mtype = rec.model_type or 'specialized'
            how_to_use = (
                f'Installed specialized Tiiny model ({mtype}). Inspect `description` for supported TiinyOS API routes and parameters.'
            )
        result: dict[str, Any] = {
            'ok': True,
            'model_id': rec.model_id,
            'status': rec.status,
            'resident': rec.resident,
            'installed_ready': rec.installed_ready,
            'model_type': rec.model_type,
            'params': rec.params,
            'routes': routes,
            'supported': list(rec.supported),
            'input_modality': rec.input_modality,
            'output_modality': rec.output_modality,
            'npu_usage': rec.npu_usage,
            'load_time_seconds': rec.load_time,
            'declared_context_window': rec.declared_context_window,
            'declared_input_limit': rec.declared_input_limit,
            'thinking_modes': list(rec.thinking_modes),
            'description': rec.description[:3500],
            'profile': saved_profiles.get(rec.model_id),
            'recommended_preset': recommended_preset_for_model(rec.model_id, reg),
            'how_to_use': how_to_use,
        }
        if 'image_generate' in routes:
            result['image_parameters'] = _build_image_parameters(rec)
        return result
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


_IMG_SIZES = {
    'FAST': {'square': '512x512', 'landscape': '768x512', 'portrait': '512x768'},
    '1K': {'square': '1024x1024', 'landscape': '1280x768', 'portrait': '768x1280'},
    '2K': {'square': '1536x1536', 'landscape': '1536x1024', 'portrait': '1024x1536'},
}


def _to_data_uri_if_local(ref: str) -> str:
    s = ref.strip()
    if s.startswith('MEDIA:'):
        s = s[len('MEDIA:'):].strip()
    elif s.startswith('file://'):
        s = s[len('file://'):].strip()
    if s.startswith(('http://', 'https://', 'data:')):
        return s
    p = Path(s).expanduser()
    if p.is_file():
        raw = p.read_bytes()
        mime = 'image/png'
        if raw.startswith(b'\xff\xd8\xff'):
            mime = 'image/jpeg'
        elif raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
            mime = 'image/webp'
        return f'data:{mime};base64,{base64.b64encode(raw).decode("ascii")}'
    return s


def _unwrap_pe_text(raw_text: str, fallback: str) -> str:
    cleaned = re.sub(r'<think>.*?</think>', '', raw_text or '', flags=re.DOTALL).strip()
    if not cleaned:
        return fallback
    fence = re.match(r'^```(?:json)?\s*(.*?)\s*```$', cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    if cleaned.startswith('{') and cleaned.endswith('}'):
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict):
                for key in ('prompt', 'enhanced_prompt', 'rewritten_prompt', 'description', 'expanded_prompt', 'text', 'instruction'):
                    val = obj.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
        except Exception:
            pass
    return cleaned or fallback


def _default_img_params(model_id: str) -> tuple[int, float | None]:
    """Return model-safe default (steps, guidance_scale). None = let TiinyOS use model's native default."""
    low = model_id.lower()
    if 'flux-3' in low or 'klein' in low:
        return 16, None  # FLUX 3 rejects guidance_scale != 1 and negative_prompt
    if 'hidream' in low:
        return 28, None  # Let TiinyOS apply HiDream's native distilled guidance
    if 'qwen-image' in low:
        return 20, None
    if 'turbo' in low:
        return 8, None
    return 16, None


def _build_image_parameters(rec: Any) -> dict[str, Any]:
    """Synthesize structured image-generation parameters from live TiinyOS declarations + model passport."""
    mid = str(getattr(rec, 'model_id', '') or '')
    low = mid.lower()
    dlow = str(getattr(rec, 'description', '') or '').lower()
    sup_low = ' '.join(getattr(rec, 'supported', ()) or ()).lower()
    in_low = str(getattr(rec, 'input_modality', '') or '').lower()

    is_flux3 = ('flux-3' in low or 'klein' in low)
    tool_steps, _ = _default_img_params(mid)
    tiiny_steps = getattr(rec, 'default_steps', None)
    tiiny_gs = getattr(rec, 'default_guidance_scale', None)
    declared_size = str(getattr(rec, 'image_size', '') or '').strip()

    supports_edit = (
        'image editing' in sup_low
        or 'image' in in_low
        or 'image editing' in dlow
        or 'edit' in dlow
    )
    multi_ref = (
        'up to ten reference' in dlow
        or 'up to 10 reference' in dlow
        or 'multi-reference' in dlow
        or is_flux3
        or 'qwen-image-2.1' in low
        or 'hidream' in low
    )
    max_refs = 10 if multi_ref else (1 if supports_edit else 0)

    if is_flux3:
        gs_policy = 'omit (TiinyOS native default; flux-3 rejects guidance_scale != 1)'
    elif tiiny_gs is not None:
        gs_policy = f'omit to use TiinyOS native default ({tiiny_gs})'
    else:
        gs_policy = 'omit to use TiinyOS native default'

    return {
        'declared_image_size': declared_size or '512x512 up to 2048x2048 (multiples of 32)',
        'tool_default_steps': tool_steps,
        'tiinyos_declared_steps': tiiny_steps,
        'tiinyos_declared_guidance_scale': tiiny_gs,
        'guidance_scale_policy': gs_policy,
        'supports_negative_prompt': not is_flux3,
        'supports_image_editing': supports_edit,
        'max_reference_images': max_refs,
        'load_time_seconds': getattr(rec, 'load_time', None),
        'resolution_presets': {
            'FAST': '512x512 (fastest, ~25-45s)',
            '1K': '1024x1024 (recommended default, ~60-120s)',
            '2K': '1536x1536 (high-res, slower on NPU: ~90-400s depending on model; use when explicitly requested)',
        },
        'recommended_default_resolution': '1K',
    }


def generate_tiiny_image(
    *,
    prompt: str,
    model: str = 'auto',
    enhance: Any = 'auto',
    enhancer_model: str | None = None,
    aspect_ratio: str = 'square',
    size: str | None = None,
    resolution: str = '1K',
    steps: int | None = None,
    guidance_scale: float | None = None,
    negative_prompt: str | None = None,
    seed: int | None = None,
    image_url: str | None = None,
    reference_image_urls: list[str] | None = None,
    client: GatewayClient | None = None,
) -> dict[str, Any]:
    """Generate or edit an image via local Tiiny Gateway with full dynamic model & enhancer selection."""
    start = time.monotonic()
    clean_prompt = str(prompt or '').strip()
    if not clean_prompt:
        return {'ok': False, 'error_code': 'PROMPT_REQUIRED', 'error': 'prompt is required.'}
    try:
        gw = client or resolve_client()
        reg = DynamicRegistry(gw.catalog(), gw.models())

        img_recs = [
            rec for rec in reg.records.values()
            if rec.installed_ready and 'image_generate' in rec.routes
        ]
        pe_recs = [
            rec for rec in reg.records.values()
            if rec.installed_ready and 'prompt_enhance' in rec.routes
        ]
        if not img_recs:
            return {'ok': False, 'error_code': 'NO_IMAGE_MODELS', 'error': 'No image generation models are installed on Tiiny.'}

        refs: list[str] = []
        if isinstance(image_url, str) and image_url.strip():
            refs.append(_to_data_uri_if_local(image_url))
        if isinstance(reference_image_urls, list):
            for r in reference_image_urls:
                if isinstance(r, str) and r.strip():
                    u = _to_data_uri_if_local(r)
                    if u not in refs:
                        refs.append(u)
        is_edit = bool(refs)

        req_model = str(model or 'auto').strip()
        installed_img_ids = [r.model_id for r in img_recs]
        if req_model == 'auto':
            def _score_img(r: Any) -> tuple[Any, ...]:
                dlow = (r.description or '').lower()
                mlow = r.model_id.lower()
                multi_ok = ('multi-reference' in dlow or 'up to ten reference' in dlow or 'flux-3' in mlow)
                edit_ok = ('image editing' in ' '.join(r.supported).lower() or 'edit' in dlow or 'qwen-image' in mlow or 'flux-3' in mlow or 'hidream' in mlow)
                if len(refs) > 1:
                    return (not multi_ok, not r.resident, r.npu_usage if r.npu_usage is not None else 999.0, r.model_id)
                if is_edit:
                    return (not edit_ok, not r.resident, r.npu_usage if r.npu_usage is not None else 999.0, r.model_id)
                return (not r.resident, r.npu_usage if r.npu_usage is not None else 999.0, r.model_id)

            img_recs.sort(key=_score_img)
            chosen_id = img_recs[0].model_id
        else:
            if req_model not in installed_img_ids:
                return {
                    'ok': False,
                    'error_code': 'IMAGE_MODEL_NOT_INSTALLED',
                    'error': f"Requested image model '{req_model}' is not installed. Available: {', '.join(installed_img_ids)}.",
                    'available_image_models': installed_img_ids,
                }
            chosen_id = req_model

        def _post_gw(path: str, payload: dict[str, Any], timeout_s: float = 600.0) -> dict[str, Any]:
            url = gw.base_url.rstrip('/') + path
            headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
            key = getattr(gw, '_key', '')
            if key:
                headers['Authorization'] = f'Bearer {key}'
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers=headers, method='POST')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout_s) as resp:
                return json.loads(resp.read(64 * 1024 * 1024).decode('utf-8'))

        installed_pe_ids = sorted(r.model_id for r in pe_recs)
        enhance_mode = 'auto'
        if isinstance(enhance, bool):
            want_enhance = enhance
            enhance_mode = 'true' if enhance else 'false'
        elif isinstance(enhance, str) and enhance.strip().lower() in ('true', 'yes', '1', 'on'):
            want_enhance = True
            enhance_mode = 'true'
        elif isinstance(enhance, str) and enhance.strip().lower() in ('false', 'no', '0', 'off'):
            want_enhance = False
            enhance_mode = 'false'
        else:
            # In auto mode, run installed prompt enhancer for short (<120 chars) or non-Latin-script
            # prompts (e.g. Cyrillic/CJK) so FLUX/HiDream/Qwen-Image receive rich English descriptions,
            # while avoiding redundant rewrites on already-detailed English prompts with typographic dashes.
            has_non_latin_letters = any(ch.isalpha() and not ch.isascii() for ch in clean_prompt)
            want_enhance = bool(installed_pe_ids) and (has_non_latin_letters or len(clean_prompt) < 120)

        effective_prompt = clean_prompt
        enhancer_used: str | None = None
        if want_enhance or enhancer_model:
            if enhancer_model:
                if enhancer_model not in installed_pe_ids:
                    return {
                        'ok': False,
                        'error_code': 'ENHANCER_NOT_INSTALLED',
                        'error': f"Prompt enhancer '{enhancer_model}' is not installed. Available: {', '.join(installed_pe_ids) or 'none'}.",
                    }
                pe_id = enhancer_model
            else:
                want_tok = 'pe-i2i' if is_edit else 'pe-t2i'
                pe_id = next((p for p in installed_pe_ids if want_tok in p.lower()), installed_pe_ids[0] if installed_pe_ids else '')
            if pe_id:
                sys_p = (
                    'Inspect the provided image(s) and rewrite this image editing request into a clear, detailed English editing instruction.'
                    if is_edit
                    else 'Expand this short image idea into a vivid, well-composed English image prompt.'
                )
                pe_rec = reg.records.get(pe_id)
                pe_accepts_images = (
                    'pe-i2i' in pe_id.lower()
                    or (pe_rec is not None and 'image' in (pe_rec.input_modality or '').lower())
                )
                if is_edit and pe_accepts_images and refs:
                    pe_user_content: Any = [
                        {'type': 'image_url', 'image_url': {'url': ref}}
                        for ref in refs[:4]
                    ] + [{'type': 'text', 'text': effective_prompt}]
                else:
                    pe_user_content = effective_prompt
                pe_resp = _post_gw(
                    '/v1/chat/completions',
                    {
                        'model': pe_id,
                        'messages': [
                            {'role': 'system', 'content': sys_p},
                            {'role': 'user', 'content': pe_user_content},
                        ],
                        'stream': False,
                        'temperature': 0.3,
                        'max_tokens': 768,
                        'chat_template_kwargs': {'enable_thinking': False},
                    },
                    timeout_s=180.0,
                )
                ch = pe_resp.get('choices') or []
                msg = (ch[0].get('message') or {}) if ch else {}
                raw_pe = str(msg.get('content') or msg.get('reasoning_content') or '')
                effective_prompt = _unwrap_pe_text(raw_pe, effective_prompt)
                enhancer_used = pe_id

        ar = str(aspect_ratio or 'square').strip().lower()
        if ar not in ('square', 'landscape', 'portrait'):
            ar = 'square'
        res_key = str(resolution or '1K').strip().upper()
        if res_key not in _IMG_SIZES:
            res_key = '1K'
        eff_size = size.strip() if (isinstance(size, str) and re.fullmatch(r'\d+x\d+', size.strip())) else _IMG_SIZES[res_key][ar]
        def_steps, def_guidance = _default_img_params(chosen_id)
        eff_steps = int(steps) if steps is not None else def_steps
        eff_guidance = float(guidance_scale) if guidance_scale is not None else def_guidance
        # Guard FLUX 3 against invalid guidance_scale overrides (TiinyOS rejects guidance_scale != 1 on flux-3)
        is_flux3 = ('flux-3' in chosen_id.lower() or 'klein' in chosen_id.lower())
        if is_flux3 and eff_guidance is not None and abs(eff_guidance - 1.0) > 1e-6:
            eff_guidance = None

        gen_payload: dict[str, Any] = {
            'model': chosen_id,
            'prompt': effective_prompt,
            'size': eff_size,
            'steps': eff_steps,
            'n': 1,
            'response_format': 'b64_json',
        }
        if eff_guidance is not None:
            gen_payload['guidance_scale'] = eff_guidance
        if isinstance(negative_prompt, str) and negative_prompt.strip() and not is_flux3:
            gen_payload['negative_prompt'] = negative_prompt.strip()
        if seed is not None:
            gen_payload['seed'] = int(seed)
        if len(refs) > 1:
            gen_payload['images'] = refs[:10]
        elif refs:
            gen_payload['image'] = refs[0]

        try:
            live_img_to = int(resolve_profile_store().get_timeouts()['image_generation_timeout_seconds'])
        except Exception:
            live_img_to = DEFAULT_IMAGE_TIMEOUT_SECONDS
        gen_resp = _post_gw('/v1/images/generations', gen_payload, timeout_s=float(live_img_to + 30))
        items = gen_resp.get('data') or []
        b64 = items[0].get('b64_json') if (items and isinstance(items[0], dict)) else None
        if not isinstance(b64, str) or not b64:
            return {'ok': False, 'error_code': 'NO_IMAGE_PAYLOAD', 'error': 'Tiiny Gateway returned no b64_json payload.', 'model': chosen_id}

        raw_bytes = base64.b64decode(b64)
        ext = 'png'
        if raw_bytes.startswith(b'\xff\xd8\xff'):
            ext = 'jpg'
        elif raw_bytes.startswith(b'RIFF') and raw_bytes[8:12] == b'WEBP':
            ext = 'webp'

        if enhancer_used:
            enhancer_status = f'used ({enhancer_used})'
        elif enhance_mode == 'false' and not enhancer_model:
            enhancer_status = 'not_used (enhance=false; prompt sent as-is)'
        elif not installed_pe_ids:
            enhancer_status = 'not_used (no prompt-enhancer model installed)'
        else:
            enhancer_status = (
                'not_used (enhance=auto skipped because prompt was already detailed English >=120 chars; '
                'pass enhance="true" to force PE-T2I/PE-I2I)'
            )

        out_dir = resolve_hermes_home() / 'generated_images'
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f'tiiny_{time.strftime("%Y%m%d_%H%M%S")}_{secrets.token_hex(4)}.{ext}'
        out_path.write_bytes(raw_bytes)
        return {
            'ok': True,
            'image': str(out_path),
            'media_tag': f'MEDIA:{out_path}',
            'display_instruction': (
                f'Include the exact standalone line `MEDIA:{out_path}` in your final reply so the user sees the image inline in chat '
                '(single colon MEDIA:/path, never MEDIA://path, never embedded mid-sentence).'
            ),
            'model': chosen_id,
            'enhancer_used': bool(enhancer_used),
            'enhancer_model': enhancer_used,
            'enhancer_status': enhancer_status,
            'effective_prompt': effective_prompt,
            'size': eff_size,
            'steps': eff_steps,
            'guidance_scale': eff_guidance,
            'bytes': len(raw_bytes),
            'format': ext,
            'elapsed_s': round(time.monotonic() - start, 2),
        }
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = exc.read(1024).decode('utf-8', errors='replace').strip()
        except Exception:
            pass
        return {
            'ok': False,
            'error_code': exc.code,
            'error': f'HTTP {exc.code}: {detail or exc.reason}',
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


_DELEGATE_SENSITIVE_PATTERNS = (
    '.env',
    '.key',
    '.pem',
    'id_ed25519',
    'id_rsa',
    'secret',
    'credential',
    'state.db',
    'auth.json',
)

_DELEGATE_ROLE_PROMPTS: dict[str, str] = {
    'coding': (
        'You are an expert software engineer and debugging specialist on Tiiny Pocket Lab. '
        'Analyze the problem, trace root causes carefully, and return concrete, minimal, production-ready code fixes '
        'with exact file/function references and verification steps. Be concise and direct; omit filler.'
    ),
    'deep_coding': (
        'You are a principal software architect and independent technical auditor. '
        'Perform a thorough, skeptical review of the architecture, edge cases, invariants, concurrency, and security. '
        'List ONLY real bugs, defects, or risks ordered by severity with exact file/line evidence and concrete fixes. '
        'Do NOT narrate clean files, repeat code, or write "looks OK" checklists; stop immediately once all real findings are listed.'
    ),
    'reviewer': (
        'You are an independent code and solution reviewer providing a fresh second opinion. '
        'Report ONLY concrete bugs, logic errors, regressions, missing edge cases, or simpler alternatives with exact evidence. '
        'Skip clean files and "OK" checklists; keep the response concise and stop once all real findings are listed.'
    ),
    'general': (
        'You are a knowledgeable specialist providing an independent second opinion. '
        'Evaluate the problem objectively, challenge weak assumptions, and give a clear, concise, actionable answer.'
    ),
    'uncensored': (
        'You are a direct, objective technical specialist providing an unrestricted, concise, and actionable analysis.'
    ),
}


def _is_sensitive_file_path(path: Path) -> bool:
    low_name = path.name.lower()
    low_full = str(path).lower()
    if low_name == '.env' or low_name.startswith('.env.'):
        return True
    for pat in _DELEGATE_SENSITIVE_PATTERNS:
        if pat.startswith('.'):
            if low_name.endswith(pat):
                return True
        elif pat in low_name:
            return True
    if '/.ssh/' in low_full:
        return True
    return False


def _select_delegate_specialist(
    reg: DynamicRegistry,
    *,
    role: str,
    exclude_ids: set[str],
) -> list[str]:
    """Rank installed ready chat models for a synchronous `tiiny_delegate` role, excluding caller & auxiliary."""
    pool = [
        reg.records[m]
        for m in reg.chat_models()
        if m not in exclude_ids
        and reg.records[m].installed_ready
        and 'text' in reg.records[m].routes
        and 'prompt_enhance' not in reg.records[m].routes
    ]
    if not pool:
        return []

    def _score(rec: Any) -> tuple[Any, ...]:
        low = rec.model_id.lower()
        npu = float(rec.npu_usage) if isinstance(rec.npu_usage, (int, float)) else 50.0
        ctx = int(rec.declared_input_limit or 0)
        has_reasoning = any(s.lower() == 'reasoning' for s in (rec.supported or ())) or len(rec.thinking_modes) > 2
        is_controllable = ('off' in rec.thinking_modes or any(m.startswith('level:') for m in rec.thinking_modes))
        is_coder = ('coder' in low or 'code' in low)
        is_deep = ('flint' in low or 'sage' in low or 'occamy' in low)
        is_always_deep = (('flint' in low or 'sage' in low) and not is_controllable)
        is_uncensored = any(tok in low for tok in ('uncensored', 'abliterated', 'heretic'))
        is_balanced = (npu <= 75.0 and not is_coder)

        if role == 'coding':
            return (not is_coder, not is_deep, -npu, -ctx, rec.model_id)
        if role == 'deep_coding':
            return (not is_deep, not has_reasoning, is_coder, -npu, -ctx, rec.model_id)
        if role == 'uncensored':
            return (not is_uncensored, not is_balanced, -npu, -ctx, rec.model_id)
        if role == 'reviewer':
            # Prefer fast, effort-controllable balanced models for crisp reviews; reserve always-on deep models for deep_coding
            return (not is_balanced, is_always_deep, not is_controllable, not has_reasoning, -npu, -ctx, rec.model_id)
        # general
        return (not is_balanced, is_always_deep, not has_reasoning, -ctx, -npu, rec.model_id)

    pool.sort(key=_score)
    return [r.model_id for r in pool]


_DELEGATE_LIVE_FILENAME = 'tiiny-delegate-live.json'
_DELEGATE_CANCEL_FILENAME = 'tiiny-delegate-cancel.json'
_DELEGATE_LIVE_MAX_TEXT = 32000
_DELEGATE_LIVE_MAX_HISTORY = 5


def resolve_delegate_live_path(live_path: Path | None = None) -> Path:
    return Path(live_path) if live_path is not None else (resolve_hermes_home() / _DELEGATE_LIVE_FILENAME)


def resolve_delegate_cancel_path(live_path: Path | None = None) -> Path:
    lp = resolve_delegate_live_path(live_path)
    return lp.parent / _DELEGATE_CANCEL_FILENAME


def request_cancel_tiiny_delegate(*, run_id: str | None = None, live_path: Path | None = None) -> dict[str, Any]:
    """Signal an active `tiiny_delegate` SSE stream to stop cleanly and return partial findings."""
    lp = resolve_delegate_live_path(live_path)
    cp = resolve_delegate_cancel_path(lp)
    target_id = str(run_id or '').strip()
    if not target_id:
        st = _read_delegate_live_raw(lp)
        act = st.get('active')
        if isinstance(act, dict) and act.get('status') == 'running' and act.get('run_id'):
            target_id = str(act['run_id'])
        else:
            target_id = '*'
    try:
        cp.parent.mkdir(parents=True, exist_ok=True)
        payload = {'run_id': target_id, 'requested_at': time.time()}
        tmp = cp.with_name(f'.{cp.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(payload), encoding='utf-8')
        os.chmod(tmp, 0o600)
        os.replace(tmp, cp)
        return {'ok': True, 'cancel_requested': True, 'run_id': target_id}
    except OSError as exc:
        return {'ok': False, 'error': str(exc)}


def _is_delegate_cancel_requested(cancel_path: Path, run_id: str, started_wall: float) -> bool:
    if not cancel_path.is_file():
        return False
    try:
        data = json.loads(cancel_path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return False
        req_at = float(data.get('requested_at') or 0.0)
        if req_at < (started_wall - 1.0):
            return False
        rid = str(data.get('run_id') or '*')
        return rid in ('*', run_id)
    except Exception:
        return False


def _detect_stream_degeneration(text: str) -> str | None:
    """Ultra-strict verbatim infinite-loop detector (zero false positives on checkmarks, tables, or code).

    Triggers ONLY when the exact same >=120-character non-trivial block repeats 6+ times consecutively
    within the trailing 1500 characters (~720+ identical looped characters).
    """
    if not text or len(text) < 2400:
        return None
    tail = text[-1500:]
    seg = tail[-120:]
    if len(set(seg.strip())) < 12:
        return None
    if tail.count(seg) >= 6:
        return 'verbatim_infinite_loop'
    return None


def clear_tiiny_delegate_history(*, live_path: Path | None = None) -> dict[str, Any]:
    """Clear stored `tiiny_delegate` history buffer (preserving any currently running delegation)."""
    path = resolve_delegate_live_path(live_path)
    try:
        state = _read_delegate_live_raw(path)
        act = state.get('active')
        keep_active = act if (isinstance(act, dict) and act.get('status') == 'running') else None
        new_state = {
            'schema': 1,
            'updated_at': time.time(),
            'active': keep_active,
            'history': [],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(new_state, ensure_ascii=False), encoding='utf-8')
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return {'ok': True, 'cleared': True, 'kept_running': bool(keep_active)}
    except OSError as exc:
        return {'ok': False, 'error': str(exc)}


def manage_delegate_tools_mode(
    *,
    mode: str | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Read or update `tiiny_delegate` specialist tools mode (`consult_only`, `read_only`, `full_agent`)."""
    try:
        store = resolve_profile_store(profile_path)
        if mode is None:
            cur = store.get_delegate_tools_mode()
            return {
                'ok': True,
                'delegate_tools_mode': cur,
                'valid_modes': sorted(VALID_DELEGATE_TOOLS_MODES),
                'default': DEFAULT_DELEGATE_TOOLS_MODE,
                'updated': False,
            }
        norm = str(mode).strip().lower()
        if norm not in VALID_DELEGATE_TOOLS_MODES:
            return {
                'ok': False,
                'error_code': 'INVALID_DELEGATE_TOOLS_MODE',
                'error': f'Invalid mode {mode!r}. Expected one of: consult_only, read_only, full_agent.',
            }
        saved = store.set_delegate_tools_mode(norm)
        return {
            'ok': True,
            'delegate_tools_mode': saved,
            'valid_modes': sorted(VALID_DELEGATE_TOOLS_MODES),
            'default': DEFAULT_DELEGATE_TOOLS_MODE,
            'updated': True,
        }
    except (OSError, ValueError) as exc:
        return {'ok': False, 'error_code': type(exc).__name__, 'error': str(exc)}


def manage_external_busy_policy(
    *,
    policy: str | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Read or update external NPU busy behavior (`notify_fast` [default] or `wait_queue`)."""
    try:
        store = resolve_profile_store(profile_path)
        if policy is None:
            cur = store.get_external_busy_policy()
            return {
                'ok': True,
                'external_busy_policy': cur,
                'valid_policies': sorted(VALID_EXTERNAL_BUSY_POLICIES),
                'default': DEFAULT_EXTERNAL_BUSY_POLICY,
                'updated': False,
            }
        norm = str(policy).strip().lower()
        if norm not in VALID_EXTERNAL_BUSY_POLICIES:
            return {
                'ok': False,
                'error_code': 'INVALID_EXTERNAL_BUSY_POLICY',
                'error': f'Invalid policy {policy!r}. Expected one of: notify_fast, wait_queue.',
            }
        saved = store.set_external_busy_policy(norm)
        return {
            'ok': True,
            'external_busy_policy': saved,
            'valid_policies': sorted(VALID_EXTERNAL_BUSY_POLICIES),
            'default': DEFAULT_EXTERNAL_BUSY_POLICY,
            'updated': True,
        }
    except (OSError, ValueError) as exc:
        return {'ok': False, 'error_code': type(exc).__name__, 'error': str(exc)}


def _compute_delegate_budgets(rec: Any, *, is_reasoning_model: bool) -> dict[str, int]:
    """Scale input file/context budgets and output max_tokens dynamically to the target model's declared context window."""
    raw_ctx = getattr(rec, 'declared_input_limit', None) or getattr(rec, 'declared_context_window', None)
    ctx_limit = int(raw_ctx) if isinstance(raw_ctx, int) and raw_ctx >= 4096 else 131072
    max_total_files = min(80000, max(8000, int(ctx_limit * 0.45 * 4)))
    max_per_file = min(24000, max(4000, max_total_files // 3))
    max_context_chars = min(24000, max(4000, int(ctx_limit * 0.15 * 4)))
    max_output_cap = min(32768, max(2048, int(ctx_limit * 0.25)))
    default_max_tokens = min(max_output_cap, 24576 if is_reasoning_model else 8192)
    floor_tokens = min(max_output_cap, 16384) if is_reasoning_model else 256
    return {
        'context_limit': ctx_limit,
        'max_total_files': max_total_files,
        'max_per_file': max_per_file,
        'max_context_chars': max_context_chars,
        'max_output_cap': max_output_cap,
        'default_max_tokens': default_max_tokens,
        'floor_tokens': floor_tokens,
    }


_DELEGATE_DANGEROUS_CMD_RE = re.compile(
    r'(?:^|\s|;|&&|\|\|)(?:sudo|su|rm\s+-rf\s+/|mkfs|dd\s+if=|shutdown|reboot|poweroff|systemctl|chmod\s+777\s+/|curl\b.*\|\s*(?:ba)?sh|wget\b.*\|\s*(?:ba)?sh)',
    re.IGNORECASE,
)


def _build_specialist_tools_schema(mode: str) -> list[dict[str, Any]]:
    """Build compact OpenAI function-calling tool schemas for `read_only` or `full_agent` specialist runs."""
    tools: list[dict[str, Any]] = [
        {
            'type': 'function',
            'function': {
                'name': 'read_file',
                'description': 'Read lines from a project text file (line-numbered).',
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'path': {'type': 'string', 'description': 'File path (absolute or relative to working_dir).'},
                        'start_line': {'type': 'integer', 'description': '1-based start line (default 1).'},
                        'end_line': {'type': 'integer', 'description': '1-based inclusive end line (default start_line+240).'},
                    },
                    'required': ['path'],
                },
            },
        },
        {
            'type': 'function',
            'function': {
                'name': 'list_dir',
                'description': 'List files and subdirectories inside a directory.',
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'path': {'type': 'string', 'description': 'Directory path (defaults to working_dir).'},
                    },
                },
            },
        },
        {
            'type': 'function',
            'function': {
                'name': 'grep_files',
                'description': 'Search for a text or regex pattern across project files.',
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'pattern': {'type': 'string', 'description': 'Regex or literal substring to search for.'},
                        'path': {'type': 'string', 'description': 'Directory or file to search (defaults to working_dir).'},
                    },
                    'required': ['pattern'],
                },
            },
        },
    ]
    if mode == 'full_agent':
        tools.extend([
            {
                'type': 'function',
                'function': {
                    'name': 'edit_file',
                    'description': 'Replace an exact target snippet in a project file inside working_dir.',
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'path': {'type': 'string', 'description': 'File path inside working_dir.'},
                            'target': {'type': 'string', 'description': 'Exact existing text to replace.'},
                            'replacement': {'type': 'string', 'description': 'Replacement text.'},
                        },
                        'required': ['path', 'target', 'replacement'],
                    },
                },
            },
            {
                'type': 'function',
                'function': {
                    'name': 'write_file',
                    'description': 'Create or overwrite a file inside working_dir.',
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'path': {'type': 'string', 'description': 'File path inside working_dir.'},
                            'content': {'type': 'string', 'description': 'Full file contents.'},
                        },
                        'required': ['path', 'content'],
                    },
                },
            },
            {
                'type': 'function',
                'function': {
                    'name': 'run_command',
                    'description': 'Run a safe verification or test command inside working_dir (timeout 60s).',
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'command': {'type': 'string', 'description': 'Shell command to run (e.g. python3 -m unittest).'},
                        },
                        'required': ['command'],
                    },
                },
            },
        ])
    return tools


def _resolve_specialist_path(raw_path: str, work_root: Path) -> Path:
    p = Path(str(raw_path or '').strip()).expanduser()
    if not p.is_absolute():
        p = work_root / p
    return p.resolve()


def _is_within_dir(target: Path, root: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _execute_specialist_tool(
    name: str,
    args: dict[str, Any],
    *,
    mode: str,
    work_root: Path,
    hermes_home: Path,
    files_created: set[str],
    files_modified: set[str],
    commands_run: list[dict[str, Any]],
) -> tuple[bool, str, str]:
    """Execute one sandboxed specialist tool call; returns (ok, summary, result_text)."""
    try:
        if name == 'list_dir':
            p = _resolve_specialist_path(str(args.get('path') or '.'), work_root)
            if not p.is_dir():
                return False, f'not a dir: {p}', json.dumps({'ok': False, 'error': f'Not a directory: {p}'})
            if _is_within_dir(p, hermes_home):
                return False, 'blocked ~/.hermes', json.dumps({'ok': False, 'error': 'Access to Hermes home is blocked.'})
            entries = []
            for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name))[:120]:
                if child.name in ('.git', '__pycache__', 'node_modules'):
                    continue
                entries.append(child.name + ('/' if child.is_dir() else ''))
            return True, f'{p.name}/ ({len(entries)} items)', json.dumps({'ok': True, 'path': str(p), 'entries': entries})

        if name == 'read_file':
            p = _resolve_specialist_path(str(args.get('path') or ''), work_root)
            if _is_sensitive_file_path(p) or _is_within_dir(p, hermes_home):
                return False, f'blocked: {p.name}', json.dumps({'ok': False, 'error': 'Sensitive path blocked.'})
            if not p.is_file():
                return False, f'missing: {p.name}', json.dumps({'ok': False, 'error': f'File not found: {p}'})
            raw = p.read_bytes()
            if b'\x00' in raw[:2048]:
                return False, f'binary: {p.name}', json.dumps({'ok': False, 'error': 'Binary file skipped.'})
            lines = raw.decode('utf-8', errors='replace').splitlines()
            s_ln = max(1, int(args.get('start_line') or 1))
            e_ln = int(args.get('end_line') or (s_ln + 240))
            e_ln = max(s_ln, min(len(lines), e_ln, s_ln + 300))
            numbered = '\n'.join(f'{i}|{lines[i - 1]}' for i in range(s_ln, e_ln + 1))[:16000]
            return True, f'{p.name} L{s_ln}-{e_ln}', json.dumps({'ok': True, 'path': str(p), 'total_lines': len(lines), 'content': numbered})

        if name == 'grep_files':
            pat = str(args.get('pattern') or '').strip()
            if not pat:
                return False, 'empty pattern', json.dumps({'ok': False, 'error': 'pattern is required.'})
            base = _resolve_specialist_path(str(args.get('path') or '.'), work_root)
            if _is_within_dir(base, hermes_home):
                return False, 'blocked ~/.hermes', json.dumps({'ok': False, 'error': 'Access to Hermes home is blocked.'})
            try:
                rx = re.compile(pat, re.IGNORECASE)
            except re.error:
                rx = re.compile(re.escape(pat), re.IGNORECASE)
            matches: list[str] = []
            targets = [base] if base.is_file() else [
                f for f in sorted(base.rglob('*'))
                if f.is_file() and not any(part in ('.git', '__pycache__', 'node_modules', '.venv', 'venv') for part in f.parts)
            ]
            for fp in targets[:200]:
                if _is_sensitive_file_path(fp):
                    continue
                try:
                    raw = fp.read_bytes()
                    if b'\x00' in raw[:1024] or len(raw) > 512 * 1024:
                        continue
                    for idx, ln in enumerate(raw.decode('utf-8', errors='replace').splitlines(), 1):
                        if rx.search(ln):
                            rel = str(fp.relative_to(work_root)) if _is_within_dir(fp, work_root) else str(fp)
                            matches.append(f'{rel}:{idx}: {ln[:200]}')
                            if len(matches) >= 60:
                                break
                except OSError:
                    continue
                if len(matches) >= 60:
                    break
            return True, f'grep {pat!r} ({len(matches)} hits)', json.dumps({'ok': True, 'pattern': pat, 'matches': matches})

        if mode != 'full_agent':
            return False, f'{name} disabled in {mode}', json.dumps({'ok': False, 'error': f'Tool {name!r} is disabled in {mode} mode.'})

        if name == 'edit_file':
            p = _resolve_specialist_path(str(args.get('path') or ''), work_root)
            if _is_sensitive_file_path(p) or _is_within_dir(p, hermes_home) or not _is_within_dir(p, work_root):
                return False, f'write blocked: {p}', json.dumps({'ok': False, 'error': f'Write outside working_dir ({work_root}) or to sensitive path is blocked.'})
            if not p.is_file():
                return False, f'missing: {p.name}', json.dumps({'ok': False, 'error': f'File not found: {p}'})
            target = str(args.get('target') or '')
            replacement = str(args.get('replacement') or '')
            if not target:
                return False, 'empty target', json.dumps({'ok': False, 'error': 'target is required.'})
            orig = p.read_text(encoding='utf-8')
            count = orig.count(target)
            if count == 0:
                return False, f'target not found in {p.name}', json.dumps({'ok': False, 'error': 'Exact target text not found in file.'})
            updated = orig.replace(target, replacement, 1)
            p.write_text(updated, encoding='utf-8')
            files_modified.add(str(p))
            return True, f'edited {p.name} ({len(updated) - len(orig):+d} chars)', json.dumps({'ok': True, 'path': str(p), 'replaced': 1, 'bytes': len(updated)})

        if name == 'write_file':
            p = _resolve_specialist_path(str(args.get('path') or ''), work_root)
            if _is_sensitive_file_path(p) or _is_within_dir(p, hermes_home) or not _is_within_dir(p, work_root):
                return False, f'write blocked: {p}', json.dumps({'ok': False, 'error': f'Write outside working_dir ({work_root}) or to sensitive path is blocked.'})
            existed = p.is_file()
            content_str = str(args.get('content') or '')
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content_str, encoding='utf-8')
            if existed:
                files_modified.add(str(p))
            else:
                files_created.add(str(p))
            return True, f'{"updated" if existed else "created"} {p.name} ({len(content_str)} chars)', json.dumps({'ok': True, 'path': str(p), 'created': not existed, 'bytes': len(content_str)})

        if name == 'run_command':
            cmd = str(args.get('command') or '').strip()
            if not cmd:
                return False, 'empty cmd', json.dumps({'ok': False, 'error': 'command is required.'})
            if _DELEGATE_DANGEROUS_CMD_RE.search(cmd):
                return False, 'dangerous cmd blocked', json.dumps({'ok': False, 'error': 'Dangerous command blocked by specialist sandbox.'})
            proc = subprocess.run(
                ['/bin/bash', '-lc', cmd],
                cwd=str(work_root),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            combined = ((proc.stdout or '') + ('\n' + proc.stderr if proc.stderr else '')).strip()
            preview = combined[:4000]
            commands_run.append({'command': cmd, 'exit_code': proc.returncode, 'output_preview': preview[:800]})
            return (proc.returncode == 0), f'cmd exit={proc.returncode}: {cmd[:48]}', json.dumps({'ok': proc.returncode == 0, 'exit_code': proc.returncode, 'output': preview})

        return False, f'unknown tool {name}', json.dumps({'ok': False, 'error': f'Unknown tool: {name}'})
    except subprocess.TimeoutExpired:
        commands_run.append({'command': str(args.get('command') or ''), 'exit_code': -1, 'output_preview': 'timeout (60s)'})
        return False, 'command timeout (60s)', json.dumps({'ok': False, 'error': 'Command timed out after 60s.'})
    except Exception as exc:
        return False, f'error: {exc}', json.dumps({'ok': False, 'error': str(exc)})


def _read_delegate_live_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {'schema': 1, 'updated_at': 0.0, 'active': None, 'history': []}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            return {
                'schema': 1,
                'updated_at': float(data.get('updated_at') or 0.0),
                'active': data.get('active') if isinstance(data.get('active'), dict) else None,
                'history': data.get('history') if isinstance(data.get('history'), list) else [],
            }
    except Exception:
        pass
    return {'schema': 1, 'updated_at': 0.0, 'active': None, 'history': []}


def _write_delegate_live_state(path: Path, entry: dict[str, Any], *, finalize: bool = False) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        state = _read_delegate_live_raw(path)
        clean_entry = dict(entry)
        if isinstance(clean_entry.get('reasoning_text'), str) and len(clean_entry['reasoning_text']) > _DELEGATE_LIVE_MAX_TEXT:
            clean_entry['reasoning_text'] = clean_entry['reasoning_text'][-_DELEGATE_LIVE_MAX_TEXT:]
            clean_entry['reasoning_window_trimmed'] = True
        if isinstance(clean_entry.get('response_text'), str) and len(clean_entry['response_text']) > _DELEGATE_LIVE_MAX_TEXT:
            clean_entry['response_text'] = clean_entry['response_text'][-_DELEGATE_LIVE_MAX_TEXT:]
            clean_entry['response_window_trimmed'] = True

        state['updated_at'] = time.time()
        state['active'] = clean_entry
        if finalize:
            hist = [h for h in state['history'] if isinstance(h, dict) and h.get('run_id') != clean_entry.get('run_id')]
            hist.insert(0, clean_entry)
            state['history'] = hist[:_DELEGATE_LIVE_MAX_HISTORY]

        tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        pass


def get_tiiny_delegate_live(*, live_path: Path | None = None) -> dict[str, Any]:
    """Return the live streaming state of the current/latest `tiiny_delegate` run plus recent history."""
    path = resolve_delegate_live_path(live_path)
    state = _read_delegate_live_raw(path)
    active = state.get('active')
    now = time.time()
    if isinstance(active, dict) and active.get('status') == 'running':
        started_at = float(active.get('started_at') or 0.0)
        if started_at > 0:
            elapsed = max(0.0, round(now - started_at, 1))
            active = dict(active)
            active['elapsed_seconds'] = elapsed
            if (now - float(state.get('updated_at') or started_at)) > 1800.0:
                active['status'] = 'interrupted'
                active['phase'] = 'interrupted'
    return {
        'ok': True,
        'schema': 1,
        'updated_at': state.get('updated_at') or 0.0,
        'active': active,
        'history': state.get('history') or [],
    }


def delegate_tiiny_task(
    *,
    task: str,
    role: str = 'reviewer',
    model: str = 'auto',
    context: str = '',
    files: list[str] | None = None,
    working_dir: str | None = None,
    tools_mode: str | None = None,
    reasoning_effort: str | None = None,
    max_tokens: int | None = None,
    caller_model: str | None = None,
    client: GatewayClient | None = None,
    profile_path: Path | None = None,
    config_path: Path | None = None,
    live_path: Path | None = None,
    post_fn: Any = None,
) -> dict[str, Any]:
    """Synchronously delegate a focused task (coding fix, independent audit, second opinion) to another Tiiny model.

    Designed specifically for single-NPU Tiiny Pocket Lab:
      - Blocks until the specialist completes (zero parallel NPU thrashing, zero mid-call bg-review collisions).
      - Streams SSE tokens live to `~/.hermes/tiiny-delegate-live.json` so Tiiny Lab UI displays live Thinking & Response.
      - Forbids self-delegation (never picks the caller's own model).
      - Protects the reserved Auxiliary service model (e.g. Qwen3.5-9B-Turbo) from being selected for heavy work.
      - Uses cold `/catalog` capabilities & saved model profiles automatically (never loads models just to inspect them).
    """
    start = time.monotonic()
    started_wall = time.time()
    run_id = f'del_{time.strftime("%Y%m%d_%H%M%S")}_{secrets.token_hex(3)}'
    live_file = resolve_delegate_live_path(live_path)
    live_entry: dict[str, Any] | None = None
    try:
        clean_task = str(task or '').strip()
        if not clean_task:
            return {'ok': False, 'error_code': 'TASK_REQUIRED', 'error': 'A non-empty `task` description is required.'}

        norm_role = str(role or 'reviewer').strip().lower()
        if norm_role not in _DELEGATE_ROLE_PROMPTS:
            norm_role = 'reviewer'

        gw = client or resolve_client()
        reg = DynamicRegistry(gw.catalog(), gw.models())
        store = resolve_profile_store(profile_path)
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')

        eff_caller = str(caller_model or '').strip()
        if not eff_caller and cfg.is_file():
            eff_caller = str(read_default_model_from_config(cfg) or '').strip()

        residency_mode = store.get_residency_mode()
        aux_cfg = store.get_auxiliary_settings()
        reserved_aux = ''
        if residency_mode == 'multi_fit' and aux_cfg.get('enabled'):
            reserved_aux = str(aux_cfg.get('model') or '').strip()
            if not reserved_aux:
                reserved_aux = str(choose_lightest_auxiliary_model(reg, exclude_model=eff_caller) or '').strip()

        exclude_ids = {m for m in (eff_caller, reserved_aux) if m}
        ranked_alternatives = _select_delegate_specialist(reg, role=norm_role, exclude_ids=exclude_ids)
        if not ranked_alternatives and eff_caller:
            ranked_alternatives = _select_delegate_specialist(reg, role=norm_role, exclude_ids={eff_caller})

        req_model = str(model or 'auto').strip()
        chosen_id: str | None = None
        if req_model and req_model.lower() != 'auto':
            rec = reg.records.get(req_model)
            if rec is None:
                low = req_model.lower()
                matches = [m for m in reg.chat_models() if low in m.lower()]
                if len(matches) == 1:
                    rec = reg.records[matches[0]]
            if rec is None or not rec.installed_ready or 'text' not in rec.routes or 'prompt_enhance' in rec.routes:
                return {
                    'ok': False,
                    'error_code': 'MODEL_NOT_AVAILABLE',
                    'error': f'Requested model {req_model!r} is not an installed chat model on Tiiny Pocket Lab.',
                    'alternatives': ranked_alternatives[:5],
                }
            if eff_caller and rec.model_id == eff_caller:
                return {
                    'ok': False,
                    'error_code': 'SELF_DELEGATION_BLOCKED',
                    'error': (
                        f'Cannot delegate to {rec.model_id!r} because it is your own active model. '
                        'Pick a distinct specialist model or pass model="auto" with a role.'
                    ),
                    'caller_model': eff_caller,
                    'alternatives': ranked_alternatives[:5],
                }
            if reserved_aux and rec.model_id == reserved_aux:
                return {
                    'ok': False,
                    'error_code': 'AUXILIARY_MODEL_RESERVED',
                    'error': (
                        f'Model {rec.model_id!r} is reserved as the background Auxiliary service model '
                        '(Smart Approval, compression, background review). Pick another specialist or pass model="auto".'
                    ),
                    'reserved_auxiliary_model': reserved_aux,
                    'alternatives': ranked_alternatives[:5],
                }
            chosen_id = rec.model_id
        else:
            if not ranked_alternatives:
                return {
                    'ok': False,
                    'error_code': 'NO_DISTINCT_SPECIALIST',
                    'error': 'No distinct installed Tiiny chat model is available for delegation.',
                    'caller_model': eff_caller or None,
                }
            chosen_id = ranked_alternatives[0]

        chosen_rec = reg.records[chosen_id]

        is_reasoning_model = (
            any(s.lower() == 'reasoning' for s in (chosen_rec.supported or ()))
            or 'on' in chosen_rec.thinking_modes
            or any(m.startswith('level:') for m in chosen_rec.thinking_modes)
        )
        budgets = _compute_delegate_budgets(chosen_rec, is_reasoning_model=is_reasoning_model)

        # Safely attach requested local files (skipping secrets/binaries, scaled to target model's context window)
        files_included: list[dict[str, Any]] = []
        files_skipped: list[dict[str, Any]] = []
        file_blocks: list[str] = []
        total_file_chars = 0
        max_per_file = budgets['max_per_file']
        max_total_files = budgets['max_total_files']
        included_paths: list[Path] = []
        if isinstance(files, list):
            for raw_fp in files[:16]:
                if not isinstance(raw_fp, str) or not raw_fp.strip():
                    continue
                p = Path(raw_fp.strip()).expanduser()
                if _is_sensitive_file_path(p):
                    files_skipped.append({'path': str(p), 'reason': 'sensitive_file_blocked'})
                    continue
                if not p.is_file():
                    files_skipped.append({'path': str(p), 'reason': 'not_found'})
                    continue
                if total_file_chars >= max_total_files:
                    files_skipped.append({'path': str(p), 'reason': 'total_context_budget_reached'})
                    continue
                try:
                    raw_bytes = p.read_bytes()
                    if b'\x00' in raw_bytes[:2048]:
                        files_skipped.append({'path': str(p), 'reason': 'binary_file_skipped'})
                        continue
                    text = raw_bytes.decode('utf-8', errors='replace')
                except OSError as exc:
                    files_skipped.append({'path': str(p), 'reason': f'read_error:{exc}'})
                    continue
                budget = min(max_per_file, max_total_files - total_file_chars)
                truncated = len(text) > budget
                snippet = text[:budget] + ('\n... [truncated]' if truncated else '')
                total_file_chars += len(snippet)
                files_included.append({'path': str(p), 'chars': len(snippet), 'truncated': truncated})
                included_paths.append(p.resolve())
                file_blocks.append(f'### File: {p}\n```\n{snippet}\n```')

        # Resolve effective specialist tools mode (`consult_only` | `read_only` | `full_agent`)
        raw_tmode = str(tools_mode or store.get_delegate_tools_mode() or DEFAULT_DELEGATE_TOOLS_MODE).strip().lower()
        if raw_tmode not in VALID_DELEGATE_TOOLS_MODES:
            raw_tmode = DEFAULT_DELEGATE_TOOLS_MODE
        model_supports_tools = (
            'tool_use' in (chosen_rec.routes or ())
            or any(s.lower() == 'tool use' for s in (chosen_rec.supported or ()))
        )
        eff_tools_mode = raw_tmode if (raw_tmode != 'consult_only' and model_supports_tools) else 'consult_only'

        # Resolve sandboxed working directory for specialist tool use
        work_root: Path | None = None
        if eff_tools_mode != 'consult_only':
            if isinstance(working_dir, str) and working_dir.strip():
                cand = Path(working_dir.strip()).expanduser().resolve()
                if cand.is_dir():
                    work_root = cand
            if work_root is None and included_paths:
                try:
                    common = Path(os.path.commonpath([str(p.parent) for p in included_paths]))
                    if common.is_dir() and str(common) not in ('/', str(Path.home())):
                        work_root = common
                except ValueError:
                    work_root = included_paths[0].parent
            if work_root is None:
                work_root = Path.cwd().resolve()

        user_parts = [f'## Task\n{clean_task}']
        clean_ctx = str(context or '').strip()
        if clean_ctx:
            user_parts.append(f'## Context & Evidence\n{clean_ctx[:budgets["max_context_chars"]]}')
        if file_blocks:
            user_parts.append('## Attached Project Files\n' + '\n\n'.join(file_blocks))

        eff_max_tokens = budgets['default_max_tokens']
        if isinstance(max_tokens, int) and not isinstance(max_tokens, bool):
            eff_max_tokens = max(budgets['floor_tokens'], min(budgets['max_output_cap'], max_tokens))

        eff_reasoning = str(reasoning_effort).strip().lower() if isinstance(reasoning_effort, str) and reasoning_effort.strip() else ''
        if not eff_reasoning and norm_role == 'reviewer' and 'level:low' in chosen_rec.thinking_modes:
            eff_reasoning = 'low'

        sys_prompt = _DELEGATE_ROLE_PROMPTS[norm_role]
        specialist_tools: list[dict[str, Any]] | None = None
        if eff_tools_mode == 'read_only' and work_root is not None:
            specialist_tools = _build_specialist_tools_schema('read_only')
            sys_prompt += (
                f' You have read-only project tools (`read_file`, `list_dir`, `grep_files`) rooted at `{work_root}`. '
                'Use them selectively to verify facts before concluding; do not waste steps.'
            )
        elif eff_tools_mode == 'full_agent' and work_root is not None:
            specialist_tools = _build_specialist_tools_schema('full_agent')
            sys_prompt += (
                f' You have project tools (`read_file`, `list_dir`, `grep_files`, `edit_file`, `write_file`, `run_command`) '
                f'sandboxed strictly inside `{work_root}`. Apply concrete fixes, verify with tests, and finish with a concise summary of exact changes.'
            )

        messages: list[dict[str, Any]] = [
            {'role': 'system', 'content': sys_prompt},
            {'role': 'user', 'content': '\n\n'.join(user_parts)},
        ]
        payload: dict[str, Any] = {
            'model': chosen_id,
            'messages': messages,
            'max_tokens': eff_max_tokens,
            'stream': False,
        }
        if specialist_tools:
            payload['tools'] = specialist_tools
            payload['tool_choice'] = 'auto'
        if eff_reasoning:
            payload['reasoning_effort'] = eff_reasoning

        # Apply saved model profile & Thinking wire translation cleanly (session_id=None -> never alters model.default!)
        from .llm_middleware import rewrite_tiiny_request
        base_v1 = f'{gw.base_url.rstrip("/")}/v1'
        rewritten = rewrite_tiiny_request(
            payload,
            model=chosen_id,
            base_url=base_v1,
            session_id=None,
            profile_store=store,
            registry=reg,
            config_path=cfg,
        )
        wire_payload = dict(rewritten['request']) if isinstance(rewritten, dict) and isinstance(rewritten.get('request'), dict) else dict(payload)
        # Merge extra_body keys into top-level JSON body for direct HTTP /v1/chat/completions call
        eb = wire_payload.pop('extra_body', None)
        if isinstance(eb, dict):
            for k, v in eb.items():
                wire_payload.setdefault(k, v)
        extra_hdrs = wire_payload.pop('extra_headers', None)

        try:
            tool_to = int(store.get_timeouts()['hermes_tool_timeout_seconds'])
        except Exception:
            tool_to = DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS
        req_timeout = float(max(120, min(tool_to - 60, 1200)))

        cancel_file = resolve_delegate_cancel_path(live_file)
        try:
            if cancel_file.is_file() and not _is_delegate_cancel_requested(cancel_file, run_id, started_wall):
                cancel_file.unlink(missing_ok=True)
        except OSError:
            pass

        tool_trace: list[dict[str, Any]] = []
        files_created_set: set[str] = set()
        files_modified_set: set[str] = set()
        commands_run_list: list[dict[str, Any]] = []
        hermes_home_resolved = resolve_hermes_home().resolve()

        live_entry = {
            'run_id': run_id,
            'status': 'running',
            'phase': 'loading',
            'model_used': chosen_id,
            'role_used': norm_role,
            'tools_mode': eff_tools_mode,
            'working_dir': str(work_root) if work_root is not None else None,
            'caller_model': eff_caller or None,
            'npu_usage_percent': chosen_rec.npu_usage,
            'context_limit': budgets['context_limit'],
            'task': clean_task[:4000],
            'context_chars': len(clean_ctx),
            'files_included': files_included,
            'files_skipped': files_skipped,
            'max_tokens': eff_max_tokens,
            'started_at': started_wall,
            'elapsed_seconds': 0.0,
            'finish_reason': None,
            'truncated': False,
            'steps_used': 0,
            'tool_trace': [],
            'files_created': [],
            'files_modified': [],
            'commands_run': [],
            'reasoning_text': '',
            'response_text': '',
            'reasoning_tokens': 0,
            'response_tokens': 0,
            'reasoning_total_chars': 0,
            'response_total_chars': 0,
            'tokens_per_sec': 0.0,
            'usage': None,
            'error': None,
        }
        _write_delegate_live_state(live_file, live_entry, finalize=False)

        content = ''
        reasoning_txt = ''
        finish_reason: str | None = None
        usage: dict[str, Any] | None = None
        stopped_by_user = False
        anti_loop_reason: str | None = None
        max_steps = 12 if specialist_tools else 1
        steps_used = 0
        all_reasoning_parts: list[str] = []
        total_reasoning_tokens = 0
        total_response_tokens = 0
        first_token_at: float | None = None

        for step_idx in range(1, max_steps + 1):
            steps_used = step_idx
            live_entry['steps_used'] = steps_used
            turn_payload = dict(wire_payload)
            turn_payload['messages'] = messages
            turn_content = ''
            turn_reasoning = ''
            turn_tool_calls: list[dict[str, Any]] = []
            finish_reason = None

            if post_fn is not None:
                resp_obj = post_fn('/v1/chat/completions', turn_payload, req_timeout)
                choices = resp_obj.get('choices') if isinstance(resp_obj, dict) else None
                c0 = choices[0] if (isinstance(choices, list) and choices and isinstance(choices[0], dict)) else {}
                msg = c0.get('message') if isinstance(c0.get('message'), dict) else {}
                turn_content = str(msg.get('content') or '').strip()
                turn_reasoning = str(msg.get('reasoning_content') or msg.get('reasoning') or '').strip()
                raw_tcs = msg.get('tool_calls')
                if isinstance(raw_tcs, list):
                    turn_tool_calls = [tc for tc in raw_tcs if isinstance(tc, dict)]
                fr = c0.get('finish_reason')
                finish_reason = str(fr) if fr is not None else None
                if isinstance(resp_obj, dict) and isinstance(resp_obj.get('usage'), dict):
                    usage = resp_obj['usage']
                if _is_delegate_cancel_requested(cancel_file, run_id, started_wall):
                    stopped_by_user = True
                    finish_reason = 'stopped_by_user'
                else:
                    anti_loop_reason = _detect_stream_degeneration(turn_content) or _detect_stream_degeneration(turn_reasoning)
                    if anti_loop_reason:
                        finish_reason = 'anti_loop_guard'
                        if len(turn_content) > 1600 and _detect_stream_degeneration(turn_content):
                            turn_content = turn_content[:-900].rstrip() + '\n... [stopped by anti-loop guard]'
            else:
                stream_payload = dict(turn_payload)
                stream_payload['stream'] = True
                stream_payload['stream_options'] = {'include_usage': True}
                body_bytes = json.dumps(stream_payload, ensure_ascii=False).encode('utf-8')
                hdrs = {'Content-Type': 'application/json', 'Accept': 'text/event-stream, application/json'}
                tok = getattr(gw, '_key', '')
                if not tok and hasattr(gw, '_headers'):
                    try:
                        auth_h = gw._headers().get('Authorization')
                        if auth_h:
                            hdrs['Authorization'] = auth_h
                    except Exception:
                        pass
                elif tok:
                    hdrs['Authorization'] = f'Bearer {tok}'
                if isinstance(extra_hdrs, dict):
                    for hk, hv in extra_hdrs.items():
                        hdrs[str(hk)] = str(hv)
                req = urllib.request.Request(f'{gw.base_url.rstrip("/")}/v1/chat/completions', data=body_bytes, headers=hdrs, method='POST')
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                tc_acc: dict[int, dict[str, Any]] = {}
                last_flush = time.monotonic()
                last_cancel_check = last_flush
                last_loop_check_len = 0
                with opener.open(req, timeout=req_timeout) as resp:
                    ctype = str(resp.headers.get('Content-Type') or '').lower()
                    if 'text/event-stream' in ctype:
                        for raw_line in resp:
                            now_m = time.monotonic()
                            if (now_m - last_cancel_check) >= 0.25:
                                last_cancel_check = now_m
                                if _is_delegate_cancel_requested(cancel_file, run_id, started_wall):
                                    stopped_by_user = True
                                    finish_reason = 'stopped_by_user'
                                    break
                            line = raw_line.decode('utf-8', errors='replace').strip()
                            if not line or not line.startswith('data:'):
                                continue
                            data_str = line[5:].strip()
                            if data_str == '[DONE]':
                                break
                            try:
                                chunk = json.loads(data_str)
                            except Exception:
                                continue
                            if not isinstance(chunk, dict):
                                continue
                            if isinstance(chunk.get('usage'), dict):
                                usage = chunk['usage']
                            ch_list = chunk.get('choices')
                            if isinstance(ch_list, list) and ch_list and isinstance(ch_list[0], dict):
                                ch0 = ch_list[0]
                                delta = ch0.get('delta') if isinstance(ch0.get('delta'), dict) else {}
                                r_tok = delta.get('reasoning_content') or delta.get('reasoning')
                                if isinstance(r_tok, str) and r_tok:
                                    if first_token_at is None:
                                        first_token_at = now_m
                                    reasoning_parts.append(r_tok)
                                    total_reasoning_tokens += 1
                                    live_entry['phase'] = 'thinking'
                                c_tok = delta.get('content')
                                if isinstance(c_tok, str) and c_tok:
                                    if first_token_at is None:
                                        first_token_at = now_m
                                    content_parts.append(c_tok)
                                    total_response_tokens += 1
                                    live_entry['phase'] = 'writing'
                                d_tcs = delta.get('tool_calls')
                                if isinstance(d_tcs, list):
                                    for dtc in d_tcs:
                                        if not isinstance(dtc, dict):
                                            continue
                                        idx = int(dtc.get('index', 0))
                                        slot = tc_acc.setdefault(idx, {
                                            'id': '',
                                            'type': 'function',
                                            'function': {'name': '', 'arguments': ''},
                                        })
                                        if dtc.get('id'):
                                            slot['id'] = str(dtc['id'])
                                        fn = dtc.get('function')
                                        if isinstance(fn, dict):
                                            if fn.get('name'):
                                                slot['function']['name'] += str(fn['name'])
                                            if fn.get('arguments'):
                                                slot['function']['arguments'] += str(fn['arguments'])
                                if ch0.get('finish_reason') is not None:
                                    finish_reason = str(ch0['finish_reason'])

                            cur_r_text = ''.join(reasoning_parts)
                            cur_c_text = ''.join(content_parts)
                            tot_len = len(cur_r_text) + len(cur_c_text)
                            if (tot_len - last_loop_check_len) >= 240:
                                last_loop_check_len = tot_len
                                anti_loop_reason = _detect_stream_degeneration(cur_c_text) or _detect_stream_degeneration(cur_r_text)
                                if anti_loop_reason:
                                    finish_reason = 'anti_loop_guard'
                                    break

                            if (now_m - last_flush) >= 0.4:
                                full_r = '\n\n'.join(all_reasoning_parts + ([cur_r_text] if cur_r_text else []))
                                gen_dt = max(0.1, (now_m - first_token_at)) if first_token_at is not None else max(0.1, now_m - start)
                                tot_streamed_tok = total_reasoning_tokens + total_response_tokens
                                live_entry['elapsed_seconds'] = round(now_m - start, 1)
                                live_entry['reasoning_text'] = full_r
                                live_entry['response_text'] = cur_c_text
                                live_entry['reasoning_tokens'] = total_reasoning_tokens
                                live_entry['response_tokens'] = total_response_tokens
                                live_entry['reasoning_total_chars'] = len(full_r)
                                live_entry['response_total_chars'] = len(cur_c_text)
                                live_entry['tokens_per_sec'] = round(tot_streamed_tok / gen_dt, 1) if tot_streamed_tok > 0 else 0.0
                                live_entry['usage'] = usage
                                _write_delegate_live_state(live_file, live_entry, finalize=False)
                                last_flush = now_m
                        turn_content = ''.join(content_parts).strip()
                        turn_reasoning = ''.join(reasoning_parts).strip()
                        if tc_acc:
                            turn_tool_calls = [tc_acc[i] for i in sorted(tc_acc.keys())]
                        if anti_loop_reason and len(turn_content) > 1600 and _detect_stream_degeneration(turn_content):
                            turn_content = turn_content[:-900].rstrip() + '\n... [stopped by anti-loop guard]'
                    else:
                        resp_obj = json.loads(resp.read(16 * 1024 * 1024).decode('utf-8'))
                        choices = resp_obj.get('choices') if isinstance(resp_obj, dict) else None
                        c0 = choices[0] if (isinstance(choices, list) and choices and isinstance(choices[0], dict)) else {}
                        msg = c0.get('message') if isinstance(c0.get('message'), dict) else {}
                        turn_content = str(msg.get('content') or '').strip()
                        turn_reasoning = str(msg.get('reasoning_content') or msg.get('reasoning') or '').strip()
                        raw_tcs = msg.get('tool_calls')
                        if isinstance(raw_tcs, list):
                            turn_tool_calls = [tc for tc in raw_tcs if isinstance(tc, dict)]
                        fr = c0.get('finish_reason')
                        finish_reason = str(fr) if fr is not None else None
                        if isinstance(resp_obj, dict) and isinstance(resp_obj.get('usage'), dict):
                            usage = resp_obj['usage']

            if turn_reasoning:
                all_reasoning_parts.append(turn_reasoning)
            reasoning_txt = '\n\n'.join(all_reasoning_parts)
            if turn_content:
                content = turn_content

            if stopped_by_user or anti_loop_reason:
                break

            if specialist_tools and work_root is not None and turn_tool_calls and step_idx < max_steps:
                messages.append({
                    'role': 'assistant',
                    'content': turn_content or '',
                    'tool_calls': turn_tool_calls,
                })
                for tc in turn_tool_calls:
                    tc_id = str(tc.get('id') or f'call_{step_idx}_{secrets.token_hex(3)}')
                    fn = tc.get('function') if isinstance(tc.get('function'), dict) else {}
                    t_name = str(fn.get('name') or '').strip()
                    raw_args = fn.get('arguments')
                    if isinstance(raw_args, dict):
                        t_args = raw_args
                    else:
                        try:
                            t_args = json.loads(str(raw_args or '{}'))
                            if not isinstance(t_args, dict):
                                t_args = {}
                        except Exception:
                            t_args = {}
                    live_entry['phase'] = f'tool:{t_name}'
                    live_entry['elapsed_seconds'] = round(time.monotonic() - start, 1)
                    _write_delegate_live_state(live_file, live_entry, finalize=False)
                    ok_t, sum_t, res_t = _execute_specialist_tool(
                        t_name,
                        t_args,
                        mode=eff_tools_mode,
                        work_root=work_root,
                        hermes_home=hermes_home_resolved,
                        files_created=files_created_set,
                        files_modified=files_modified_set,
                        commands_run=commands_run_list,
                    )
                    tool_trace.append({
                        'step': step_idx,
                        'tool': t_name,
                        'ok': ok_t,
                        'summary': sum_t,
                    })
                    live_entry['tool_trace'] = list(tool_trace)
                    live_entry['files_created'] = sorted(files_created_set)
                    live_entry['files_modified'] = sorted(files_modified_set)
                    live_entry['commands_run'] = list(commands_run_list)
                    _write_delegate_live_state(live_file, live_entry, finalize=False)
                    messages.append({
                        'role': 'tool',
                        'tool_call_id': tc_id,
                        'name': t_name,
                        'content': res_t,
                    })
                    if _is_delegate_cancel_requested(cancel_file, run_id, started_wall):
                        stopped_by_user = True
                        finish_reason = 'stopped_by_user'
                        break
                if stopped_by_user:
                    break
                continue
            break

        # Automatic 1-step continuation: if a reasoning specialist exhausted max_tokens inside Thinking
        # with an empty final response, ask the same already-resident model to write ONLY its concise final answer.
        continued_from_reasoning = False
        if (
            finish_reason == 'length'
            and not content
            and reasoning_txt
            and not stopped_by_user
            and not anti_loop_reason
        ):
            continued_from_reasoning = True
            live_entry['phase'] = 'finalizing'
            live_entry['elapsed_seconds'] = round(time.monotonic() - start, 1)
            live_entry['reasoning_text'] = reasoning_txt
            _write_delegate_live_state(live_file, live_entry, finalize=False)

            cont_payload: dict[str, Any] = {
                'model': chosen_id,
                'messages': [
                    {'role': 'system', 'content': _DELEGATE_ROLE_PROMPTS[norm_role]},
                    {
                        'role': 'user',
                        'content': (
                            f'## Original Task\n{clean_task[:4000]}\n\n'
                            f'## Your Completed Analysis Notes\n{reasoning_txt[-12000:]}\n\n'
                            'You finished analyzing the problem. Now write ONLY your concise, actionable final answer '
                            'and concrete fixes based on your notes above. Do not re-analyze from scratch.'
                        ),
                    },
                ],
                'max_tokens': 8192,
                'stream': False,
            }
            if 'off' in chosen_rec.thinking_modes:
                cont_payload['chat_template_kwargs'] = {'enable_thinking': False}
            elif 'level:low' in chosen_rec.thinking_modes:
                cont_payload['reasoning_effort'] = 'low'

            if post_fn is not None:
                c_resp = post_fn('/v1/chat/completions', cont_payload, min(req_timeout, 300.0))
                c_choices = c_resp.get('choices') if isinstance(c_resp, dict) else None
                c_c0 = c_choices[0] if (isinstance(c_choices, list) and c_choices and isinstance(c_choices[0], dict)) else {}
                c_msg = c_c0.get('message') if isinstance(c_c0.get('message'), dict) else {}
                cont_content = str(c_msg.get('content') or '').strip()
                if cont_content:
                    content = cont_content
                    c_fr = c_c0.get('finish_reason')
                    finish_reason = str(c_fr) if c_fr is not None else 'stop'
            else:
                cont_stream = dict(cont_payload)
                cont_stream['stream'] = True
                cont_stream['stream_options'] = {'include_usage': True}
                c_bytes = json.dumps(cont_stream, ensure_ascii=False).encode('utf-8')
                c_hdrs = {'Content-Type': 'application/json', 'Accept': 'text/event-stream, application/json'}
                tok2 = getattr(gw, '_key', '')
                if tok2:
                    c_hdrs['Authorization'] = f'Bearer {tok2}'
                elif hasattr(gw, '_headers'):
                    try:
                        ah2 = gw._headers().get('Authorization')
                        if ah2:
                            c_hdrs['Authorization'] = ah2
                    except Exception:
                        pass
                c_req = urllib.request.Request(
                    f'{gw.base_url.rstrip("/")}/v1/chat/completions',
                    data=c_bytes,
                    headers=c_hdrs,
                    method='POST',
                )
                c_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                c_parts: list[str] = []
                c_flush = time.monotonic()
                c_cancel_chk = c_flush
                c_fr_val: str | None = None
                try:
                    with c_opener.open(c_req, timeout=min(req_timeout, 360.0)) as c_resp_io:
                        c_ct = str(c_resp_io.headers.get('Content-Type') or '').lower()
                        if 'text/event-stream' in c_ct:
                            for raw_l in c_resp_io:
                                nm = time.monotonic()
                                if (nm - c_cancel_chk) >= 0.25:
                                    c_cancel_chk = nm
                                    if _is_delegate_cancel_requested(cancel_file, run_id, started_wall):
                                        stopped_by_user = True
                                        c_fr_val = 'stopped_by_user'
                                        break
                                ln = raw_l.decode('utf-8', errors='replace').strip()
                                if not ln or not ln.startswith('data:'):
                                    continue
                                ds = ln[5:].strip()
                                if ds == '[DONE]':
                                    break
                                try:
                                    ck = json.loads(ds)
                                except Exception:
                                    continue
                                if not isinstance(ck, dict):
                                    continue
                                chl = ck.get('choices')
                                if isinstance(chl, list) and chl and isinstance(chl[0], dict):
                                    dlt = chl[0].get('delta') if isinstance(chl[0].get('delta'), dict) else {}
                                    ctok = dlt.get('content')
                                    if isinstance(ctok, str) and ctok:
                                        c_parts.append(ctok)
                                        live_entry['phase'] = 'writing'
                                    if chl[0].get('finish_reason') is not None:
                                        c_fr_val = str(chl[0]['finish_reason'])
                                if (nm - c_flush) >= 0.4:
                                    live_entry['elapsed_seconds'] = round(nm - start, 1)
                                    live_entry['response_text'] = ''.join(c_parts)
                                    _write_delegate_live_state(live_file, live_entry, finalize=False)
                                    c_flush = nm
                            cont_content = ''.join(c_parts).strip()
                        else:
                            c_obj = json.loads(c_resp_io.read(8 * 1024 * 1024).decode('utf-8'))
                            c_chs = c_obj.get('choices') if isinstance(c_obj, dict) else None
                            c00 = c_chs[0] if (isinstance(c_chs, list) and c_chs and isinstance(c_chs[0], dict)) else {}
                            cont_content = str((c00.get('message') or {}).get('content') or '').strip()
                            if c00.get('finish_reason') is not None:
                                c_fr_val = str(c00['finish_reason'])
                    if cont_content:
                        content = cont_content
                        finish_reason = c_fr_val or 'stop'
                    elif stopped_by_user:
                        finish_reason = 'stopped_by_user'
                except Exception:
                    pass

        if stopped_by_user:
            try:
                cancel_file.unlink(missing_ok=True)
            except OSError:
                pass

        elapsed_s = round(time.monotonic() - start, 2)
        was_truncated = finish_reason in ('length', 'anti_loop_guard', 'stopped_by_user')

        live_entry['status'] = 'stopped' if stopped_by_user else 'completed'
        live_entry['phase'] = 'stopped' if stopped_by_user else 'done'
        live_entry['elapsed_seconds'] = elapsed_s
        live_entry['finish_reason'] = finish_reason
        live_entry['truncated'] = was_truncated
        live_entry['stopped_by_user'] = stopped_by_user
        live_entry['stopped_reason'] = anti_loop_reason or ('user_stop' if stopped_by_user else None)
        live_entry['continued_from_reasoning'] = continued_from_reasoning
        final_gen_dt = max(0.1, (time.monotonic() - first_token_at)) if first_token_at is not None else max(0.1, elapsed_s)
        final_out_toks = (
            int(usage['completion_tokens'])
            if isinstance(usage, dict) and isinstance(usage.get('completion_tokens'), int) and usage['completion_tokens'] > 0
            else (total_reasoning_tokens + total_response_tokens or max(1, (len(reasoning_txt) + len(content)) // 4) if (reasoning_txt or content) else 0)
        )
        live_entry['steps_used'] = steps_used
        live_entry['tool_trace'] = list(tool_trace)
        live_entry['files_created'] = sorted(files_created_set)
        live_entry['files_modified'] = sorted(files_modified_set)
        live_entry['commands_run'] = list(commands_run_list)
        live_entry['reasoning_text'] = reasoning_txt
        live_entry['response_text'] = content
        live_entry['reasoning_tokens'] = total_reasoning_tokens or (len(reasoning_txt) // 4)
        live_entry['response_tokens'] = total_response_tokens or (len(content) // 4)
        live_entry['reasoning_total_chars'] = len(reasoning_txt)
        live_entry['response_total_chars'] = len(content)
        live_entry['tokens_per_sec'] = round(final_out_toks / final_gen_dt, 1) if final_out_toks > 0 else 0.0
        live_entry['usage'] = usage
        _write_delegate_live_state(live_file, live_entry, finalize=True)

        out: dict[str, Any] = {
            'ok': True,
            'run_id': run_id,
            'model_used': chosen_id,
            'role_used': norm_role,
            'tools_mode': eff_tools_mode,
            'working_dir': str(work_root) if work_root is not None else None,
            'caller_model': eff_caller or None,
            'npu_usage_percent': chosen_rec.npu_usage,
            'context_limit': budgets['context_limit'],
            'elapsed_seconds': elapsed_s,
            'steps_used': steps_used,
            'finish_reason': finish_reason,
            'truncated': was_truncated,
            'stopped_by_user': stopped_by_user,
            'continued_from_reasoning': continued_from_reasoning,
            'response': content,
            'files_included': files_included,
            'files_skipped': files_skipped,
            'tool_trace': tool_trace,
            'files_created': sorted(files_created_set),
            'files_modified': sorted(files_modified_set),
            'commands_run': commands_run_list,
        }
        if anti_loop_reason:
            out['stopped_reason'] = anti_loop_reason
        if reasoning_txt:
            cap = 12000 if (was_truncated or not content) else 4000
            out['reasoning_summary'] = reasoning_txt[:cap]
        if stopped_by_user:
            out['warning'] = (
                'Delegation was manually stopped by the user from Tiiny Lab; '
                'partial findings collected before stop are returned in `response` / `reasoning_summary`.'
            )
        elif anti_loop_reason:
            out['warning'] = (
                f'Specialist stream was stopped early by anti-loop guard ({anti_loop_reason}) to save NPU time; '
                'all clean findings collected before the loop are returned.'
            )
        elif was_truncated and not content:
            out['warning'] = (
                f'Specialist hit max_tokens={eff_max_tokens} during reasoning before writing the final answer. '
                'Partial findings are included in `reasoning_summary`; retry with a higher `max_tokens` or fewer files.'
            )
        if isinstance(usage, dict):
            out['usage'] = usage
        return out
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = exc.read(1024).decode('utf-8', errors='replace').strip()
        except Exception:
            pass
        err_msg = f'HTTP {exc.code}: {detail or exc.reason}'
        if live_entry is not None:
            live_entry['status'] = 'error'
            live_entry['phase'] = 'error'
            live_entry['elapsed_seconds'] = round(time.monotonic() - start, 2)
            live_entry['error'] = err_msg
            _write_delegate_live_state(live_file, live_entry, finalize=True)
        return {
            'ok': False,
            'run_id': run_id,
            'error_code': exc.code,
            'error': err_msg,
            'elapsed_seconds': round(time.monotonic() - start, 2),
        }
    except (GatewayError, OSError, ValueError) as exc:
        err_msg = str(exc)
        if live_entry is not None:
            live_entry['status'] = 'error'
            live_entry['phase'] = 'error'
            live_entry['elapsed_seconds'] = round(time.monotonic() - start, 2)
            live_entry['error'] = err_msg
            _write_delegate_live_state(live_file, live_entry, finalize=True)
        return {
            'ok': False,
            'run_id': run_id,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': err_msg,
            'elapsed_seconds': round(time.monotonic() - start, 2),
        }


def manage_tiiny_profile(
    *,
    action: str,
    model_id: str | None = None,
    settings: dict[str, Any] | None = None,
    client: GatewayClient | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Show, validate+set, apply advisory preset, or reset per-model Tiiny default settings."""
    try:
        store = resolve_profile_store(profile_path)
        act = (action or 'show').strip().lower()

        if act == 'show':
            profiles = store.load()
            if model_id:
                return {
                    'ok': True,
                    'action': 'show',
                    'model_id': model_id,
                    'profile': profiles.get(model_id),
                    'store_path': str(store.path),
                }
            return {
                'ok': True,
                'action': 'show',
                'count': len(profiles),
                'profiles': profiles,
                'store_path': str(store.path),
            }

        if not model_id:
            return {'ok': False, 'error_code': 'MODEL_ID_REQUIRED', 'error': 'model_id is required for set/preset/reset'}

        if act == 'reset':
            removed = store.delete_profile(model_id)
            return {
                'ok': True,
                'action': 'reset',
                'model_id': model_id,
                'removed': removed,
                'store_path': str(store.path),
            }

        # For set & preset: validate strictly against live DynamicRegistry!
        gw = client or resolve_client()
        reg = DynamicRegistry(gw.catalog(), gw.models())

        if act == 'preset':
            preset = recommended_preset_for_model(model_id, reg)
            if preset is None:
                return {
                    'ok': False,
                    'error_code': 'NO_RECOMMENDED_PRESET',
                    'error': f'No built-in advisory preset exists for {model_id!r}; use set with explicit fields.',
                }
            saved = store.set_profile(model_id, preset, registry=reg)
            return {
                'ok': True,
                'action': 'preset',
                'model_id': model_id,
                'profile': saved,
                'store_path': str(store.path),
            }

        if act == 'set':
            entry = dict(settings or {})
            saved = store.set_profile(model_id, entry, registry=reg)
            return {
                'ok': True,
                'action': 'set',
                'model_id': model_id,
                'profile': saved,
                'store_path': str(store.path),
            }

        return {'ok': False, 'error_code': 'UNKNOWN_ACTION', 'error': f'Unsupported profile action: {action!r}'}
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def manage_residency_mode(
    *,
    mode: str | None = None,
    profile_path: Path | None = None,
    config_path: Path | None = None,
    client: GatewayClient | None = None,
) -> dict[str, Any]:
    """Get or set global NPU residency mode (`multi_fit` default vs `single_model` exclusive)."""
    try:
        store = resolve_profile_store(profile_path)
        if mode is None:
            return {
                'ok': True,
                'residency_mode': store.get_residency_mode(),
                'store_path': str(store.path),
            }
        saved = store.set_residency_mode(mode.strip().lower())
        # Auto-pause auxiliary model in `single_model` mode, and restore it when returning to `multi_fit`
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        if cfg.is_file():
            aux_cfg = store.get_auxiliary_settings()
            if saved == 'single_model':
                sync_auxiliary_model_to_config(cfg, enabled=False, model_id=None)
            elif aux_cfg['enabled']:
                aux_mid = aux_cfg['model']
                if not aux_mid:
                    try:
                        gw = client or resolve_client()
                        reg = DynamicRegistry(gw.catalog(), gw.models())
                        aux_mid = choose_lightest_auxiliary_model(reg, exclude_model=read_default_model_from_config(cfg))
                    except Exception:
                        aux_mid = None
                if aux_mid:
                    base_v1 = f'{(client.base_url if client else resolve_gateway_url()).rstrip("/")}/v1'
                    sync_auxiliary_model_to_config(
                        cfg,
                        enabled=True,
                        model_id=aux_mid,
                        reasoning_effort=aux_cfg.get('reasoning_effort'),
                        base_url=base_v1,
                    )
        return {
            'ok': True,
            'residency_mode': saved,
            'updated': True,
            'store_path': str(store.path),
        }
    except (OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': type(exc).__name__,
            'error': str(exc),
        }


def manage_auxiliary_model(
    *,
    enabled: bool | None = None,
    model_id: str | None = None,
    keep_resident: bool | None = None,
    reasoning_effort: str | None = None,
    client: GatewayClient | None = None,
    profile_path: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Get or update dedicated Auxiliary Model settings (KV-cache protection for approval/compression/review)."""
    try:
        store = resolve_profile_store(profile_path)
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        residency_mode = store.get_residency_mode()
        cur = store.get_auxiliary_settings()
        updated = False

        reg: DynamicRegistry | None = None
        gw_url = resolve_gateway_url()
        need_reg = (
            model_id is not None
            or reasoning_effort is not None
            or (enabled is True and (not cur['model'] or cur.get('reasoning_effort') is None))
        )
        if need_reg:
            gw = client or resolve_client()
            gw_url = gw.base_url
            reg = DynamicRegistry(gw.catalog(), gw.models())

        chosen_model = cur['model']
        model_changed = False
        if model_id is not None:
            mid = str(model_id).strip()
            if not mid:
                return {'ok': False, 'error_code': 'MODEL_ID_REQUIRED', 'error': 'model_id cannot be empty.'}
            assert reg is not None
            rec = reg.records.get(mid)
            if rec is None or not rec.installed_ready:
                return {
                    'ok': False,
                    'error_code': 'MODEL_NOT_INSTALLED',
                    'error': f'Model {mid!r} is not installed and ready on Tiiny Pocket Lab.',
                }
            if 'text' not in rec.routes or 'prompt_enhance' in rec.routes:
                return {
                    'ok': False,
                    'error_code': 'NOT_A_CHAT_MODEL',
                    'error': f'Model {mid!r} is not a primary chat/text model (routes={list(rec.routes)}).',
                }
            model_changed = (mid != chosen_model)
            chosen_model = mid
            updated = True

        new_enabled = cur['enabled'] if enabled is None else bool(enabled)
        if enabled is not None:
            updated = True
        if keep_resident is not None:
            updated = True

        if new_enabled and not chosen_model and reg is not None:
            chosen_model = choose_lightest_auxiliary_model(reg, exclude_model=read_default_model_from_config(cfg))

        chosen_rec = reg.records.get(chosen_model) if (reg is not None and chosen_model) else None
        opts = resolve_model_reasoning_options(chosen_rec) if chosen_rec is not None else None

        new_reasoning: str | None = cur.get('reasoning_effort')
        clear_reasoning = False
        if reasoning_effort is not None:
            if opts is not None:
                if not opts['supported']:
                    new_reasoning = None
                    clear_reasoning = True
                else:
                    new_reasoning = normalize_reasoning_effort_for_model(reasoning_effort, chosen_rec)
            else:
                r = str(reasoning_effort).strip().lower()
                new_reasoning = 'none' if r in ('off', 'false', '0', 'disabled') else ('low' if r in ('on', 'true', '1', 'enabled') else r)
            updated = True
        elif opts is not None:
            if not opts['supported']:
                new_reasoning = None
                clear_reasoning = True
            elif model_changed or not new_reasoning:
                # Default to lowest available reasoning effort (Off if toggleable, else lowest level)
                new_reasoning = opts['default_lowest']
            else:
                new_reasoning = normalize_reasoning_effort_for_model(new_reasoning, chosen_rec)

        saved = store.set_auxiliary_settings(
            enabled=new_enabled,
            model=chosen_model,
            keep_resident=keep_resident,
            reasoning_effort=new_reasoning if not clear_reasoning else None,
            clear_reasoning_effort=clear_reasoning,
        )

        effective_active = bool(residency_mode == 'multi_fit' and saved['enabled'] and saved['model'])
        cfg_synced = False
        if cfg.is_file():
            cfg_res = sync_auxiliary_model_to_config(
                cfg,
                enabled=effective_active,
                model_id=saved['model'] if effective_active else None,
                reasoning_effort=saved.get('reasoning_effort') if effective_active else None,
                base_url=f'{gw_url.rstrip("/")}/v1',
            )
            cfg_synced = bool(cfg_res.get('ok'))

        return {
            'ok': True,
            'updated': updated,
            'enabled': saved['enabled'],
            'effective_active': effective_active,
            'paused_by_single_model': residency_mode == 'single_model',
            'model': saved['model'],
            'keep_resident': saved['keep_resident'],
            'reasoning_effort': saved.get('reasoning_effort'),
            'reasoning_options': opts,
            'defaults': {
                'enabled': DEFAULT_AUXILIARY_ENABLED,
                'keep_resident': DEFAULT_AUXILIARY_KEEP_RESIDENT,
            },
            'config_synced': cfg_synced,
            'config_path': str(cfg),
            'store_path': str(store.path),
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def manage_npu_limits(
    *,
    chat_limit_percent: float | None = None,
    image_limit_percent: float | None = None,
    reset: bool = False,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Get, update, or reset live Tiiny Gateway NPU memory limits (applied immediately without restart)."""
    try:
        store = resolve_profile_store(profile_path)
        if reset:
            saved = store.reset_npu_limits()
            return {
                'ok': True,
                'updated': True,
                'reset': True,
                'chat_limit_percent': saved['chat_limit_percent'],
                'image_limit_percent': saved['image_limit_percent'],
                'defaults': {
                    'chat_limit_percent': DEFAULT_NPU_CHAT_LIMIT_PERCENT,
                    'image_limit_percent': DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
                },
                'store_path': str(store.path),
            }
        if chat_limit_percent is None and image_limit_percent is None:
            cur = store.get_npu_limits()
            return {
                'ok': True,
                'updated': False,
                'chat_limit_percent': cur['chat_limit_percent'],
                'image_limit_percent': cur['image_limit_percent'],
                'defaults': {
                    'chat_limit_percent': DEFAULT_NPU_CHAT_LIMIT_PERCENT,
                    'image_limit_percent': DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
                },
                'store_path': str(store.path),
            }
        saved = store.set_npu_limits(
            chat_limit_percent=chat_limit_percent,
            image_limit_percent=image_limit_percent,
        )
        return {
            'ok': True,
            'updated': True,
            'chat_limit_percent': saved['chat_limit_percent'],
            'image_limit_percent': saved['image_limit_percent'],
            'defaults': {
                'chat_limit_percent': DEFAULT_NPU_CHAT_LIMIT_PERCENT,
                'image_limit_percent': DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
            },
            'store_path': str(store.path),
        }
    except (OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': type(exc).__name__,
            'error': str(exc),
        }


def manage_timeouts(
    *,
    image_generation_timeout_seconds: int | float | None = None,
    hermes_tool_timeout_seconds: int | float | None = None,
    reset: bool = False,
    profile_path: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Get, update, or reset live image-generation and Hermes tool timeouts (applied immediately, no restart)."""
    try:
        store = resolve_profile_store(profile_path)
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        defaults_obj = {
            'image_generation_timeout_seconds': DEFAULT_IMAGE_TIMEOUT_SECONDS,
            'hermes_tool_timeout_seconds': DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS,
        }
        if reset:
            saved = store.reset_timeouts()
            cfg_res = sync_hermes_tool_timeout_to_config(cfg, saved['hermes_tool_timeout_seconds'])
            return {
                'ok': True,
                'updated': True,
                'reset': True,
                'image_generation_timeout_seconds': saved['image_generation_timeout_seconds'],
                'hermes_tool_timeout_seconds': saved['hermes_tool_timeout_seconds'],
                'config_synced': bool(cfg_res.get('ok')),
                'defaults': defaults_obj,
                'store_path': str(store.path),
            }
        if image_generation_timeout_seconds is None and hermes_tool_timeout_seconds is None:
            cur = store.get_timeouts()
            return {
                'ok': True,
                'updated': False,
                'image_generation_timeout_seconds': cur['image_generation_timeout_seconds'],
                'hermes_tool_timeout_seconds': cur['hermes_tool_timeout_seconds'],
                'defaults': defaults_obj,
                'store_path': str(store.path),
            }
        saved = store.set_timeouts(
            image_generation_timeout_seconds=image_generation_timeout_seconds,
            hermes_tool_timeout_seconds=hermes_tool_timeout_seconds,
        )
        cfg_res = sync_hermes_tool_timeout_to_config(cfg, saved['hermes_tool_timeout_seconds'])
        return {
            'ok': True,
            'updated': True,
            'image_generation_timeout_seconds': saved['image_generation_timeout_seconds'],
            'hermes_tool_timeout_seconds': saved['hermes_tool_timeout_seconds'],
            'config_synced': bool(cfg_res.get('ok')),
            'defaults': defaults_obj,
            'store_path': str(store.path),
        }
    except (OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': type(exc).__name__,
            'error': str(exc),
        }


def manage_default_model(
    *,
    model_id: str | None = None,
    remember_last_chat_model: bool | None = None,
    reasoning_effort: str | None = None,
    remember_reasoning_effort: bool | None = None,
    client: GatewayClient | None = None,
    profile_path: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Get or update Hermes `model.default`, `agent.reasoning_effort`, and auto-remember preferences."""
    try:
        store = resolve_profile_store(profile_path)
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        updated = False
        prev_default = read_default_model_from_config(cfg)
        prev_reasoning = read_default_reasoning_effort_from_config(cfg)

        if remember_last_chat_model is not None:
            store.set_remember_last_chat_model(bool(remember_last_chat_model))
            updated = True

        if remember_reasoning_effort is not None:
            store.set_remember_reasoning_effort(bool(remember_reasoning_effort))
            updated = True

        reg: DynamicRegistry | None = None
        if model_id is not None or reasoning_effort is not None:
            gw = client or resolve_client()
            reg = DynamicRegistry(gw.catalog(), gw.models())

        if model_id is not None:
            mid = str(model_id).strip()
            if not mid:
                return {'ok': False, 'error_code': 'MODEL_ID_REQUIRED', 'error': 'model_id cannot be empty.'}
            assert reg is not None
            rec = reg.records.get(mid)
            if rec is None or not rec.installed_ready:
                return {
                    'ok': False,
                    'error_code': 'MODEL_NOT_INSTALLED',
                    'error': f'Model {mid!r} is not installed and ready on Tiiny Pocket Lab.',
                    'available_chat_models': [
                        m for m in reg.chat_models()
                        if 'prompt_enhance' not in reg.records[m].routes
                    ],
                }
            if 'text' not in rec.routes or 'prompt_enhance' in rec.routes:
                return {
                    'ok': False,
                    'error_code': 'NOT_A_CHAT_MODEL',
                    'error': f'Model {mid!r} is not a primary chat/text model (routes={list(rec.routes)}).',
                }
            cfg_res = set_default_model_in_config(cfg, mid, registry=reg)
            if not cfg_res.get('ok'):
                return {
                    'ok': False,
                    'error_code': str(cfg_res.get('reason') or 'CONFIG_WRITE_FAILED'),
                    'error': f'Failed to update model.default in {cfg}: {cfg_res.get("reason")}',
                }
            updated = True

        cur_default = read_default_model_from_config(cfg)
        if reasoning_effort is not None:
            re_res = set_default_reasoning_effort_in_config(
                cfg,
                reasoning_effort,
                registry=reg,
                model_id=cur_default,
            )
            if not re_res.get('ok'):
                return {
                    'ok': False,
                    'error_code': str(re_res.get('reason') or 'REASONING_UPDATE_FAILED'),
                    'error': f'Failed to update agent.reasoning_effort in {cfg}: {re_res.get("reason")}',
                }
            updated = True

        eff_opts = (
            resolve_model_reasoning_options(reg.records.get(cur_default))
            if (reg is not None and cur_default)
            else None
        )
        return {
            'ok': True,
            'updated': updated,
            'default_model': cur_default,
            'previous_default': prev_default,
            'default_reasoning_effort': read_default_reasoning_effort_from_config(cfg),
            'previous_reasoning_effort': prev_reasoning,
            'default_reasoning_options': eff_opts,
            'remember_last_chat_model': store.get_remember_last_chat_model(),
            'default_remember_last_chat_model': DEFAULT_REMEMBER_LAST_CHAT_MODEL,
            'remember_reasoning_effort': store.get_remember_reasoning_effort(),
            'default_remember_reasoning_effort': DEFAULT_REMEMBER_REASONING_EFFORT,
            'config_path': str(cfg),
            'store_path': str(store.path),
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def sync_tiiny_capabilities_only(
    *,
    client: GatewayClient | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Two-read confirmed, non-destructive sync of Tiiny per-model capabilities into config.yaml.

    Used by automatic background detection when models are added/removed on TiinyOS; also heals
    `model.default` if the configured default model is confirmed deleted across both live reads.
    Never mutates `delegation`, credentials, or other providers.
    """
    try:
        gw = client or resolve_client()
        health = gw.health()
        if not (isinstance(health, dict) and health.get('ok') is True and health.get('uncertain') is False):
            return {'ok': False, 'modified': False, 'error_code': 'GATEWAY_UNREADY', 'error': 'Tiiny Gateway is not healthy/ready.'}
        reg1 = DynamicRegistry(gw.catalog(), gw.models())
        reg2 = DynamicRegistry(gw.catalog(), gw.models())
        base_v1 = f'{gw.base_url.rstrip("/")}/v1'
        if not reg1.chat_models() or _capabilities_digest(reg1, base_v1) != _capabilities_digest(reg2, base_v1):
            return {'ok': True, 'status': 'DEFERRED_TRANSIENT_INVENTORY', 'modified': False, 'capabilities_synced': 0}
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        cap_sync = sync_tiiny_model_capabilities_to_config(
            cfg,
            reg1,
            base_url=base_v1,
            dry_run=False,
            confirm_registry=reg2,
        )
        if cap_sync.get('ok'):
            _AUTO_CAP_SYNC_CACHE['digest'] = _capabilities_digest(reg2, base_v1)
        notices: list[str] = []
        if cap_sync.get('modified'):
            notices.append(
                f"Auto-synced per-model Thinking, Effort, Vision & Context capabilities for {cap_sync.get('models_synced', 0)} Tiiny chat model(s)."
            )
        healed = cap_sync.get('healed_default_model')
        if isinstance(healed, dict) and healed.get('new'):
            notices.append(
                f"Auto-healed deleted default model: {healed.get('old')} -> {healed.get('new')}."
            )
        return {
            'ok': bool(cap_sync.get('ok')),
            'status': 'CAPABILITIES_SYNCED' if cap_sync.get('modified') else 'CAPABILITIES_UP_TO_DATE',
            'modified': bool(cap_sync.get('modified')),
            'dry_run': False,
            'targets_checked': 0,
            'confirmed_dead_count': 1 if healed else 0,
            'unready_hold_count': 0,
            'capabilities_synced': cap_sync.get('models_synced', 0),
            'healed_default_model': healed,
            'changes': [],
            'notices': notices,
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def sync_tiiny_models(
    *,
    apply: bool = False,
    client: GatewayClient | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Audit or safely heal confirmed-deleted Tiiny models in config.yaml under config.yaml.lock."""
    try:
        gw = client or resolve_client()
        health = gw.health()
        reg1 = DynamicRegistry(gw.catalog(), gw.models())
        reg2 = DynamicRegistry(gw.catalog(), gw.models())
        cfg = config_path or (resolve_hermes_home() / 'config.yaml')
        res = sync_config_if_needed(cfg, reg1, reg2, gateway_health=health, dry_run=not apply, backup=True)
        cap_sync: dict[str, Any] = {'modified': False, 'models_synced': 0}
        if cfg.is_file():
            cap_sync = sync_tiiny_model_capabilities_to_config(
                cfg,
                reg2,
                base_url=f'{gw.base_url.rstrip("/")}/v1',
                dry_run=not apply,
            )
        notices = list(res.get('notices') or [])
        if cap_sync.get('modified'):
            notices.append(
                f"Synced per-model Thinking, Effort, Vision & Context capabilities for {cap_sync.get('models_synced', 0)} Tiiny chat model(s) into config.yaml."
            )
        elif cap_sync.get('would_modify'):
            notices.append(
                f"Would sync per-model Thinking, Effort, Vision & Context capabilities for {cap_sync.get('models_synced', 0)} Tiiny chat model(s) (run with apply=true)."
            )
        return {
            'ok': True,
            'status': res['status'],
            'modified': bool(res['modified'] or cap_sync.get('modified')),
            'dry_run': res['dry_run'],
            'backup_path': res.get('backup_path'),
            'targets_checked': res['audit']['targets_checked'],
            'confirmed_dead_count': res['audit']['confirmed_dead_count'],
            'unready_hold_count': res['audit']['unready_hold_count'],
            'capabilities_synced': cap_sync.get('models_synced', 0),
            'changes': res['changes'],
            'notices': notices,
        }
    except (GatewayError, OSError, ValueError) as exc:
        return {
            'ok': False,
            'error_code': getattr(exc, 'code', type(exc).__name__),
            'error': str(exc),
        }


def format_slash_output(subcmd: str, payload: dict[str, Any]) -> str:
    """Format concise human-readable output for `/tiiny` slash command and CLI."""
    if not payload.get('ok'):
        return f"Tiiny error ({payload.get('error_code', 'ERROR')}): {payload.get('error', 'unknown error')}"

    if subcmd == 'status':
        h = payload['gateway_health']
        ch = payload.get('config_health') or {}
        res_models = ', '.join(payload.get('resident_models') or []) or 'none'
        lines = [
            f"Tiiny Gateway v{h.get('version')} ({payload['gateway_url']}): ok={h.get('ok')} phase={h.get('phase')} active={h.get('active')} queued={h.get('queued')}",
            f"NPU: {h.get('resident_allocated_percent', 0)}% allocated / {h.get('npu_limit_percent', 95)}% chat limit (image limit {h.get('image_npu_limit_percent', 85)}%, headroom {h.get('available_headroom_percent', 0)}%) | mode={payload.get('residency_mode', 'multi_fit')}",
            f"Default chat model: {payload.get('default_model') or 'unset'} (auto-remember last chat: {'ON' if payload.get('remember_last_chat_model', True) else 'OFF'})",
            f"Models: {payload['installed_count']} installed ({payload['chat_count']} chat), resident: {res_models}, saved profiles: {payload.get('saved_profiles_count', 0)}",
        ]
        if ch.get('checked'):
            lines.append(
                f"Config sync: {ch.get('status')} (checked={ch.get('targets_checked')}, dead={ch.get('confirmed_dead_count')}, unready={ch.get('unready_hold_count')})"
            )
            if ch.get('confirmed_dead_count', 0) > 0:
                lines.append("Run `/tiiny sync --apply` to safely heal confirmed-deleted models with backup.")
        return '\n'.join(lines)

    if subcmd == 'models':
        lines = [f"Tiiny installed models ({payload['count']}):"]
        for m in payload['models']:
            tag = 'RUNNING' if m['resident'] else m['status']
            npu = f"{int(m['npu_usage'])}%" if m.get('npu_usage') is not None else '-'
            ctx = f"{m['declared_input_limit']//1024}K" if m.get('declared_input_limit') else '-'
            th = ','.join(m['thinking_modes']) if m['thinking_modes'] else '-'
            routes = ','.join(m['routes']) if m['routes'] else '-'
            prof_tag = ' [PROFILE]' if m.get('profile') else ''
            lines.append(f"- {m['model_id']} [{tag}] npu={npu} routes={routes} ctx={ctx} thinking={th}{prof_tag}")
        return '\n'.join(lines)

    if subcmd == 'sync':
        lines = [
            f"Tiiny config sync ({'DRY-RUN' if payload['dry_run'] else 'APPLIED'}): {payload['status']}",
            f"Checked={payload['targets_checked']}, dead={payload['confirmed_dead_count']}, unready={payload['unready_hold_count']}, modified={payload['modified']}",
        ]
        if payload.get('backup_path'):
            lines.append(f"Backup: {payload['backup_path']}")
        for n in payload.get('notices') or []:
            lines.append(f"- {n}")
        return '\n'.join(lines)

    if subcmd == 'profile':
        act = payload.get('action')
        if act == 'show':
            if 'profiles' in payload:
                profs = payload['profiles']
                if not profs:
                    return f"No saved Tiiny model profiles ({payload.get('store_path')})."
                lines = [f"Saved Tiiny model profiles ({len(profs)}):"]
                for mid, prof in sorted(profs.items()):
                    lines.append(f"- {mid}: {json.dumps(prof, sort_keys=True)}")
                return '\n'.join(lines)
            return f"Profile for {payload.get('model_id')}: {json.dumps(payload.get('profile'), sort_keys=True)}"
        if act == 'reset':
            return f"Profile reset for {payload.get('model_id')}: removed={payload.get('removed')}"
        return f"Profile saved ({act}) for {payload.get('model_id')}: {json.dumps(payload.get('profile'), sort_keys=True)}"

    if subcmd == 'info':
        lines = [
            f"Tiiny Model: {payload.get('model_id')} [{payload.get('status')}] ({payload.get('model_type') or 'model'}, {payload.get('params') or '?'})",
            f"  NPU: {payload.get('npu_usage')}% | Routes: {', '.join(payload.get('routes') or []) or 'specialized'} | Supported: {', '.join(payload.get('supported') or []) or '-'}",
            f"  Context: {payload.get('declared_context_window') or '-'} | Thinking: {', '.join(payload.get('thinking_modes') or []) or '-'}",
            f"  How to use: {payload.get('how_to_use') or ''}",
        ]
        if payload.get('description'):
            lines.append(f"\n{payload['description'][:1200]}")
        return '\n'.join(lines)

    if subcmd == 'mode':
        mode = payload.get('residency_mode')
        desc = 'only 1 model loaded in NPU at a time (max speed)' if mode == 'single_model' else 'keep models loaded while NPU headroom permits (default)'
        return f"Tiiny NPU residency mode: {mode} — {desc}"

    if subcmd == 'limits':
        c = payload.get('chat_limit_percent', DEFAULT_NPU_CHAT_LIMIT_PERCENT)
        i = payload.get('image_limit_percent', DEFAULT_NPU_IMAGE_LIMIT_PERCENT)
        tag = ' (updated — active immediately in Tiiny Gateway)' if payload.get('updated') else ''
        return f"Tiiny NPU limits: chat={c}% / image={i}% (defaults: 95% / 85%){tag}"

    if subcmd == 'timeouts':
        img_s = payload.get('image_generation_timeout_seconds', DEFAULT_IMAGE_TIMEOUT_SECONDS)
        tool_s = payload.get('hermes_tool_timeout_seconds', DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS)
        tag = ' (updated — active immediately in Tiiny Gateway and Hermes)' if payload.get('updated') else ''
        return f"Tiiny timeouts: image={img_s}s / hermes_tool={tool_s}s (defaults: 1500s / 1800s){tag}"

    if subcmd == 'default':
        dm = payload.get('default_model') or 'unset'
        dre = payload.get('default_reasoning_effort') or 'unset'
        rem = 'ON' if payload.get('remember_last_chat_model', True) else 'OFF'
        rem_r = 'ON' if payload.get('remember_reasoning_effort', True) else 'OFF'
        tag = ' (updated — active immediately for new chats)' if payload.get('updated') else ''
        return f"Tiiny default chat model: {dm} (reasoning={dre}) | remember model: {rem} | remember reasoning: {rem_r}{tag}"

    if subcmd == 'auxiliary':
        en = 'ON' if payload.get('enabled', True) else 'OFF'
        keep = 'keep_resident' if payload.get('keep_resident', True) else 'unload_after_use'
        mdl = payload.get('model') or 'auto'
        re_eff = payload.get('reasoning_effort') or 'none'
        paused = ' [PAUSED in single_model mode]' if payload.get('paused_by_single_model') else ''
        tag = ' (updated — active immediately)' if payload.get('updated') else ''
        return f"Tiiny auxiliary model (KV-cache protection): {en} | model={mdl} (reasoning={re_eff}) | policy={keep}{paused}{tag}"

    return json.dumps(payload, indent=2, sort_keys=True)
