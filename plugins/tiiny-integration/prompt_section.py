"""Dynamic Tiiny Pocket Lab system prompt section for Hermes Agent (v1.3.0).

Injects a compact, 100% live summary of currently installed Tiiny models, NPU headroom,
Thinking modes, active residency mode, delegation guidance, and Docker sandbox usage.
Zero hardcoded model IDs: automatically adapts whenever models are added or deleted.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from typing import Any

from .service import get_tiiny_status, list_tiiny_models

_PROMPT_CACHE: dict[str, Any] = {'at': 0.0, 'text': ''}
_PROMPT_TTL_S = 30.0


def is_docker_sandbox_ready() -> bool:
    """Live runtime check for whether Docker daemon is installed and accessible to Hermes."""
    if not shutil.which('docker'):
        return False
    try:
        proc = subprocess.run(
            ['docker', 'info'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.5,
        )
        return proc.returncode == 0
    except Exception:
        return False


_LEVEL_ORDER = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')


def _format_thinking_tag(m: dict[str, Any]) -> str:
    modes = [str(x) for x in (m.get('thinking_modes') or [])]
    supported = [str(x).lower() for x in (m.get('supported') or [])]
    can_off = 'off' in modes
    can_on = 'on' in modes
    raw_levels = [t[6:] for t in modes if t.startswith('level:')]
    levels = [lv for lv in _LEVEL_ORDER if lv in raw_levels] + [lv for lv in sorted(raw_levels) if lv not in _LEVEL_ORDER]
    if levels:
        parts = (['off'] if can_off else []) + levels
        return 'think:' + '|'.join(parts)
    if can_off and can_on:
        return 'think:off|on'
    if can_on or ('reasoning' in supported and not can_off):
        return 'think:always'
    return 'think:none'


def _infer_role_hint(model_id: str, npu: float | None, routes: list[str], resident: bool) -> str:
    low = model_id.lower()
    tags: list[str] = []
    if resident:
        tags.append('resident')
    if 'image_generate' in routes:
        return 'image_gen'
    if 'prompt_enhance' in routes:
        return 'prompt_enhancer'
    if 'coder' in low:
        tags.append('coding')
    elif 'flint' in low:
        tags.append('deep_coding/reasoning')
    elif 'qwen4' in low:
        tags.append('general/uncensored')
    elif '9b' in low or (npu is not None and npu <= 30.0):
        tags.append('fast/lightweight')
    elif '35b' in low or '27b' in low:
        tags.append('general/coding')
    else:
        tags.append('chat')
    return ','.join(tags)


def build_tiiny_prompt_section(
    *,
    status_fn: Any = None,
    models_fn: Any = None,
    docker_ready: bool | None = None,
    max_chars: int = 3100,
) -> str:
    """Build compact live Markdown summary strictly <= 3100 chars (Hermes core hard cap is 3200)."""
    try:
        st = (status_fn or get_tiiny_status)()
        ml = (models_fn or list_tiiny_models)()
    except Exception:
        return (
            '## Tiiny Pocket Lab (Local NPU)\n'
            '- Local Gateway: unreachable right now; call `tiiny_status` before dispatching Tiiny tasks.'
        )

    if not isinstance(st, dict) or not st.get('ok'):
        return (
            '## Tiiny Pocket Lab (Local NPU)\n'
            '- Local Gateway: currently offline or unhealthy; call `tiiny_status` to check availability.'
        )

    gw = st.get('gateway_health') or {}
    res_mode = st.get('residency_mode', 'multi_fit')
    alloc = gw.get('resident_allocated_percent', 0)
    limit = gw.get('npu_limit_percent', 95)
    headroom = gw.get('available_headroom_percent', 0)
    resident = ', '.join(st.get('resident_models') or []) or 'none'

    lines: list[str] = [
        '## Tiiny Pocket Lab (Live Local NPU Inventory)',
        f'- Gateway v{gw.get("version", "?")}: NPU {alloc}%/{limit}% (headroom {headroom}%), resident: `{resident}`, mode: `{res_mode}`.',
    ]

    all_models = (ml.get('models') or []) if isinstance(ml, dict) else []
    chat_models = [m for m in all_models if 'text' in (m.get('routes') or [])]
    img_models = [m for m in all_models if 'image_generate' in (m.get('routes') or [])]
    pe_models = [m for m in all_models if 'prompt_enhance' in (m.get('routes') or [])]
    other_models = [
        m for m in all_models
        if not any(r in (m.get('routes') or []) for r in ('text', 'image_generate', 'prompt_enhance'))
    ]

    aux_info = st.get('auxiliary') if isinstance(st.get('auxiliary'), dict) else {}
    reserved_aux = str(aux_info.get('model') or '') if aux_info.get('effective_active') else ''

    if chat_models:
        lines.append('- Chat models (`tiiny_model_info` for details; `think:*` = controllable `reasoning_effort`):')
        for m in chat_models:
            mid = m.get('model_id', '')
            npu = m.get('npu_usage')
            npu_s = f'{int(npu)}%' if isinstance(npu, (int, float)) else '?'
            ctx = m.get('declared_input_limit')
            ctx_s = f'{round(ctx / 1024)}K' if isinstance(ctx, int) and ctx > 0 else '?'
            hint = _infer_role_hint(mid, npu, m.get('routes') or [], bool(m.get('resident')))
            th_tag = _format_thinking_tag(m)
            aux_tag = ' [aux]' if (reserved_aux and mid == reserved_aux) else ''
            prof = ' [prof]' if m.get('profile') else ''
            lines.append(f'  * `{mid}` ({npu_s},{ctx_s}; {hint}; {th_tag}){aux_tag}{prof}')

    if img_models:
        img_str = ', '.join(
            f'`{m["model_id"]}` ({int(m["npu_usage"])}%)' if isinstance(m.get('npu_usage'), (int, float)) else f'`{m["model_id"]}`'
            for m in img_models
        )
        lines.append(f'- Image models (`tiiny_image_generate`): {img_str}.')
    if pe_models:
        pe_str = ', '.join(f'`{m["model_id"]}`' for m in pe_models)
        lines.append(f'- Prompt enhancers (`enhance=auto|true`): {pe_str}.')
    if other_models:
        oth_str = ', '.join(f'`{m["model_id"]}`' for m in other_models[:6])
        more = f' (+{len(other_models) - 6} more)' if len(other_models) > 6 else ''
        lines.append(f'- Other specialized (`tiiny_model_info`): {oth_str}{more}.')

    sandbox_ok = is_docker_sandbox_ready() if docker_ready is None else bool(docker_ready)
    sandbox_rule = (
        '  3. Code Sandbox: Isolated Docker sandbox is AVAILABLE. For untrusted/generated code tests, run inside '
        '`docker run --rm --network none -u $(id -u):$(id -g) -e PYTHONDONTWRITEBYTECODE=1 -v <dir>:/work -w /work python:3.12-slim ...` '
        '(ALWAYS pass `--rm`, `-u $(id -u):$(id -g)`, and `-e PYTHONDONTWRITEBYTECODE=1` so container files stay user-owned and never need `sudo` to clean up).'
        if sandbox_ok
        else '  3. Code Sandbox: Docker sandbox is NOT installed or accessible on this host. Do NOT assume or claim Docker container sandboxing is available; confirm before running untrusted scripts locally.'
    )

    rules_block = '\n'.join([
        '- Orchestration & Safety Rules:',
        '  1. Respect explicit user model/Thinking choices; if unspecified, pick best installed fit via `tiiny_models`/`tiiny_model_info`.',
        '  2. Single-NPU Synchronous Delegation (`tiiny_delegate`): Tiiny executes one model at a time (no parallel subagents). Handle routine work yourself, but evaluate your own limits and call `tiiny_delegate` proactively when: (a) stuck on a bug/error after 2 attempts -> `role="coding"`, (b) finishing non-trivial code/architecture and needing an independent review/audit -> `role="reviewer"` or `role="deep_coding"`, (c) needing a second opinion -> `role="general"`. You may also pick a specific `model` and `reasoning_effort` (`"none"` for fast no-thinking replies where `think:off` is listed, or `"low"`/`"high"`/`"xhigh"` per `think:*`). Pass relevant `files` and error logs in `context`; `tiiny_delegate` blocks until done, forbids self-delegation, and never touches `[aux]`.',
        sandbox_rule,
        '  4. For images, prefer `tiiny_image_generate` (supports model & `PE-T2I`/`PE-I2I` choice) and ALWAYS include the returned `MEDIA:<path>` on its own standalone line in your final reply so chat renders the image inline.',
        '  5. KV-Cache Hygiene: For multi-line debug/test scripts, prefer writing a temporary file in `/tmp/` with `write_file` and running it (`node /tmp/...`, `python3 /tmp/...`) rather than inline `node -e` / `python3 -c` to avoid unnecessary approval round-trips and keep NPU KV-cache warm.',
    ])

    inventory_block = '\n'.join(lines)
    full_text = inventory_block + '\n' + rules_block
    if len(full_text) <= max_chars:
        return full_text

    # Never exceed Hermes core's 3200-char limit and never truncate Rules 1-4
    suffix = '\n  ... (call `tiiny_models` for full list)'
    budget_inv = max(180, max_chars - len(rules_block) - len(suffix) - 2)
    trimmed_inv = inventory_block[:budget_inv].rstrip() + suffix
    return (trimmed_inv + '\n' + rules_block)[:max_chars]


def render_tiiny_prompt_section(_context: Any = None) -> str:
    """Cached callback passed to `ctx.register_system_prompt_section`."""
    now = time.monotonic()
    if _PROMPT_CACHE['text'] and (now - _PROMPT_CACHE['at']) <= _PROMPT_TTL_S:
        return str(_PROMPT_CACHE['text'])
    text = build_tiiny_prompt_section()
    _PROMPT_CACHE['text'] = text
    _PROMPT_CACHE['at'] = now
    return text
