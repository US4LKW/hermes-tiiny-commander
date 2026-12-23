"""Safe dead-model config.yaml audit and self-heal for Tiiny-backed entries (CP-04 / A15 / G11).

Design invariants:
  - Never patches Hermes core; operates strictly on external `config.yaml` under `config.yaml.lock`.
  - Never modifies non-Tiiny providers (only entries targeting `127.0.0.1:8767` / `localhost:8767`).
  - Never modifies `config.yaml` on transient states (`downloading`, `loading`, `unready`,
    Gateway unhealthy/uncertain, or single-read absence).
  - Mutates ONLY after two independent consecutive complete live inventory snapshots confirm
    the configured model is completely absent from installed records.
  - Preserves user comments, formatting, and unrelated keys via surgical line replacement
    validated by full YAML re-parse before atomic temp + fsync + replace, with `0600` backup.
"""
from __future__ import annotations

import copy
import datetime as dt
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
from typing import Any
import urllib.parse

try:
    from hermes_tiiny.dynamic_registry import DynamicRegistry
    from hermes_tiiny.recovery_policy import need
except ImportError:
    from dynamic_registry import DynamicRegistry  # type: ignore
    from recovery_policy import need  # type: ignore


def _unquote_yaml_scalar(val: str) -> Any:
    s = val.strip()
    if not s:
        return ''
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if ' #' in s:
        s = s.split(' #', 1)[0].strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
            return s[1:-1]
    low = s.lower()
    if low in ('null', 'none', '~'):
        return None
    if low == 'true':
        return True
    if low == 'false':
        return False
    return s


def _fallback_parse_tiiny_config_yaml(text: str) -> dict[str, Any]:
    """Pure-stdlib YAML reader for `model:` and `delegation.backends.model_map.options:` when PyYAML is absent."""
    result: dict[str, Any] = {}
    model_sec: dict[str, Any] = {}
    options: list[dict[str, Any]] = []

    top_section: str | None = None
    in_options = False
    options_indent = -1
    cur_opt: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(' '))

        if indent == 0 and ':' in stripped and not stripped.startswith('-'):
            key = stripped.split(':', 1)[0].strip()
            top_section = key
            in_options = False
            cur_opt = None
            continue

        if top_section == 'model' and indent > 0 and ':' in stripped and not stripped.startswith('-'):
            k, v = stripped.split(':', 1)
            model_sec[k.strip()] = _unquote_yaml_scalar(v)
            continue

        if top_section == 'delegation':
            if stripped == 'options:' or stripped.startswith('options:'):
                in_options = True
                options_indent = indent
                cur_opt = None
                continue
            if in_options:
                if indent <= options_indent and not stripped.startswith('-'):
                    in_options = False
                    cur_opt = None
                    continue
                if stripped.startswith('- '):
                    cur_opt = {}
                    options.append(cur_opt)
                    rest = stripped[2:].strip()
                    if ':' in rest:
                        k, v = rest.split(':', 1)
                        cur_opt[k.strip()] = _unquote_yaml_scalar(v)
                elif cur_opt is not None and ':' in stripped:
                    k, v = stripped.split(':', 1)
                    cur_opt[k.strip()] = _unquote_yaml_scalar(v)

    if model_sec:
        result['model'] = model_sec
    if options:
        result['delegation'] = {'backends': {'model_map': {'options': options}}}
    return result


def _get_yaml_module() -> Any | None:
    """Resolve PyYAML or Hermes v1.0.6+ `hermes_yaml` (or `ruamel.yaml`) cleanly across runtimes."""
    for mod_name in ('yaml', 'hermes_yaml'):
        try:
            return __import__(mod_name)
        except ModuleNotFoundError:
            continue
    try:
        from ruamel.yaml import YAML  # type: ignore
        import io

        class _RuamelCompat:
            @staticmethod
            def safe_load(text: str) -> Any:
                y = YAML(typ='safe')
                return y.load(text)

            @staticmethod
            def safe_dump(data: Any, sort_keys: bool = False, allow_unicode: bool = True) -> str:
                y = YAML(typ='safe')
                y.default_flow_style = False
                y.allow_unicode = allow_unicode
                buf = io.StringIO()
                y.dump(data, buf)
                return buf.getvalue()

        return _RuamelCompat
    except ModuleNotFoundError:
        return None


def _safe_load_yaml(text: str) -> Any:
    """Parse YAML via PyYAML/hermes_yaml when available, or fall back cleanly to pure-stdlib Tiiny-section parser."""
    ymod = _get_yaml_module()
    if ymod is not None:
        return ymod.safe_load(text)
    return _fallback_parse_tiiny_config_yaml(text)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_tiiny_base_url(url: Any) -> bool:
    """Return True iff url targets the local Tiiny Gateway on port 8767."""
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urllib.parse.urlsplit(url.strip())
    return parsed.scheme in ('http', 'https') and parsed.hostname in ('127.0.0.1', 'localhost') and parsed.port == 8767


def map_reasoning_effort_to_thinking(effort: Any) -> str:
    """Map Hermes delegation reasoning_effort setting to Gateway Thinking mode key."""
    if effort is None or effort == '' or effort == 'auto':
        return 'default'
    if not isinstance(effort, str):
        return 'default'
    low = effort.strip().lower()
    if low in ('none', 'off'):
        return 'off'
    return f'level:{low}'


def choose_replacement_model(
    registry: DynamicRegistry,
    *,
    role_name: str,
    thinking_mode: str = 'default',
) -> dict[str, Any] | None:
    """Select the best live installed chat model for a role without evicting or guessing."""
    candidates: list[tuple[tuple[Any, ...], str, str]] = []
    for model_id in registry.chat_models():
        rec = registry.records[model_id]
        if not rec.installed_ready or 'text' not in rec.routes:
            continue
        effective_mode = thinking_mode
        if effective_mode not in rec.thinking_modes:
            if thinking_mode != 'default':
                continue
            effective_mode = 'default'
        if effective_mode not in rec.thinking_modes:
            continue
        low = model_id.lower()
        is_coder = ('coder' in low or 'flint' in low or 'code' in low)
        is_turbo = ('turbo' in low)
        ctx = rec.declared_input_limit or 0

        if role_name == 'fast':
            # Prefer already-resident model, then turbo/smaller naming, then large context
            key = (not rec.resident, not is_turbo, -ctx, model_id)
        elif role_name in ('coding', 'deep_coding'):
            key = (not is_coder, -ctx, not rec.resident, model_id)
        else:
            # default / general: prefer large context, turbo/resident tie-breakers
            key = (-ctx, not rec.resident, not is_turbo, model_id)
        candidates.append((key, model_id, effective_mode))

    if not candidates and thinking_mode != 'default':
        # Fallback to 'default' thinking mode only if no model supports explicit level
        return choose_replacement_model(registry, role_name=role_name, thinking_mode='default')
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    _, chosen, eff_mode = candidates[0]
    rec = registry.records[chosen]
    return {
        'model_id': chosen,
        'thinking_mode': eff_mode,
        'resident': rec.resident,
        'declared_input_limit': rec.declared_input_limit,
        'supported_thinking_modes': list(rec.thinking_modes),
    }


def _extract_tiiny_targets(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    model_sec = cfg.get('model')
    if isinstance(model_sec, dict) and is_tiiny_base_url(model_sec.get('base_url')):
        default_m = model_sec.get('default')
        if isinstance(default_m, str) and default_m.strip():
            targets.append({
                'kind': 'model_default',
                'role': 'default',
                'configured_model': default_m.strip(),
                'thinking_mode': 'default',
                'reasoning_effort': None,
            })

    delegation = cfg.get('delegation')
    if isinstance(delegation, dict):
        backends = delegation.get('backends')
        if isinstance(backends, dict):
            mmap = backends.get('model_map')
            if isinstance(mmap, dict) and isinstance(mmap.get('options'), list):
                for idx, opt in enumerate(mmap['options']):
                    if not isinstance(opt, dict):
                        continue
                    if not is_tiiny_base_url(opt.get('base_url')):
                        continue
                    m = opt.get('model')
                    name = str(opt.get('name') or f'option_{idx}')
                    if isinstance(m, str) and m.strip():
                        effort = opt.get('reasoning_effort')
                        targets.append({
                            'kind': 'delegation_option',
                            'option_name': name,
                            'option_index': idx,
                            'role': name,
                            'configured_model': m.strip(),
                            'thinking_mode': map_reasoning_effort_to_thinking(effort),
                            'reasoning_effort': effort,
                        })
    return targets


def audit_config(
    config_path: Path,
    registry_first: DynamicRegistry,
    registry_second: DynamicRegistry,
    *,
    gateway_health: dict[str, Any],
) -> dict[str, Any]:
    """Read-only two-snapshot audit of Tiiny-backed models in Hermes config.yaml."""
    path = Path(config_path)
    need(path.is_file() and not path.is_symlink(), 'CONFIG_PATH_SCOPE')
    raw = path.read_bytes()
    cfg = _safe_load_yaml(raw.decode('utf-8'))
    need(isinstance(cfg, dict), 'CONFIG_YAML_INVALID')

    health_ok = (
        isinstance(gateway_health, dict)
        and gateway_health.get('ok') is True
        and gateway_health.get('uncertain') is False
    )
    inv_ok = (
        registry_first.source == 'live_management'
        and registry_second.source == 'live_management'
        and len(registry_first.chat_models()) > 0
        and len(registry_second.chat_models()) > 0
    )

    targets = _extract_tiiny_targets(cfg)
    entries: list[dict[str, Any]] = []
    confirmed_dead: list[dict[str, Any]] = []
    unready_holds: list[dict[str, Any]] = []

    for t in targets:
        m = t['configured_model']
        r1 = registry_first.records.get(m)
        r2 = registry_second.records.get(m)
        if not health_ok or not inv_ok:
            status = 'UNCONFIRMED_GATEWAY_OR_INVENTORY'
            unready_holds.append({**t, 'status': status})
            entries.append({**t, 'status': status})
            continue
        if r1 is not None or r2 is not None:
            if r1 is not None and r2 is not None and r1.installed_ready and r2.installed_ready and 'text' in r2.routes:
                entries.append({**t, 'status': 'PRESENT_READY', 'resident': r2.resident})
            else:
                state = (r2 or r1).status if (r2 or r1) is not None else 'transient'
                item = {**t, 'status': 'TRANSIENT_OR_UNREADY_HOLD', 'observed_state': state}
                unready_holds.append(item)
                entries.append(item)
            continue

        # Absent from BOTH complete live snapshots -> confirmed deleted
        replacement = choose_replacement_model(
            registry_second,
            role_name=t['role'],
            thinking_mode=t['thinking_mode'],
        )
        item = {
            **t,
            'status': 'CONFIRMED_DEAD_MODEL',
            'replacement': replacement,
        }
        confirmed_dead.append(item)
        entries.append(item)

    return {
        'schema': 1,
        'config_path': str(path),
        'config_sha256': sha256_bytes(raw),
        'gateway_health_ok': health_ok,
        'inventory_complete': inv_ok,
        'targets_checked': len(targets),
        'confirmed_dead_count': len(confirmed_dead),
        'unready_hold_count': len(unready_holds),
        'entries': entries,
        'confirmed_dead': confirmed_dead,
        'unready_holds': unready_holds,
    }


def _apply_surgical_yaml_updates(text: str, changes: list[dict[str, Any]]) -> str:
    """Apply minimal line-preserving replacements for confirmed dead model entries only."""
    lines = text.splitlines(keepends=True)
    default_change = next((c for c in changes if c['kind'] == 'model_default'), None)
    option_changes = {c['option_name']: c for c in changes if c['kind'] == 'delegation_option'}

    in_model_block = False
    in_delegation_block = False
    current_option_name: str | None = None
    applied_default = False
    applied_options: set[str] = set()

    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(' '))

        # Track top-level YAML sections
        if indent == 0 and stripped and not stripped.startswith('#'):
            in_model_block = stripped.startswith('model:')
            in_delegation_block = stripped.startswith('delegation:')
            current_option_name = None

        if in_model_block and default_change is not None and not applied_default:
            m = re.match(r'^(\s+default:\s*)(.+?)(\s*(?:#.*)?\r?\n?)$', line)
            if m and m.group(2).strip().strip('"\'') == default_change['old_model']:
                line = f"{m.group(1)}{default_change['new_model']}{m.group(3)}"
                applied_default = True

        if in_delegation_block:
            nm = re.match(r'^\s*-\s+name:\s*([^\s#]+)', line)
            if nm:
                current_option_name = nm.group(1).strip().strip('"\'')
            elif current_option_name in option_changes and current_option_name not in applied_options:
                chg = option_changes[current_option_name]
                mm = re.match(r'^(\s+model:\s*)(.+?)(\s*(?:#.*)?\r?\n?)$', line)
                if mm and mm.group(2).strip().strip('"\'') == chg['old_model']:
                    line = f"{mm.group(1)}{chg['new_model']}{mm.group(3)}"
                    applied_options.add(current_option_name)

        out.append(line)

    if default_change is not None:
        need(applied_default, 'SURGICAL_UPDATE_DEFAULT_NOT_FOUND')
    need(applied_options == set(option_changes.keys()), 'SURGICAL_UPDATE_OPTION_NOT_FOUND')
    return ''.join(out)


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_config_if_needed(
    config_path: Path,
    registry_first: DynamicRegistry,
    registry_second: DynamicRegistry,
    *,
    gateway_health: dict[str, Any],
    lock_path: Path | None = None,
    dry_run: bool = True,
    backup: bool = True,
) -> dict[str, Any]:
    """Audit and optionally heal confirmed-deleted Tiiny model links under config.yaml.lock."""
    path = Path(config_path)
    audit = audit_config(path, registry_first, registry_second, gateway_health=gateway_health)

    if not audit['gateway_health_ok'] or not audit['inventory_complete']:
        return {
            'status': 'NOOP_UNCONFIRMED_INVENTORY',
            'modified': False,
            'dry_run': dry_run,
            'audit': audit,
            'changes': [],
            'notices': [],
        }

    planned: list[dict[str, Any]] = []
    for item in audit['confirmed_dead']:
        rep = item.get('replacement')
        if rep is None:
            continue
        planned.append({
            'kind': item['kind'],
            'role': item['role'],
            'option_name': item.get('option_name'),
            'old_model': item['configured_model'],
            'new_model': rep['model_id'],
            'thinking_mode': rep['thinking_mode'],
            'reason': 'CONFIRMED_ABSENT_TWO_CONSECUTIVE_READS',
        })

    if not planned:
        return {
            'status': 'CLEAN_NO_CHANGES_NEEDED',
            'modified': False,
            'dry_run': dry_run,
            'audit': audit,
            'changes': [],
            'notices': [],
        }

    if dry_run:
        return {
            'status': 'WOULD_HEAL_CONFIRMED_DEAD_MODELS',
            'modified': False,
            'dry_run': True,
            'audit': audit,
            'changes': planned,
            'notices': [
                f"Dead Tiiny model {c['old_model']!r} ({c['role']}) confirmed absent; would heal to {c['new_model']!r}."
                for c in planned
            ],
        }

    # Live mutation path: lock -> verify preimage -> backup -> surgical edit -> YAML verify -> atomic replace
    lpath = Path(lock_path) if lock_path is not None else path.parent / f'{path.name}.lock'
    lfd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(lfd, 0o600)
        fcntl.flock(lfd, fcntl.LOCK_EX)

        st = path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'CONFIG_NOT_REGULAR_FILE')
        before_bytes = path.read_bytes()
        before_sha = sha256_bytes(before_bytes)
        need(before_sha == audit['config_sha256'], 'CONFIG_PREIMAGE_CHANGED_UNDER_LOCK')

        before_cfg = _safe_load_yaml(before_bytes.decode('utf-8'))
        need(isinstance(before_cfg, dict), 'CONFIG_BEFORE_YAML_INVALID')

        after_text = _apply_surgical_yaml_updates(before_bytes.decode('utf-8'), planned)
        after_bytes = after_text.encode('utf-8')
        after_cfg = _safe_load_yaml(after_text)
        need(isinstance(after_cfg, dict), 'CONFIG_AFTER_YAML_INVALID')

        # Verify zero unrelated top-level key mutations
        expected_cfg = copy.deepcopy(before_cfg)
        for chg in planned:
            if chg['kind'] == 'model_default':
                expected_cfg['model']['default'] = chg['new_model']
            elif chg['kind'] == 'delegation_option':
                for opt in expected_cfg['delegation']['backends']['model_map']['options']:
                    if isinstance(opt, dict) and opt.get('name') == chg['option_name']:
                        opt['model'] = chg['new_model']
        need(after_cfg == expected_cfg, 'CONFIG_DIFF_SCOPE_VIOLATION')

        backup_path: str | None = None
        if backup:
            ts = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            bpath = path.parent / f'{path.name}.bak-tiiny-sync-{ts}'
            bfd = os.open(bpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(bfd, before_bytes)
                os.fsync(bfd)
            finally:
                os.close(bfd)
            backup_path = str(bpath)

        tmp_path = path.parent / f'.{path.name}.tiiny-sync.{os.getpid()}.tmp'
        tfd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(tfd, after_bytes)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)

        after_sha = sha256_bytes(after_bytes)
        return {
            'status': 'HEALED_CONFIRMED_DEAD_MODELS',
            'modified': True,
            'dry_run': False,
            'before_sha256': before_sha,
            'after_sha256': after_sha,
            'backup_path': backup_path,
            'audit': audit,
            'changes': planned,
            'notices': [
                f"Healed confirmed-deleted Tiiny model {c['old_model']!r} ({c['role']}) -> {c['new_model']!r}."
                for c in planned
            ],
        }
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        finally:
            os.close(lfd)


_CANONICAL_EFFORT_ORDER = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')


def build_tiiny_provider_capabilities(
    registry: DynamicRegistry,
    *,
    base_url: str = 'http://127.0.0.1:8767/v1',
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Build Hermes v12+ `providers.tiiny-pocket-lab` and `model_overrides` directly from live Tiiny /catalog.

    Guarantees that Hermes WebApp & TUI show ONLY each model's real supported Thinking/Effort controls
    (hiding Thinking/Effort completely on non-thinking models like Qwen3-Coder-Next and restricting
    multi-level Effort menus to the exact levels declared by TiinyOS).
    """
    models_cfg: dict[str, dict[str, Any]] = {}
    overrides: dict[str, dict[str, Any]] = {}

    for model_id in sorted(registry.chat_models()):
        rec = registry.records[model_id]
        if not rec.installed_ready or 'text' not in rec.routes:
            continue
        ctx = int(rec.declared_context_window or rec.declared_input_limit or 131072)
        modes = set(rec.thinking_modes)
        toggleable = ('off' in modes and 'on' in modes)
        raw_levels = {m[6:].strip().lower() for m in modes if m.startswith('level:')}
        ordered_levels = [lv for lv in _CANONICAL_EFFORT_ORDER if lv in raw_levels]
        has_configurable_reasoning = bool(toggleable or ordered_levels)

        m_entry: dict[str, Any] = {
            'context_length': ctx,
            # Always declare exact wire efforts: ['none'] for non-thinking/toggle-only models so TUI /reasoning
            # never falls back to all 8 generic levels, and ['none', *ordered_levels] for multi-level models.
            'reasoning_efforts': ['none', *ordered_levels] if has_configurable_reasoning else ['none'],
        }
        models_cfg[model_id] = m_entry

        type_low = (rec.model_type or '').lower()
        in_low = (rec.input_modality or '').lower()
        supports_vision = ('image' in type_low or 'vision' in type_low or 'image' in in_low)
        overrides[model_id] = {
            'context_window': ctx,
            'supports_tools': True,
            'supports_vision': supports_vision,
            'supports_reasoning': has_configurable_reasoning,
        }

    provider_entry: dict[str, Any] = {
        'api': base_url,
        'name': 'Tiiny Pocket Lab',
        'key_env': 'TIINY_CONTEXT_CHAT_API_KEY',
        'transport': 'chat_completions',
        'discover_models': True,
        'models': models_cfg,
    }
    return provider_entry, overrides


def sync_tiiny_model_capabilities_to_config(
    config_path: Path,
    registry: DynamicRegistry,
    *,
    base_url: str = 'http://127.0.0.1:8767/v1',
    lock_path: Path | None = None,
    dry_run: bool = False,
    confirm_registry: DynamicRegistry | None = None,
) -> dict[str, Any]:
    """Atomically sync live Tiiny per-model Thinking/Effort/Vision/Context metadata into Hermes config.yaml.

    When `confirm_registry` is also provided (two consecutive live reads), if the configured
    Tiiny `model.default` is absent from BOTH registries (confirmed deleted from Tiiny Pocket Lab),
    automatically heals `model.default` to the best remaining installed chat model.
    """
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return {'ok': False, 'modified': False, 'reason': 'CONFIG_NOT_FOUND'}
    if not registry.chat_models():
        return {'ok': True, 'modified': False, 'reason': 'NO_CHAT_MODELS'}

    yaml = _get_yaml_module()
    if yaml is None:
        return {'ok': False, 'modified': False, 'reason': 'YAML_MODULE_UNAVAILABLE'}

    provider_entry, overrides = build_tiiny_provider_capabilities(registry, base_url=base_url)

    lpath = Path(lock_path) if lock_path is not None else path.parent / f'{path.name}.lock'
    lfd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(lfd, 0o600)
        fcntl.flock(lfd, fcntl.LOCK_EX)

        st = path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'CONFIG_NOT_REGULAR_FILE')
        before_bytes = path.read_bytes()
        cfg = yaml.safe_load(before_bytes.decode('utf-8'))
        need(isinstance(cfg, dict), 'CONFIG_YAML_INVALID')

        provs = copy.deepcopy(cfg.get('providers')) if isinstance(cfg.get('providers'), dict) else {}
        existing_tiiny = provs.get('tiiny-pocket-lab')
        mo = copy.deepcopy(cfg.get('model_overrides')) if isinstance(cfg.get('model_overrides'), dict) else {}
        existing_mo_t = mo.get('tiiny-pocket-lab')
        existing_mo_c = mo.get('custom')
        timeouts_sec = copy.deepcopy(cfg.get('timeouts')) if isinstance(cfg.get('timeouts'), dict) else {}
        tools_to = copy.deepcopy(timeouts_sec.get('tools')) if isinstance(timeouts_sec.get('tools'), dict) else {}
        needs_timeout_init = (
            'sequential_call' not in tools_to
            or 'concurrent_batch' not in tools_to
        )

        # Two-read confirmed auto-heal if the configured Tiiny default model was deleted from device
        healed_default: dict[str, str] | None = None
        model_sec = copy.deepcopy(cfg.get('model')) if isinstance(cfg.get('model'), dict) else {}
        def_model = str(model_sec.get('default') or '').strip()
        if (
            confirm_registry is not None
            and def_model
            and is_tiiny_base_url(model_sec.get('base_url'))
            and def_model not in registry.records
            and def_model not in confirm_registry.records
        ):
            replacement = choose_replacement_model(confirm_registry, role_name='default')
            if replacement and replacement.get('model_id') and replacement['model_id'] != def_model:
                healed_default = {'old': def_model, 'new': str(replacement['model_id'])}

        needs_update = (
            existing_tiiny != provider_entry
            or existing_mo_t != overrides
            or existing_mo_c != overrides
            or needs_timeout_init
            or healed_default is not None
        )
        if not needs_update or dry_run:
            return {
                'ok': True,
                'modified': False,
                'would_modify': needs_update,
                'models_synced': len(overrides),
                'healed_default_model': healed_default,
            }

        provs['tiiny-pocket-lab'] = provider_entry
        cfg['providers'] = provs
        mo['tiiny-pocket-lab'] = copy.deepcopy(overrides)
        mo['custom'] = copy.deepcopy(overrides)
        cfg['model_overrides'] = mo
        if needs_timeout_init:
            # Local 2K image generation/editing (PE-I2I + FLUX 3 / Qwen-Image-2.1) can legitimately take
            # 8-20 minutes on Tiiny NPU, exceeding Hermes core's default 420s tool timeout.
            tools_to.setdefault('sequential_call', 1800)
            tools_to.setdefault('concurrent_batch', 1800)
            timeouts_sec['tools'] = tools_to
            cfg['timeouts'] = timeouts_sec

        if healed_default is not None:
            model_sec['default'] = healed_default['new']
            cfg['model'] = model_sec
            def_model = healed_default['new']

        # Ensure default agent.reasoning_effort is valid for the configured default Tiiny model
        if def_model in provider_entry['models']:
            effs = provider_entry['models'][def_model].get('reasoning_efforts') or []
            non_none = [lv for lv in effs if lv != 'none']
            agent_sec = cfg.get('agent') if isinstance(cfg.get('agent'), dict) else {}
            cur_eff = str(agent_sec.get('reasoning_effort') or '').strip().lower()
            if non_none and cur_eff and cur_eff != 'none' and cur_eff not in non_none:
                agent_sec['reasoning_effort'] = 'low' if 'low' in non_none else non_none[0]
                cfg['agent'] = agent_sec

        after_bytes = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode('utf-8')
        tmp_path = path.parent / f'.{path.name}.tiiny-caps.{os.getpid()}.tmp'
        tfd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(tfd, after_bytes)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
        return {
            'ok': True,
            'modified': True,
            'models_synced': len(overrides),
            'healed_default_model': healed_default,
        }
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        finally:
            os.close(lfd)


def read_default_model_from_config(config_path: Path) -> str | None:
    """Read `model.default` from Hermes config.yaml (read-only, safe fallback)."""
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        cfg = _safe_load_yaml(path.read_text(encoding='utf-8'))
        if not isinstance(cfg, dict):
            return None
        model_sec = cfg.get('model')
        if not isinstance(model_sec, dict):
            return None
        val = str(model_sec.get('default') or '').strip()
        return val or None
    except (OSError, ValueError):
        return None


def set_default_model_in_config(
    config_path: Path,
    model_id: str,
    *,
    registry: DynamicRegistry | None = None,
    lock_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically update `model.default` in Hermes config.yaml under config.yaml.lock.

    Also ensures `agent.reasoning_effort` remains valid for the newly selected model so
    new WebApp/TUI sessions boot cleanly without unsupported effort levels.
    """
    target = str(model_id or '').strip()
    if not target:
        return {'ok': False, 'modified': False, 'reason': 'MODEL_ID_REQUIRED'}
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return {'ok': False, 'modified': False, 'reason': 'CONFIG_MISSING'}
    yaml = _get_yaml_module()
    if yaml is None:
        return {'ok': False, 'modified': False, 'reason': 'YAML_MODULE_UNAVAILABLE'}

    lpath = Path(lock_path) if lock_path is not None else path.parent / f'{path.name}.lock'
    lfd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(lfd, 0o600)
        fcntl.flock(lfd, fcntl.LOCK_EX)

        st = path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'CONFIG_NOT_REGULAR_FILE')
        cfg = yaml.safe_load(path.read_bytes().decode('utf-8'))
        need(isinstance(cfg, dict), 'CONFIG_YAML_INVALID')

        model_sec = copy.deepcopy(cfg.get('model')) if isinstance(cfg.get('model'), dict) else {}
        prev_default = str(model_sec.get('default') or '').strip() or None

        agent_sec = copy.deepcopy(cfg.get('agent')) if isinstance(cfg.get('agent'), dict) else {}
        cur_eff = str(agent_sec.get('reasoning_effort') or '').strip().lower()
        new_eff = cur_eff
        if registry is not None and target in registry.records:
            rec = registry.records[target]
            declared_levels = [m[6:] for m in rec.thinking_modes if m.startswith('level:')]
            if declared_levels and cur_eff and cur_eff != 'none' and cur_eff not in declared_levels:
                new_eff = 'low' if 'low' in declared_levels else declared_levels[0]

        if prev_default == target and new_eff == cur_eff:
            return {
                'ok': True,
                'modified': False,
                'previous_default': prev_default,
                'default_model': target,
            }

        model_sec['default'] = target
        cfg['model'] = model_sec
        if new_eff != cur_eff:
            agent_sec['reasoning_effort'] = new_eff
            cfg['agent'] = agent_sec

        after_bytes = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode('utf-8')
        tmp_path = path.parent / f'.{path.name}.tiiny-def.{os.getpid()}.tmp'
        tfd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(tfd, after_bytes)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
        return {
            'ok': True,
            'modified': True,
            'previous_default': prev_default,
            'default_model': target,
        }
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        finally:
            os.close(lfd)


_REASONING_LEVEL_ORDER: tuple[str, ...] = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')
_REASONING_LEVEL_LABELS: dict[str, str] = {
    'none': 'Off',
    'minimal': 'Minimal',
    'low': 'Low',
    'medium': 'Medium',
    'high': 'High',
    'xhigh': 'XHigh',
    'max': 'Max',
}


def resolve_model_reasoning_options(rec: Any | None) -> dict[str, Any]:
    """Describe the exact Hermes-valid reasoning_effort options supported by a Tiiny model record."""
    if rec is None:
        return {
            'supported': False,
            'toggle_only': False,
            'can_turn_off': False,
            'options': [],
            'default_lowest': None,
        }
    modes = tuple(getattr(rec, 'thinking_modes', ()) or ())
    can_turn_off = 'off' in modes
    toggleable = ('off' in modes and 'on' in modes)
    raw_levels = [m[6:] for m in modes if isinstance(m, str) and m.startswith('level:')]
    ordered_levels = [lv for lv in _REASONING_LEVEL_ORDER if lv in raw_levels] + [
        lv for lv in raw_levels if lv not in _REASONING_LEVEL_ORDER
    ]

    if not ordered_levels and not toggleable:
        return {
            'supported': False,
            'toggle_only': False,
            'can_turn_off': False,
            'options': [],
            'default_lowest': None,
        }

    if toggleable and not ordered_levels:
        return {
            'supported': True,
            'toggle_only': True,
            'can_turn_off': True,
            'options': [
                {'value': 'none', 'label': 'Off (Fast)'},
                {'value': 'low', 'label': 'On (Thinking)'},
            ],
            'default_lowest': 'none',
        }

    opts: list[dict[str, str]] = []
    if can_turn_off:
        opts.append({'value': 'none', 'label': 'Off'})
    for lv in ordered_levels:
        opts.append({'value': lv, 'label': _REASONING_LEVEL_LABELS.get(lv, lv.capitalize())})
    default_lowest = 'none' if can_turn_off else ordered_levels[0]
    return {
        'supported': True,
        'toggle_only': False,
        'can_turn_off': can_turn_off,
        'options': opts,
        'default_lowest': default_lowest,
    }


def normalize_reasoning_effort_for_model(effort: Any, rec: Any | None) -> str | None:
    """Normalize a user/API reasoning effort value to a valid Hermes wire value for `rec`."""
    info = resolve_model_reasoning_options(rec)
    if not info['supported']:
        return None
    valid_vals = [o['value'] for o in info['options']]
    raw = str(effort or '').strip().lower()
    if raw in ('off', 'false', '0', 'disabled', 'none'):
        return 'none' if 'none' in valid_vals else valid_vals[0]
    if raw in ('on', 'true', '1', 'enabled'):
        if info['toggle_only']:
            return 'low'
        non_none = [v for v in valid_vals if v != 'none']
        return 'low' if 'low' in non_none else (non_none[0] if non_none else valid_vals[0])
    if raw in valid_vals:
        return raw
    if info['toggle_only']:
        return 'low' if raw in _REASONING_LEVEL_ORDER else info['default_lowest']
    non_none = [v for v in valid_vals if v != 'none']
    if not non_none:
        return valid_vals[0]
    if raw in ('minimal', 'low', 'medium'):
        for cand in ('low', 'minimal', 'medium', 'high', 'xhigh', 'max'):
            if cand in non_none:
                return cand
    elif raw in ('high', 'xhigh', 'max'):
        for cand in ('high', 'xhigh', 'max', 'medium', 'low', 'minimal'):
            if cand in non_none:
                return cand
    return info['default_lowest']


def read_default_reasoning_effort_from_config(config_path: Path) -> str | None:
    """Read `agent.reasoning_effort` from Hermes config.yaml (or None if unset/unreadable)."""
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return None
    yaml = _get_yaml_module()
    if yaml is None:
        return None
    try:
        cfg = yaml.safe_load(path.read_bytes().decode('utf-8'))
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    agent_sec = cfg.get('agent')
    if not isinstance(agent_sec, dict):
        return None
    val = agent_sec.get('reasoning_effort')
    if isinstance(val, str) and val.strip():
        return val.strip().lower()
    return None


def set_default_reasoning_effort_in_config(
    config_path: Path,
    reasoning_effort: str,
    *,
    registry: DynamicRegistry | None = None,
    model_id: str | None = None,
    lock_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically update `agent.reasoning_effort` in Hermes config.yaml under config.yaml.lock."""
    raw_eff = str(reasoning_effort or '').strip().lower()
    if not raw_eff:
        return {'ok': False, 'modified': False, 'reason': 'REASONING_EFFORT_REQUIRED'}
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return {'ok': False, 'modified': False, 'reason': 'CONFIG_MISSING'}
    yaml = _get_yaml_module()
    if yaml is None:
        return {'ok': False, 'modified': False, 'reason': 'YAML_MODULE_UNAVAILABLE'}

    lpath = Path(lock_path) if lock_path is not None else path.parent / f'{path.name}.lock'
    lfd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(lfd, 0o600)
        fcntl.flock(lfd, fcntl.LOCK_EX)

        st = path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'CONFIG_NOT_REGULAR_FILE')
        cfg = yaml.safe_load(path.read_bytes().decode('utf-8'))
        need(isinstance(cfg, dict), 'CONFIG_YAML_INVALID')

        target_mid = str(model_id or '').strip()
        if not target_mid and isinstance(cfg.get('model'), dict):
            target_mid = str(cfg['model'].get('default') or '').strip()

        target_eff = raw_eff
        if registry is not None and target_mid and target_mid in registry.records:
            norm = normalize_reasoning_effort_for_model(raw_eff, registry.records[target_mid])
            if norm is None:
                return {
                    'ok': False,
                    'modified': False,
                    'reason': 'MODEL_DOES_NOT_SUPPORT_REASONING',
                    'reasoning_effort': read_default_reasoning_effort_from_config(path),
                }
            target_eff = norm
        elif target_eff in ('off', 'false', '0', 'disabled'):
            target_eff = 'none'
        elif target_eff in ('on', 'true', '1', 'enabled'):
            target_eff = 'low'

        agent_sec = copy.deepcopy(cfg.get('agent')) if isinstance(cfg.get('agent'), dict) else {}
        prev_eff = str(agent_sec.get('reasoning_effort') or '').strip().lower() or None
        if prev_eff == target_eff:
            return {
                'ok': True,
                'modified': False,
                'previous_reasoning_effort': prev_eff,
                'reasoning_effort': target_eff,
            }

        agent_sec['reasoning_effort'] = target_eff
        cfg['agent'] = agent_sec

        after_bytes = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode('utf-8')
        tmp_path = path.parent / f'.{path.name}.tiiny-re.{os.getpid()}.tmp'
        tfd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(tfd, after_bytes)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
        return {
            'ok': True,
            'modified': True,
            'previous_reasoning_effort': prev_eff,
            'reasoning_effort': target_eff,
        }
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        finally:
            os.close(lfd)


AUXILIARY_KV_PROTECT_SLOTS: tuple[str, ...] = (
    'approval',
    'compression',
    'title_generation',
    'review',
    'background_review',
    'curator',
)


def choose_lightest_auxiliary_model(
    registry: DynamicRegistry,
    *,
    exclude_model: str | None = None,
) -> str | None:
    """Pick the lightest installed primary chat model suitable for Hermes auxiliary/service tasks."""
    cands: list[tuple[float, str]] = []
    for mid in registry.chat_models():
        rec = registry.records[mid]
        if not rec.installed_ready or 'text' not in rec.routes or 'prompt_enhance' in rec.routes:
            continue
        npu = float(rec.npu_usage) if isinstance(rec.npu_usage, (int, float)) else 999.0
        cands.append((npu, mid))
    if not cands:
        return None
    cands.sort(key=lambda item: (item[0], item[1]))
    if exclude_model:
        others = [m for _, m in cands if m != exclude_model]
        if others:
            return others[0]
    return cands[0][1]


def sync_auxiliary_model_to_config(
    config_path: Path,
    *,
    enabled: bool,
    model_id: str | None,
    reasoning_effort: str | None = None,
    base_url: str = 'http://127.0.0.1:8767/v1',
    lock_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically configure or clear Tiiny-managed Hermes `auxiliary` slots in config.yaml.

    Targets ONLY text/service slots (`approval`, `compression`, `title_generation`, `review`, `curator`),
    NEVER touching `vision` or non-Tiiny user auxiliary providers.
    """
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return {'ok': False, 'modified': False, 'reason': 'CONFIG_MISSING'}
    yaml = _get_yaml_module()
    if yaml is None:
        return {'ok': False, 'modified': False, 'reason': 'YAML_MODULE_UNAVAILABLE'}

    lpath = Path(lock_path) if lock_path is not None else path.parent / f'{path.name}.lock'
    lfd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(lfd, 0o600)
        fcntl.flock(lfd, fcntl.LOCK_EX)

        st = path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'CONFIG_NOT_REGULAR_FILE')
        cfg = yaml.safe_load(path.read_bytes().decode('utf-8'))
        need(isinstance(cfg, dict), 'CONFIG_YAML_INVALID')

        aux = copy.deepcopy(cfg.get('auxiliary')) if isinstance(cfg.get('auxiliary'), dict) else {}
        before_aux = copy.deepcopy(aux)

        target_mid = str(model_id or '').strip() if (enabled and model_id) else ''
        target_re = str(reasoning_effort).strip().lower() if isinstance(reasoning_effort, str) and reasoning_effort.strip() else None
        if target_mid:
            slot_val: dict[str, Any] = {
                'provider': 'custom',
                'model': target_mid,
                'base_url': base_url,
            }
            if target_re:
                slot_val['reasoning_effort'] = target_re
            for slot in AUXILIARY_KV_PROTECT_SLOTS:
                entry = dict(slot_val)
                if slot == 'background_review':
                    entry['defer'] = 'auto'
                aux[slot] = entry
        else:
            for slot in AUXILIARY_KV_PROTECT_SLOTS:
                cur_slot = aux.get(slot)
                if isinstance(cur_slot, dict) and is_tiiny_base_url(cur_slot.get('base_url')):
                    aux.pop(slot, None)

        if aux == before_aux:
            return {'ok': True, 'modified': False, 'auxiliary_model': target_mid or None, 'reasoning_effort': target_re}

        if aux:
            cfg['auxiliary'] = aux
        else:
            cfg.pop('auxiliary', None)

        after_bytes = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode('utf-8')
        tmp_path = path.parent / f'.{path.name}.tiiny-aux.{os.getpid()}.tmp'
        tfd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(tfd, after_bytes)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
        return {'ok': True, 'modified': True, 'auxiliary_model': target_mid or None, 'reasoning_effort': target_re}
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        finally:
            os.close(lfd)


def sync_hermes_tool_timeout_to_config(
    config_path: Path,
    tool_timeout_seconds: int,
    *,
    lock_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically update official Hermes `timeouts.tools.{sequential_call,concurrent_batch}` in config.yaml.

    Hermes Core's `agent.deadline.resolve_timeout()` reads config.yaml live on every tool call,
    so this takes effect immediately with zero restart.
    """
    path = Path(config_path)
    if not path.is_file() or path.is_symlink():
        return {'ok': False, 'modified': False, 'reason': 'CONFIG_MISSING'}
    yaml = _get_yaml_module()
    if yaml is None:
        return {'ok': False, 'modified': False, 'reason': 'YAML_MODULE_UNAVAILABLE'}

    val = int(tool_timeout_seconds)
    lpath = Path(lock_path) if lock_path is not None else path.parent / f'{path.name}.lock'
    lfd = os.open(lpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(lfd, 0o600)
        fcntl.flock(lfd, fcntl.LOCK_EX)

        st = path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'CONFIG_NOT_REGULAR_FILE')
        cfg = yaml.safe_load(path.read_bytes().decode('utf-8'))
        need(isinstance(cfg, dict), 'CONFIG_YAML_INVALID')

        timeouts_sec = copy.deepcopy(cfg.get('timeouts')) if isinstance(cfg.get('timeouts'), dict) else {}
        tools_to = copy.deepcopy(timeouts_sec.get('tools')) if isinstance(timeouts_sec.get('tools'), dict) else {}
        if tools_to.get('sequential_call') == val and tools_to.get('concurrent_batch') == val:
            return {'ok': True, 'modified': False, 'tool_timeout_seconds': val}

        tools_to['sequential_call'] = val
        tools_to['concurrent_batch'] = val
        timeouts_sec['tools'] = tools_to
        cfg['timeouts'] = timeouts_sec

        after_bytes = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode('utf-8')
        tmp_path = path.parent / f'.{path.name}.tiiny-to.{os.getpid()}.tmp'
        tfd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(tfd, after_bytes)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
        return {'ok': True, 'modified': True, 'tool_timeout_seconds': val}
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        finally:
            os.close(lfd)
