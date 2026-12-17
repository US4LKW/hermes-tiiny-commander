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
    max_chars: int = 2400,
) -> str:
    """Build live dynamic Markdown summary for Hermes's system prompt (never raises)."""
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
        f'- Gateway v{gw.get("version", "?")} ({gw.get("phase", "idle")}): NPU {alloc}%/{limit}% (headroom {headroom}%), resident: `{resident}`, mode: `{res_mode}`.',
    ]

    all_models = (ml.get('models') or []) if isinstance(ml, dict) else []
    chat_models = [m for m in all_models if 'text' in (m.get('routes') or [])]
    img_models = [m for m in all_models if 'image_generate' in (m.get('routes') or [])]
    pe_models = [m for m in all_models if 'prompt_enhance' in (m.get('routes') or [])]

    if chat_models:
        lines.append('- Installed chat models (dynamic; never assume unlisted models exist):')
        for m in chat_models:
            mid = m.get('model_id', '')
            npu = m.get('npu_usage')
            npu_s = f'{int(npu)}%' if isinstance(npu, (int, float)) else '?'
            ctx = m.get('declared_input_limit')
            ctx_s = f'{round(ctx / 1024)}K' if isinstance(ctx, int) and ctx > 0 else '?'
            th = ','.join(m.get('thinking_modes') or []) or 'default'
            hint = _infer_role_hint(mid, npu, m.get('routes') or [], bool(m.get('resident')))
            prof = ' [custom-profile]' if m.get('profile') else ''
            lines.append(f'  * `{mid}` ({npu_s} NPU, {ctx_s}, thinking: {th}; {hint}){prof}')

    if img_models:
        img_str = ', '.join(f'`{m["model_id"]}` ({int(m["npu_usage"])}%)' if isinstance(m.get('npu_usage'), (int, float)) else f'`{m["model_id"]}`' for m in img_models)
        lines.append(f'- Installed image models (`image_generate`, provider `tiiny`): {img_str}.')
    if pe_models:
        pe_str = ', '.join(f'`{m["model_id"]}`' for m in pe_models)
        lines.append(f'- Installed prompt enhancers: {pe_str}.')

    sandbox_ok = is_docker_sandbox_ready() if docker_ready is None else bool(docker_ready)
    sandbox_rule = (
        '  3. Code Sandbox: Isolated Docker sandbox is AVAILABLE (`docker` daemon accessible). '
        'For programming, tests, and code execution, use the isolated Docker sandbox (`terminal` tool) '
        'and verify tests independently before claiming success.'
        if sandbox_ok
        else '  3. Code Sandbox: Docker sandbox is NOT installed or not accessible on this host. '
        'Do NOT assume or claim Docker container sandboxing is available; use standard local tools only '
        'and confirm with the user before executing untrusted scripts.'
    )

    lines.extend([
        '- Orchestration & Safety Rules:',
        '  1. Respect the user\'s explicit model/Thinking choice; never silently substitute it.',
        '  2. Single NPU hardware: serialize heavy delegations (`delegate_task` roles: `fast`, `general`, `coding`, `deep_coding`) — avoid launching multiple heavy models simultaneously. If a task stalls on one model, delegate/escalate cleanly to a stronger specialist and return verified results.',
        sandbox_rule,
        '  4. Use `tiiny_status` / `tiiny_models` for live refresh, `tiiny_profile` for per-model sampling/Thinking defaults, and `tiiny_sync_models` if models were added/removed on Tiiny.',
    ])

    text = '\n'.join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 20].rstrip() + '\n... (truncated)'
    return text


def render_tiiny_prompt_section(_context: Any = None) -> str:
    """Cached callback passed to `ctx.register_system_prompt_section`."""
    now = time.monotonic()
    if _PROMPT_CACHE['text'] and (now - _PROMPT_CACHE['at']) <= _PROMPT_TTL_S:
        return str(_PROMPT_CACHE['text'])
    text = build_tiiny_prompt_section()
    _PROMPT_CACHE['text'] = text
    _PROMPT_CACHE['at'] = now
    return text
