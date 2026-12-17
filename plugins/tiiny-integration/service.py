"""Live Tiiny Gateway service facade for Hermes plugin tools, slash commands, CLI, and Dashboard.

Strictly read-only by default. Config mutations occur ONLY when `apply=True` is
explicitly requested AND two consecutive live inventory reads confirm deletion.
Model profiles live strictly in `~/.hermes/tiiny-model-profiles.json` (0600, flock-protected)
and are validated against live `/catalog` declarations.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .core import _CORE_DIR  # noqa: F401 - ensures core modules resolve cleanly
from .core.config_sync import sync_config_if_needed
from .core.dynamic_registry import DynamicRegistry
from .core.gateway_client import GatewayClient, GatewayError
from .core.model_profiles import ModelProfileStore, recommended_preset_for_model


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
        return {
            'ok': True,
            'gateway_url': gw.base_url,
            'residency_mode': residency_mode,
            'llm_middleware_active': True,
            'gateway_health': {
                'ok': health.get('ok'),
                'version': health.get('version'),
                'active': health.get('active'),
                'queued': health.get('queued'),
                'uncertain': health.get('uncertain'),
                'phase': health.get('phase'),
                'npu_limit_percent': npu_limit,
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
        saved_profiles = resolve_profile_store(profile_path).load()
        rows: list[dict[str, Any]] = []
        for mid, rec in sorted(reg.records.items()):
            if modality and modality not in rec.routes:
                continue
            if only_resident and not rec.resident:
                continue
            rows.append({
                'model_id': rec.model_id,
                'status': rec.status,
                'resident': rec.resident,
                'installed_ready': rec.installed_ready,
                'routes': list(rec.routes),
                'npu_usage': rec.npu_usage,
                'declared_context_window': rec.declared_context_window,
                'declared_input_limit': rec.declared_input_limit,
                'thinking_modes': list(rec.thinking_modes),
                'profile': saved_profiles.get(rec.model_id),
                'recommended_preset': recommended_preset_for_model(rec.model_id, reg),
            })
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
        return {
            'ok': True,
            'status': res['status'],
            'modified': res['modified'],
            'dry_run': res['dry_run'],
            'backup_path': res.get('backup_path'),
            'targets_checked': res['audit']['targets_checked'],
            'confirmed_dead_count': res['audit']['confirmed_dead_count'],
            'unready_hold_count': res['audit']['unready_hold_count'],
            'changes': res['changes'],
            'notices': res['notices'],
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
            f"NPU: {h.get('resident_allocated_percent', 0)}% allocated / {h.get('npu_limit_percent', 95)}% limit (headroom {h.get('available_headroom_percent', 0)}%) | mode={payload.get('residency_mode', 'multi_fit')}",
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

    if subcmd == 'mode':
        mode = payload.get('residency_mode')
        desc = 'only 1 model loaded in NPU at a time (max speed)' if mode == 'single_model' else 'keep models loaded while NPU headroom permits (default)'
        return f"Tiiny NPU residency mode: {mode} — {desc}"

    return json.dumps(payload, indent=2, sort_keys=True)
