"""Per-model default parameter profiles & NPU residency settings with live validation (v1.2.0).

Design invariants:
  - Lives strictly in user data (`~/.hermes/tiiny-model-profiles.json`), completely outside
    `hermes-agent/` so Hermes updates never conflict with or overwrite user settings (A15/G11).
  - Supports every real sampling/generation parameter validated by Tiiny Gateway:
      * OpenAI standard: temperature, top_p, presence_penalty, frequency_penalty, max_tokens, seed
      * Tiiny/llama.cpp extended: min_p, top_k, repetition_penalty
      * Thinking control: default_thinking (validated strictly against live /catalog modes!)
  - Stores global NPU residency policy (`gateway_settings.residency_mode`):
      * "multi_fit" (default): co-reside models while NPU headroom permits (<= 95%)
      * "single_model": unload idle other models before running target model (1 model in NPU)
  - Strict precedence rule:
        Explicit User/Caller Parameter > Saved Model Profile Default > Device / TiinyOS Default
  - Atomic locked writes (`flock` + temp + `fsync` + `os.replace`, `0600` permissions).
"""
from __future__ import annotations

import copy
import fcntl
import json
import math
import os
from pathlib import Path
import stat
from typing import Any

try:
    from hermes_tiiny.dynamic_registry import DynamicRegistry
    from hermes_tiiny.recovery_policy import mid, need
except ImportError:
    from dynamic_registry import DynamicRegistry  # type: ignore
    from recovery_policy import mid, need  # type: ignore

OPENAI_TOPLEVEL_KEYS = ('temperature', 'top_p', 'presence_penalty', 'frequency_penalty', 'max_tokens', 'seed')
EXTENDED_EXTRA_BODY_KEYS = ('min_p', 'top_k', 'repetition_penalty')
ALLOWED_SAMPLING_KEYS = (*OPENAI_TOPLEVEL_KEYS, *EXTENDED_EXTRA_BODY_KEYS)
ALLOWED_PROFILE_KEYS = frozenset((*ALLOWED_SAMPLING_KEYS, 'default_thinking', 'notes'))
VALID_RESIDENCY_MODES = frozenset(('multi_fit', 'single_model'))
DEFAULT_NPU_CHAT_LIMIT_PERCENT = 95.0
DEFAULT_NPU_IMAGE_LIMIT_PERCENT = 85.0
MIN_NPU_LIMIT_PERCENT = 50.0
MAX_NPU_LIMIT_PERCENT = 100.0
DEFAULT_IMAGE_TIMEOUT_SECONDS = 1500
DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS = 1800
MIN_IMAGE_TIMEOUT_SECONDS = 120
MIN_HERMES_TOOL_TIMEOUT_SECONDS = 180
MAX_TIMEOUT_SECONDS = 3600
DEFAULT_REMEMBER_LAST_CHAT_MODEL = True
DEFAULT_REMEMBER_REASONING_EFFORT = True
DEFAULT_AUXILIARY_ENABLED = True
DEFAULT_AUXILIARY_KEEP_RESIDENT = True
VALID_REASONING_EFFORT_VALUES = frozenset(('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'))
VALID_DELEGATE_TOOLS_MODES = frozenset(('consult_only', 'read_only', 'full_agent'))
DEFAULT_DELEGATE_TOOLS_MODE = 'consult_only'
VALID_EXTERNAL_BUSY_POLICIES = frozenset(('notify_fast', 'wait_queue'))
DEFAULT_EXTERNAL_BUSY_POLICY = 'notify_fast'


def _validate_npu_limit(value: Any, *, code: str) -> float:
    need(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and MIN_NPU_LIMIT_PERCENT <= float(value) <= MAX_NPU_LIMIT_PERCENT,
        f'{code}:must be between {int(MIN_NPU_LIMIT_PERCENT)} and {int(MAX_NPU_LIMIT_PERCENT)}',
    )
    return round(float(value), 1)


def _validate_timeout_seconds(value: Any, *, min_s: int, max_s: int, code: str) -> int:
    need(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and min_s <= float(value) <= max_s,
        f'{code}:must be between {min_s} and {max_s} seconds',
    )
    return int(round(float(value)))


def validate_profile_entry(
    model_id: str,
    entry: dict[str, Any],
    *,
    registry: DynamicRegistry | None = None,
) -> dict[str, Any]:
    """Validate one per-model profile against numeric bounds and optional live DynamicRegistry."""
    need(mid(model_id), 'PROFILE_MODEL_ID_INVALID')
    need(isinstance(entry, dict), 'PROFILE_ENTRY_NOT_DICT')
    unknown = set(entry.keys()) - ALLOWED_PROFILE_KEYS
    need(not unknown, f'PROFILE_UNKNOWN_KEYS:{",".join(sorted(unknown))}')

    cleaned: dict[str, Any] = {}
    if 'temperature' in entry and entry['temperature'] is not None:
        v = entry['temperature']
        need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0.0 <= float(v) <= 2.0, 'PROFILE_INVALID_TEMPERATURE')
        cleaned['temperature'] = float(v)
    if 'top_p' in entry and entry['top_p'] is not None:
        v = entry['top_p']
        need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0.0 < float(v) <= 1.0, 'PROFILE_INVALID_TOP_P')
        cleaned['top_p'] = float(v)
    if 'min_p' in entry and entry['min_p'] is not None:
        v = entry['min_p']
        need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0.0 <= float(v) <= 1.0, 'PROFILE_INVALID_MIN_P')
        cleaned['min_p'] = float(v)
    if 'top_k' in entry and entry['top_k'] is not None:
        v = entry['top_k']
        need(type(v) is int and 0 <= v <= 1000, 'PROFILE_INVALID_TOP_K')
        cleaned['top_k'] = v
    if 'presence_penalty' in entry and entry['presence_penalty'] is not None:
        v = entry['presence_penalty']
        need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and -2.0 <= float(v) <= 2.0, 'PROFILE_INVALID_PRESENCE_PENALTY')
        cleaned['presence_penalty'] = float(v)
    if 'frequency_penalty' in entry and entry['frequency_penalty'] is not None:
        v = entry['frequency_penalty']
        need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and -2.0 <= float(v) <= 2.0, 'PROFILE_INVALID_FREQUENCY_PENALTY')
        cleaned['frequency_penalty'] = float(v)
    if 'repetition_penalty' in entry and entry['repetition_penalty'] is not None:
        v = entry['repetition_penalty']
        need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0.1 <= float(v) <= 5.0, 'PROFILE_INVALID_REPETITION_PENALTY')
        cleaned['repetition_penalty'] = float(v)
    if 'max_tokens' in entry and entry['max_tokens'] is not None:
        v = entry['max_tokens']
        need(type(v) is int and 1 <= v <= 262144, 'PROFILE_INVALID_MAX_TOKENS')
        if registry is not None:
            rec = registry.records.get(model_id)
            if rec is not None and rec.declared_context_window is not None:
                need(v <= rec.declared_context_window, 'PROFILE_MAX_TOKENS_EXCEEDS_CONTEXT')
        cleaned['max_tokens'] = v
    if 'seed' in entry and entry['seed'] is not None:
        v = entry['seed']
        need(type(v) is int and 0 <= v <= 2**63 - 1, 'PROFILE_INVALID_SEED')
        cleaned['seed'] = v
    if 'default_thinking' in entry and entry['default_thinking'] is not None:
        th = entry['default_thinking']
        need(isinstance(th, str) and bool(th.strip()), 'PROFILE_INVALID_THINKING')
        if registry is not None:
            rec = registry.records.get(model_id)
            need(rec is not None, 'PROFILE_MODEL_NOT_INSTALLED')
            need(
                th in rec.thinking_modes,
                f'PROFILE_THINKING_NOT_DECLARED:{th}:allowed={",".join(rec.thinking_modes)}',
            )
        cleaned['default_thinking'] = th
    if 'notes' in entry and entry['notes'] is not None:
        need(isinstance(entry['notes'], str) and len(entry['notes']) <= 500, 'PROFILE_INVALID_NOTES')
        cleaned['notes'] = entry['notes']
    return cleaned


def recommended_preset_for_model(model_id: str, registry: DynamicRegistry) -> dict[str, Any] | None:
    """Return an advisory optimal preset validated against live DynamicRegistry (never auto-forced)."""
    rec = registry.records.get(model_id)
    if rec is None or not rec.installed_ready or 'text' not in rec.routes:
        return None
    low = model_id.lower()
    if 'qwen4' in low:
        th = 'level:low' if 'level:low' in rec.thinking_modes else ('off' if 'off' in rec.thinking_modes else 'default')
        return validate_profile_entry(
            model_id,
            {
                'temperature': 0.7,
                'top_p': 0.95,
                'min_p': 0.0,
                'presence_penalty': 1.5,
                'repetition_penalty': 1.0,
                'default_thinking': th,
                'notes': 'Community-verified Qwen4 anti-reconsider-loop profile (valid low/high/xhigh levels only).',
            },
            registry=registry,
        )
    if 'coder' in low:
        th = 'off' if 'off' in rec.thinking_modes else 'default'
        return validate_profile_entry(
            model_id,
            {
                'temperature': 0.0,
                'top_p': 0.95,
                'repetition_penalty': 1.0,
                'default_thinking': th,
                'notes': 'Deterministic low-temperature coding profile.',
            },
            registry=registry,
        )
    if 'qwen3.6' in low or 'qwen3.8' in low or 'daisyrose' in low:
        th = 'level:low' if 'level:low' in rec.thinking_modes else ('off' if 'off' in rec.thinking_modes else 'default')
        return validate_profile_entry(
            model_id,
            {
                'temperature': 0.6,
                'top_p': 0.95,
                'min_p': 0.0,
                'top_k': 20,
                'presence_penalty': 0.0,
                'repetition_penalty': 1.0,
                'default_thinking': th,
                'notes': 'Balanced Qwen3.6/3.8 reasoning & general-purpose profile.',
            },
            registry=registry,
        )
    if 'flint' in low:
        return validate_profile_entry(
            model_id,
            {
                'temperature': 0.6,
                'top_p': 0.95,
                'repetition_penalty': 1.0,
                'default_thinking': 'on' if 'on' in rec.thinking_modes else 'default',
                'notes': 'Deep reasoning coding profile for RecursiveSI/flint.',
            },
            registry=registry,
        )
    return None


def resolve_effective_params(
    *,
    model_id: str,
    registry: DynamicRegistry,
    profile: dict[str, Any] | None = None,
    explicit_sampling: dict[str, Any] | None = None,
    explicit_thinking: str | None = None,
    fallback_thinking: str | None = None,
) -> dict[str, Any]:
    """Resolve effective sampling & Thinking parameters with strict precedence:
        Explicit Caller Parameter > Saved Model Profile Default > Fallback / Device Default.
    """
    rec = registry.records.get(model_id)
    need(rec is not None and rec.installed_ready and 'text' in rec.routes, 'RESOLVE_MODEL_UNAVAILABLE')

    prof = profile or {}
    exp = explicit_sampling or {}

    if explicit_thinking is not None:
        need(explicit_thinking in rec.thinking_modes, f'EXPLICIT_THINKING_UNSUPPORTED:{explicit_thinking}')
        thinking = explicit_thinking
        thinking_source = 'explicit'
    elif prof.get('default_thinking') in rec.thinking_modes:
        thinking = str(prof['default_thinking'])
        thinking_source = 'profile'
    elif fallback_thinking is not None and fallback_thinking in rec.thinking_modes:
        thinking = fallback_thinking
        thinking_source = 'fallback'
    elif 'off' in rec.thinking_modes:
        thinking = 'off'
        thinking_source = 'auto_off'
    elif 'default' in rec.thinking_modes:
        thinking = 'default'
        thinking_source = 'device_default'
    else:
        need(bool(rec.thinking_modes), 'NO_THINKING_MODE_DECLARED')
        thinking = rec.thinking_modes[0]
        thinking_source = 'device_default'

    sampling: dict[str, Any] = {}
    sampling_sources: dict[str, str] = {}
    for key in ALLOWED_SAMPLING_KEYS:
        if key in exp and exp[key] is not None:
            sampling[key] = exp[key]
            sampling_sources[key] = 'explicit'
        elif key in prof and prof[key] is not None:
            sampling[key] = prof[key]
            sampling_sources[key] = 'profile'

    return {
        'model_id': model_id,
        'thinking': thinking,
        'thinking_source': thinking_source,
        'wire_fields': copy.deepcopy(rec.thinking_wire_fields[thinking]),
        'sampling': sampling,
        'sampling_sources': sampling_sources,
    }


class ModelProfileStore:
    """Atomic, locked JSON store for per-model Tiiny default profiles & gateway residency mode."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock_path = self.path.parent / f'{self.path.name}.lock'

    def _load_doc(self) -> dict[str, Any]:
        default_gw = {
            'residency_mode': 'multi_fit',
            'npu_chat_limit_percent': DEFAULT_NPU_CHAT_LIMIT_PERCENT,
            'npu_image_limit_percent': DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
            'image_generation_timeout_seconds': DEFAULT_IMAGE_TIMEOUT_SECONDS,
            'hermes_tool_timeout_seconds': DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS,
            'remember_last_chat_model': DEFAULT_REMEMBER_LAST_CHAT_MODEL,
            'remember_reasoning_effort': DEFAULT_REMEMBER_REASONING_EFFORT,
            'auxiliary_enabled': DEFAULT_AUXILIARY_ENABLED,
            'auxiliary_model': None,
            'auxiliary_keep_resident': DEFAULT_AUXILIARY_KEEP_RESIDENT,
            'auxiliary_reasoning_effort': None,
            'delegate_tools_mode': DEFAULT_DELEGATE_TOOLS_MODE,
            'external_busy_policy': DEFAULT_EXTERNAL_BUSY_POLICY,
        }
        if not self.path.exists():
            return {'schema': 1, 'gateway_settings': dict(default_gw), 'models': {}}
        st = self.path.lstat()
        need(not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode), 'PROFILE_STORE_NOT_REGULAR')
        raw = json.loads(self.path.read_text(encoding='utf-8'))
        need(isinstance(raw, dict) and raw.get('schema') == 1 and isinstance(raw.get('models'), dict), 'PROFILE_STORE_SCHEMA')
        gw_set = raw.get('gateway_settings')
        if not isinstance(gw_set, dict):
            gw_set = {}
        mode = gw_set.get('residency_mode', 'multi_fit')
        if mode not in VALID_RESIDENCY_MODES:
            mode = 'multi_fit'
        raw_chat = gw_set.get('npu_chat_limit_percent', DEFAULT_NPU_CHAT_LIMIT_PERCENT)
        try:
            chat_lim = _validate_npu_limit(raw_chat, code='INVALID_NPU_CHAT_LIMIT')
        except ValueError:
            chat_lim = DEFAULT_NPU_CHAT_LIMIT_PERCENT
        raw_img = gw_set.get('npu_image_limit_percent', DEFAULT_NPU_IMAGE_LIMIT_PERCENT)
        try:
            img_lim = _validate_npu_limit(raw_img, code='INVALID_NPU_IMAGE_LIMIT')
        except ValueError:
            img_lim = DEFAULT_NPU_IMAGE_LIMIT_PERCENT
        raw_img_to = gw_set.get('image_generation_timeout_seconds', DEFAULT_IMAGE_TIMEOUT_SECONDS)
        try:
            img_to = _validate_timeout_seconds(
                raw_img_to,
                min_s=MIN_IMAGE_TIMEOUT_SECONDS,
                max_s=MAX_TIMEOUT_SECONDS,
                code='INVALID_IMAGE_TIMEOUT',
            )
        except ValueError:
            img_to = DEFAULT_IMAGE_TIMEOUT_SECONDS
        raw_tool_to = gw_set.get('hermes_tool_timeout_seconds', DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS)
        try:
            tool_to = _validate_timeout_seconds(
                raw_tool_to,
                min_s=MIN_HERMES_TOOL_TIMEOUT_SECONDS,
                max_s=MAX_TIMEOUT_SECONDS,
                code='INVALID_TOOL_TIMEOUT',
            )
        except ValueError:
            tool_to = DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS
        if tool_to < img_to:
            tool_to = min(MAX_TIMEOUT_SECONDS, img_to)
        raw_rem = gw_set.get('remember_last_chat_model', DEFAULT_REMEMBER_LAST_CHAT_MODEL)
        remember_last = raw_rem if isinstance(raw_rem, bool) else DEFAULT_REMEMBER_LAST_CHAT_MODEL
        raw_rem_reason = gw_set.get('remember_reasoning_effort', DEFAULT_REMEMBER_REASONING_EFFORT)
        remember_reasoning = raw_rem_reason if isinstance(raw_rem_reason, bool) else DEFAULT_REMEMBER_REASONING_EFFORT
        raw_aux_en = gw_set.get('auxiliary_enabled', DEFAULT_AUXILIARY_ENABLED)
        aux_enabled = raw_aux_en if isinstance(raw_aux_en, bool) else DEFAULT_AUXILIARY_ENABLED
        raw_aux_model = gw_set.get('auxiliary_model')
        aux_model = str(raw_aux_model).strip() if isinstance(raw_aux_model, str) and raw_aux_model.strip() else None
        raw_aux_keep = gw_set.get('auxiliary_keep_resident', DEFAULT_AUXILIARY_KEEP_RESIDENT)
        aux_keep = raw_aux_keep if isinstance(raw_aux_keep, bool) else DEFAULT_AUXILIARY_KEEP_RESIDENT
        raw_aux_reason = gw_set.get('auxiliary_reasoning_effort')
        aux_reason: str | None = None
        if isinstance(raw_aux_reason, str) and raw_aux_reason.strip().lower() in VALID_REASONING_EFFORT_VALUES:
            aux_reason = raw_aux_reason.strip().lower()
        raw_del_mode = str(gw_set.get('delegate_tools_mode', DEFAULT_DELEGATE_TOOLS_MODE) or '').strip().lower()
        del_mode = raw_del_mode if raw_del_mode in VALID_DELEGATE_TOOLS_MODES else DEFAULT_DELEGATE_TOOLS_MODE
        raw_ext_pol = str(gw_set.get('external_busy_policy', DEFAULT_EXTERNAL_BUSY_POLICY) or '').strip().lower()
        ext_pol = raw_ext_pol if raw_ext_pol in VALID_EXTERNAL_BUSY_POLICIES else DEFAULT_EXTERNAL_BUSY_POLICY
        return {
            'schema': 1,
            'gateway_settings': {
                'residency_mode': mode,
                'npu_chat_limit_percent': chat_lim,
                'npu_image_limit_percent': img_lim,
                'image_generation_timeout_seconds': img_to,
                'hermes_tool_timeout_seconds': tool_to,
                'remember_last_chat_model': remember_last,
                'remember_reasoning_effort': remember_reasoning,
                'auxiliary_enabled': aux_enabled,
                'auxiliary_model': aux_model,
                'auxiliary_keep_resident': aux_keep,
                'auxiliary_reasoning_effort': aux_reason,
                'delegate_tools_mode': del_mode,
                'external_busy_policy': ext_pol,
            },
            'models': copy.deepcopy(raw['models']),
        }

    def load(self) -> dict[str, dict[str, Any]]:
        return self._load_doc()['models']

    def get(self, model_id: str) -> dict[str, Any] | None:
        return self.load().get(model_id)

    def get_residency_mode(self) -> str:
        return str(self._load_doc()['gateway_settings']['residency_mode'])

    def get_delegate_tools_mode(self) -> str:
        return str(self._load_doc()['gateway_settings']['delegate_tools_mode'])

    def set_delegate_tools_mode(self, mode: str) -> str:
        norm = str(mode or '').strip().lower()
        need(norm in VALID_DELEGATE_TOOLS_MODES, 'INVALID_DELEGATE_TOOLS_MODE')
        doc = self._load_doc()
        doc['gateway_settings']['delegate_tools_mode'] = norm
        self._write_locked(doc)
        return norm

    def get_npu_limits(self) -> dict[str, float]:
        gw = self._load_doc()['gateway_settings']
        return {
            'chat_limit_percent': float(gw['npu_chat_limit_percent']),
            'image_limit_percent': float(gw['npu_image_limit_percent']),
        }

    def get_timeouts(self) -> dict[str, int]:
        gw = self._load_doc()['gateway_settings']
        return {
            'image_generation_timeout_seconds': int(gw['image_generation_timeout_seconds']),
            'hermes_tool_timeout_seconds': int(gw['hermes_tool_timeout_seconds']),
        }

    def get_remember_last_chat_model(self) -> bool:
        return bool(self._load_doc()['gateway_settings'].get('remember_last_chat_model', DEFAULT_REMEMBER_LAST_CHAT_MODEL))

    def set_remember_last_chat_model(self, enabled: bool) -> bool:
        need(isinstance(enabled, bool), 'INVALID_REMEMBER_LAST_CHAT_MODEL')
        doc = self._load_doc()
        doc['gateway_settings']['remember_last_chat_model'] = enabled
        self._write_locked(doc)
        return enabled

    def get_remember_reasoning_effort(self) -> bool:
        return bool(self._load_doc()['gateway_settings'].get('remember_reasoning_effort', DEFAULT_REMEMBER_REASONING_EFFORT))

    def set_remember_reasoning_effort(self, enabled: bool) -> bool:
        need(isinstance(enabled, bool), 'INVALID_REMEMBER_REASONING_EFFORT')
        doc = self._load_doc()
        doc['gateway_settings']['remember_reasoning_effort'] = enabled
        self._write_locked(doc)
        return enabled

    def get_auxiliary_settings(self) -> dict[str, Any]:
        gw = self._load_doc()['gateway_settings']
        return {
            'enabled': bool(gw.get('auxiliary_enabled', DEFAULT_AUXILIARY_ENABLED)),
            'model': gw.get('auxiliary_model'),
            'keep_resident': bool(gw.get('auxiliary_keep_resident', DEFAULT_AUXILIARY_KEEP_RESIDENT)),
            'reasoning_effort': gw.get('auxiliary_reasoning_effort'),
        }

    def get_external_busy_policy(self) -> str:
        val = str(self._load_doc()['gateway_settings'].get('external_busy_policy', DEFAULT_EXTERNAL_BUSY_POLICY)).strip().lower()
        return val if val in VALID_EXTERNAL_BUSY_POLICIES else DEFAULT_EXTERNAL_BUSY_POLICY

    def set_external_busy_policy(self, policy: str) -> str:
        norm = str(policy or '').strip().lower()
        need(norm in VALID_EXTERNAL_BUSY_POLICIES, f'INVALID_EXTERNAL_BUSY_POLICY:{norm}')
        doc = self._load_doc()
        doc['gateway_settings']['external_busy_policy'] = norm
        self._write_locked(doc)
        return norm

    def set_auxiliary_settings(
        self,
        *,
        enabled: bool | None = None,
        model: str | None = None,
        clear_model: bool = False,
        keep_resident: bool | None = None,
        reasoning_effort: str | None = None,
        clear_reasoning_effort: bool = False,
    ) -> dict[str, Any]:
        doc = self._load_doc()
        gw = doc['gateway_settings']
        if enabled is not None:
            need(isinstance(enabled, bool), 'INVALID_AUXILIARY_ENABLED')
            gw['auxiliary_enabled'] = enabled
        if clear_model:
            gw['auxiliary_model'] = None
        elif model is not None:
            m = str(model).strip()
            gw['auxiliary_model'] = m or None
        if keep_resident is not None:
            need(isinstance(keep_resident, bool), 'INVALID_AUXILIARY_KEEP_RESIDENT')
            gw['auxiliary_keep_resident'] = keep_resident
        if clear_reasoning_effort:
            gw['auxiliary_reasoning_effort'] = None
        elif reasoning_effort is not None:
            r = str(reasoning_effort).strip().lower()
            need(r in VALID_REASONING_EFFORT_VALUES, f'INVALID_AUXILIARY_REASONING_EFFORT:{r}')
            gw['auxiliary_reasoning_effort'] = r
        self._write_locked(doc)
        return {
            'enabled': bool(gw.get('auxiliary_enabled', DEFAULT_AUXILIARY_ENABLED)),
            'model': gw.get('auxiliary_model'),
            'keep_resident': bool(gw.get('auxiliary_keep_resident', DEFAULT_AUXILIARY_KEEP_RESIDENT)),
            'reasoning_effort': gw.get('auxiliary_reasoning_effort'),
        }

    def get_external_busy_policy(self) -> str:
        val = str(self._load_doc()['gateway_settings'].get('external_busy_policy', DEFAULT_EXTERNAL_BUSY_POLICY)).strip().lower()
        return val if val in VALID_EXTERNAL_BUSY_POLICIES else DEFAULT_EXTERNAL_BUSY_POLICY

    def set_external_busy_policy(self, policy: str) -> str:
        norm = str(policy or '').strip().lower()
        need(norm in VALID_EXTERNAL_BUSY_POLICIES, f'INVALID_EXTERNAL_BUSY_POLICY:{norm}')
        doc = self._load_doc()
        doc['gateway_settings']['external_busy_policy'] = norm
        self._write_locked(doc)
        return norm

    def _write_locked(self, doc: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lfd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fchmod(lfd, 0o600)
            fcntl.flock(lfd, fcntl.LOCK_EX)
            payload = json.dumps(doc, indent=2, sort_keys=True).encode('utf-8') + b'\n'
            tmp = self.path.parent / f'.{self.path.name}.{os.getpid()}.tmp'
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, payload)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
            dfd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            try:
                fcntl.flock(lfd, fcntl.LOCK_UN)
            finally:
                os.close(lfd)

    def set_residency_mode(self, mode: str) -> str:
        need(isinstance(mode, str) and mode in VALID_RESIDENCY_MODES, f'INVALID_RESIDENCY_MODE:{mode}')
        doc = self._load_doc()
        doc['gateway_settings']['residency_mode'] = mode
        self._write_locked(doc)
        return mode

    def set_npu_limits(
        self,
        *,
        chat_limit_percent: float | None = None,
        image_limit_percent: float | None = None,
    ) -> dict[str, float]:
        doc = self._load_doc()
        if chat_limit_percent is not None:
            doc['gateway_settings']['npu_chat_limit_percent'] = _validate_npu_limit(
                chat_limit_percent,
                code='INVALID_NPU_CHAT_LIMIT',
            )
        if image_limit_percent is not None:
            doc['gateway_settings']['npu_image_limit_percent'] = _validate_npu_limit(
                image_limit_percent,
                code='INVALID_NPU_IMAGE_LIMIT',
            )
        self._write_locked(doc)
        return {
            'chat_limit_percent': float(doc['gateway_settings']['npu_chat_limit_percent']),
            'image_limit_percent': float(doc['gateway_settings']['npu_image_limit_percent']),
        }

    def reset_npu_limits(self) -> dict[str, float]:
        return self.set_npu_limits(
            chat_limit_percent=DEFAULT_NPU_CHAT_LIMIT_PERCENT,
            image_limit_percent=DEFAULT_NPU_IMAGE_LIMIT_PERCENT,
        )

    def set_timeouts(
        self,
        *,
        image_generation_timeout_seconds: int | float | None = None,
        hermes_tool_timeout_seconds: int | float | None = None,
    ) -> dict[str, int]:
        doc = self._load_doc()
        gw = doc['gateway_settings']
        new_img = (
            _validate_timeout_seconds(
                image_generation_timeout_seconds,
                min_s=MIN_IMAGE_TIMEOUT_SECONDS,
                max_s=MAX_TIMEOUT_SECONDS,
                code='INVALID_IMAGE_TIMEOUT',
            )
            if image_generation_timeout_seconds is not None
            else int(gw['image_generation_timeout_seconds'])
        )
        new_tool = (
            _validate_timeout_seconds(
                hermes_tool_timeout_seconds,
                min_s=MIN_HERMES_TOOL_TIMEOUT_SECONDS,
                max_s=MAX_TIMEOUT_SECONDS,
                code='INVALID_TOOL_TIMEOUT',
            )
            if hermes_tool_timeout_seconds is not None
            else int(gw['hermes_tool_timeout_seconds'])
        )
        if hermes_tool_timeout_seconds is None and new_tool < new_img:
            new_tool = min(MAX_TIMEOUT_SECONDS, new_img + 180)
        need(
            new_tool >= new_img,
            f'INVALID_TIMEOUTS:hermes_tool_timeout_seconds ({new_tool}s) must be >= image_generation_timeout_seconds ({new_img}s)',
        )
        gw['image_generation_timeout_seconds'] = new_img
        gw['hermes_tool_timeout_seconds'] = new_tool
        self._write_locked(doc)
        return {
            'image_generation_timeout_seconds': new_img,
            'hermes_tool_timeout_seconds': new_tool,
        }

    def reset_timeouts(self) -> dict[str, int]:
        return self.set_timeouts(
            image_generation_timeout_seconds=DEFAULT_IMAGE_TIMEOUT_SECONDS,
            hermes_tool_timeout_seconds=DEFAULT_HERMES_TOOL_TIMEOUT_SECONDS,
        )

    def set_profile(
        self,
        model_id: str,
        entry: dict[str, Any],
        *,
        registry: DynamicRegistry | None = None,
    ) -> dict[str, Any]:
        cleaned = validate_profile_entry(model_id, entry, registry=registry)
        doc = self._load_doc()
        doc['models'][model_id] = cleaned
        self._write_locked(doc)
        return cleaned

    def delete_profile(self, model_id: str) -> bool:
        doc = self._load_doc()
        if model_id not in doc['models']:
            return False
        del doc['models'][model_id]
        self._write_locked(doc)
        return True
