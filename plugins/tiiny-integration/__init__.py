"""Unified zero-core-patch Tiiny Pocket Lab plugin for Hermes Agent v1.0.4+.

Uses exclusively official public PluginContext APIs:
  - ctx.register_tool(...)
  - ctx.register_hook("transform_api_error_classification", ...)
  - ctx.register_command("tiiny", ...)
  - ctx.register_cli_command("tiiny", ...)
Plus native Dashboard extension in `dashboard/` (mounted automatically by Hermes Dashboard).

Zero imports of private Hermes internals and zero core file patches (A15/G11).
"""
from __future__ import annotations

import json
from typing import Any

from .core.native_error_adapter import transform_api_error_classification
from .llm_middleware import apply_tiiny_profile_middleware
from .prompt_section import render_tiiny_prompt_section
from .service import (
    delegate_tiiny_task,
    format_slash_output,
    generate_tiiny_image,
    get_tiiny_status,
    inspect_tiiny_model,
    list_tiiny_models,
    manage_auxiliary_model,
    manage_default_model,
    manage_npu_limits,
    manage_residency_mode,
    manage_tiiny_profile,
    manage_timeouts,
    sync_tiiny_capabilities_only,
    sync_tiiny_models,
)

_STATUS_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_status',
    'description': (
        'Check live Tiiny Pocket Lab Gateway health, NPU headroom, resident models, '
        'v4 receipt contract status, saved model profiles count, and dry-run config.yaml audit.'
    ),
    'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
}

_MODELS_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_models',
    'description': (
        'List currently installed models on Tiiny Pocket Lab with live residency, NPU usage %, '
        'modalities, declared context limits, supported Thinking modes, saved profiles, and presets.'
    ),
    'parameters': {
        'type': 'object',
        'properties': {
            'modality': {
                'type': 'string',
                'description': 'Optional filter: text, tool_use, image_generate, or prompt_enhance.',
            },
            'only_resident': {
                'type': 'boolean',
                'description': 'If true, return only models currently loaded on the NPU.',
                'default': False,
            },
        },
        'additionalProperties': False,
    },
}

_SYNC_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_sync_models',
    'description': (
        'Audit Hermes config.yaml (model.default and advanced-delegation model_map) against '
        'live Tiiny inventory across two consecutive reads. With apply=false (default), previews '
        'changes without writing; with apply=true, heals confirmed-deleted models under '
        'config.yaml.lock with a 0600 backup.'
    ),
    'parameters': {
        'type': 'object',
        'properties': {
            'apply': {
                'type': 'boolean',
                'description': 'Set true to atomically apply confirmed dead-model replacements.',
                'default': False,
            },
        },
        'additionalProperties': False,
    },
}

_PROFILE_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_profile',
    'description': (
        'Inspect, set, apply recommended preset, or reset per-model default parameters for CHAT/TEXT models '
        '(temperature, top_p, top_k, presence_penalty, repetition_penalty, default_thinking) '
        'stored in ~/.hermes/tiiny-model-profiles.json and validated against live /catalog. '
        'Not used for image generation models.'
    ),
    'parameters': {
        'type': 'object',
        'properties': {
            'action': {'type': 'string', 'enum': ['show', 'set', 'preset', 'reset']},
            'model_id': {'type': 'string', 'description': 'Exact installed Tiiny model ID.'},
            'settings': {
                'type': 'object',
                'description': 'Optional profile settings dict for action=set.',
            },
        },
        'required': ['action'],
        'additionalProperties': False,
    },
}

_MODEL_INFO_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_model_info',
    'description': (
        'Inspect the full official Tiiny Model Store description, capabilities, supported tasks, '
        'parameter count, NPU usage, load time, context window, Thinking modes, structured '
        'image_parameters (sizes, steps, guidance policy, negative_prompt, max references) for '
        'image models, and usage instructions for ANY installed model on Tiiny Pocket Lab.'
    ),
    'parameters': {
        'type': 'object',
        'properties': {
            'model_id': {
                'type': 'string',
                'description': 'Exact or partial model ID from `tiiny_models`.',
            },
        },
        'required': ['model_id'],
        'additionalProperties': False,
    },
}

_IMAGE_GEN_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_image_generate',
    'description': (
        'Generate or edit an image locally on Tiiny Pocket Lab with full dynamic control over '
        'which installed image model to use (`model`), whether to expand the prompt with an '
        'installed prompt enhancer (`enhance`: auto/true/false, `enhancer_model`), single or '
        'multi-reference image editing (`image_url`, `reference_image_urls`), resolution/size, '
        'steps, guidance_scale, and seed. Call `tiiny_model_info` first if unsure which installed '
        'image model best fits the task. ALWAYS include the returned `MEDIA:<path>` tag on its '
        'own standalone line in your final reply so the image renders inline in chat.'
    ),
    'parameters': {
        'type': 'object',
        'properties': {
            'prompt': {'type': 'string', 'description': 'Image generation or editing prompt.'},
            'model': {
                'type': 'string',
                'description': 'Exact installed image model ID from `tiiny_models`, or "auto" to select dynamically.',
                'default': 'auto',
            },
            'enhance': {
                'type': 'string',
                'enum': ['auto', 'true', 'false'],
                'description': (
                    'Prompt-enhancer (PE-T2I / PE-I2I) mode: "true" forces expansion into a rich multi-sentence scene '
                    '(great for short ideas, detailed scenes, or edits); "false" keeps your exact prompt as-is '
                    '(ideal for minimalist logos or strict layouts); "auto" (default) runs PE only for short (<120 chars) '
                    'or non-English prompts and skips PE when you already pass a detailed English prompt.'
                ),
                'default': 'auto',
            },
            'enhancer_model': {
                'type': 'string',
                'description': 'Optional explicit prompt enhancer model ID (e.g. Qwen/Qwen-Image-2.1-PE-T2I or PE-I2I).',
            },
            'aspect_ratio': {
                'type': 'string',
                'enum': ['square', 'landscape', 'portrait'],
                'default': 'square',
            },
            'resolution': {
                'type': 'string',
                'enum': ['FAST', '1K', '2K'],
                'description': 'FAST (512x512, ~30s), 1K (1024x1024, recommended default ~60-120s), or 2K (1536x1536, slower ~90-400s on NPU).',
                'default': '1K',
            },
            'size': {'type': 'string', 'description': 'Optional explicit WxH size (e.g. "1024x1024", "1536x864", multiples of 32).'},
            'steps': {'type': 'integer', 'description': 'Optional inference step count (auto-picked per model if omitted; see tiiny_model_info image_parameters).'},
            'guidance_scale': {
                'type': 'number',
                'description': 'Optional guidance scale override. Omit by default so TiinyOS uses each model\'s native setting (flux-3 rejects guidance_scale != 1).',
            },
            'negative_prompt': {'type': 'string', 'description': 'Optional negative prompt (unsupported and ignored on flux-3).'},
            'seed': {'type': 'integer', 'description': 'Optional fixed integer seed for reproducibility.'},
            'image_url': {'type': 'string', 'description': 'Optional source image URL, data URI, or local file path for editing.'},
            'reference_image_urls': {
                'type': 'array',
                'items': {'type': 'string'},
                'description': 'Optional list of reference image paths/URLs (up to 10 for multi-reference models like flux-3).',
            },
        },
        'required': ['prompt'],
        'additionalProperties': False,
    },
}

_DELEGATE_SCHEMA: dict[str, Any] = {
    'name': 'tiiny_delegate',
    'description': (
        'Synchronously consult or delegate a focused task to another installed specialist model on Tiiny Pocket Lab '
        '(single-NPU safe: blocks until the specialist finishes so models never collide or thrash). '
        'Use proactively when stuck on a stubborn bug/error after 2 attempts (role="coding"), when finishing '
        'non-trivial code/architecture and needing an independent review/audit (role="reviewer" or "deep_coding"), '
        'or when a second opinion improves quality (role="general"). Do NOT use for trivial steps you can handle directly. '
        'Gateway safely swaps NPU models automatically — never avoid heavy coding specialists (e.g. 94% NPU) out of eviction fear. '
        'Automatically forbids self-delegation and never uses the reserved Auxiliary background service model.'
    ),
    'parameters': {
        'type': 'object',
        'properties': {
            'task': {
                'type': 'string',
                'description': 'Clear, self-contained task, bug report, or review request for the specialist model.',
            },
            'role': {
                'type': 'string',
                'enum': ['coding', 'deep_coding', 'reviewer', 'general', 'uncensored'],
                'description': (
                    'Specialist role (used when model="auto"): '
                    '"coding" = heavy code/bugfix specialist; '
                    '"deep_coding" = deep reasoning & architecture audit; '
                    '"reviewer" = fast independent code/solution review; '
                    '"general" = balanced second opinion; '
                    '"uncensored" = unrestricted analysis.'
                ),
                'default': 'reviewer',
            },
            'model': {
                'type': 'string',
                'description': 'Optional explicit installed Tiiny chat model ID from `tiiny_models`, or "auto" (default).',
                'default': 'auto',
            },
            'context': {
                'type': 'string',
                'description': 'Optional background, error messages, stack traces, constraints, or approaches already tried.',
            },
            'files': {
                'type': 'array',
                'items': {'type': 'string'},
                'description': 'Optional list of local project file paths to read and attach for the specialist to inspect directly.',
            },
            'working_dir': {
                'type': 'string',
                'description': 'Optional project root directory when Specialist Tools are enabled (auto-inferred from `files` if omitted).',
            },
            'reasoning_effort': {
                'type': 'string',
                'enum': ['auto', 'none', 'low', 'medium', 'high', 'xhigh'],
                'description': 'Optional Thinking level override (auto-normalized to target model capabilities).',
            },
        },
        'required': ['task'],
        'additionalProperties': False,
    },
}


def _tool_status(args: dict[str, Any], **kwargs: Any) -> str:
    return json.dumps(get_tiiny_status(), ensure_ascii=False, sort_keys=True)


def _tool_models(args: dict[str, Any], **kwargs: Any) -> str:
    modality = args.get('modality') if isinstance(args, dict) else None
    only_res = bool(args.get('only_resident', False)) if isinstance(args, dict) else False
    return json.dumps(list_tiiny_models(modality=modality, only_resident=only_res), ensure_ascii=False, sort_keys=True)


def _tool_sync(args: dict[str, Any], **kwargs: Any) -> str:
    apply_flag = bool(args.get('apply', False)) if isinstance(args, dict) else False
    return json.dumps(sync_tiiny_models(apply=apply_flag), ensure_ascii=False, sort_keys=True)


def _tool_profile(args: dict[str, Any], **kwargs: Any) -> str:
    d = args if isinstance(args, dict) else {}
    return json.dumps(
        manage_tiiny_profile(
            action=str(d.get('action') or 'show'),
            model_id=d.get('model_id'),
            settings=d.get('settings') if isinstance(d.get('settings'), dict) else None,
        ),
        ensure_ascii=False,
        sort_keys=True,
    )


def _tool_model_info(args: dict[str, Any], **kwargs: Any) -> str:
    d = args if isinstance(args, dict) else {}
    return json.dumps(inspect_tiiny_model(str(d.get('model_id') or '')), ensure_ascii=False, sort_keys=True)


def _tool_image_generate(args: dict[str, Any], **kwargs: Any) -> str:
    d = args if isinstance(args, dict) else {}
    return json.dumps(
        generate_tiiny_image(
            prompt=str(d.get('prompt') or ''),
            model=str(d.get('model') or 'auto'),
            enhance=d.get('enhance', 'auto'),
            enhancer_model=d.get('enhancer_model'),
            aspect_ratio=str(d.get('aspect_ratio') or 'square'),
            size=d.get('size'),
            resolution=str(d.get('resolution') or '1K'),
            steps=d.get('steps'),
            guidance_scale=d.get('guidance_scale'),
            negative_prompt=d.get('negative_prompt'),
            seed=d.get('seed'),
            image_url=d.get('image_url'),
            reference_image_urls=d.get('reference_image_urls'),
        ),
        ensure_ascii=False,
        sort_keys=True,
    )


def _tool_delegate(args: dict[str, Any], **kwargs: Any) -> str:
    d = args if isinstance(args, dict) else {}
    parent = kwargs.get('parent_agent')
    caller_model = getattr(parent, 'model', None) if parent is not None else None
    return json.dumps(
        delegate_tiiny_task(
            task=str(d.get('task') or ''),
            role=str(d.get('role') or 'reviewer'),
            model=str(d.get('model') or 'auto'),
            context=str(d.get('context') or ''),
            files=d.get('files') if isinstance(d.get('files'), list) else None,
            working_dir=d.get('working_dir') if isinstance(d.get('working_dir'), str) else None,
            reasoning_effort=d.get('reasoning_effort'),
            max_tokens=d.get('max_tokens') if isinstance(d.get('max_tokens'), int) else None,
            caller_model=str(caller_model).strip() if isinstance(caller_model, str) and caller_model.strip() else None,
        ),
        ensure_ascii=False,
        sort_keys=True,
    )


def handle_slash_command(raw_args: str = '') -> str:
    """In-session `/tiiny [status|models|sync|profile]` handler."""
    parts = [p for p in (raw_args or '').strip().split() if p]
    sub = parts[0].lower() if parts else 'status'
    rest = parts[1:]

    if sub == 'status':
        return format_slash_output('status', get_tiiny_status())
    if sub == 'models':
        only_res = '--resident' in rest
        modality = next((p for p in rest if not p.startswith('-')), None)
        return format_slash_output('models', list_tiiny_models(modality=modality, only_resident=only_res))
    if sub == 'sync':
        if '--capabilities-only' in rest:
            return format_slash_output('sync', sync_tiiny_capabilities_only())
        apply_flag = '--apply' in rest
        return format_slash_output('sync', sync_tiiny_models(apply=apply_flag))
    if sub == 'profile':
        act = rest[0].lower() if rest else 'show'
        model_id = rest[1] if len(rest) >= 2 else None
        if act in ('show', 'preset', 'reset'):
            return format_slash_output('profile', manage_tiiny_profile(action=act, model_id=model_id))
        return 'Usage: /tiiny profile [show [model_id] | preset <model_id> | reset <model_id>]'
    if sub == 'info':
        target_mid = rest[0] if rest else ''
        return format_slash_output('info', inspect_tiiny_model(target_mid))
    if sub == 'mode':
        new_mode = rest[0].lower() if rest else None
        return format_slash_output('mode', manage_residency_mode(mode=new_mode))
    if sub == 'limits':
        if not rest:
            return format_slash_output('limits', manage_npu_limits())
        if rest[0].lower() == 'reset':
            return format_slash_output('limits', manage_npu_limits(reset=True))
        try:
            chat_val = float(rest[0].rstrip('%'))
            img_val = float(rest[1].rstrip('%')) if len(rest) >= 2 else None
        except ValueError:
            return 'Usage: /tiiny limits [<chat_percent> [image_percent] | reset]  (e.g. /tiiny limits 90 80)'
        return format_slash_output('limits', manage_npu_limits(chat_limit_percent=chat_val, image_limit_percent=img_val))
    if sub == 'timeouts':
        if not rest:
            return format_slash_output('timeouts', manage_timeouts())
        if rest[0].lower() == 'reset':
            return format_slash_output('timeouts', manage_timeouts(reset=True))
        try:
            img_s = int(float(rest[0].rstrip('sS')))
            tool_s = int(float(rest[1].rstrip('sS'))) if len(rest) >= 2 else None
        except ValueError:
            return 'Usage: /tiiny timeouts [<image_sec> [tool_sec] | reset]  (e.g. /tiiny timeouts 1500 1800)'
        return format_slash_output('timeouts', manage_timeouts(image_generation_timeout_seconds=img_s, hermes_tool_timeout_seconds=tool_s))
    if sub == 'default':
        if not rest:
            return format_slash_output('default', manage_default_model())
        if rest[0].lower() == 'remember':
            if len(rest) < 2 or rest[1].lower() not in ('on', 'off', 'true', 'false'):
                return 'Usage: /tiiny default remember <on|off>'
            flag = rest[1].lower() in ('on', 'true')
            return format_slash_output('default', manage_default_model(remember_last_chat_model=flag))
        return format_slash_output('default', manage_default_model(model_id=rest[0]))
    if sub == 'auxiliary':
        if not rest:
            return format_slash_output('auxiliary', manage_auxiliary_model())
        tok = rest[0].lower()
        if tok in ('on', 'enable', 'true'):
            return format_slash_output('auxiliary', manage_auxiliary_model(enabled=True))
        if tok in ('off', 'disable', 'false'):
            return format_slash_output('auxiliary', manage_auxiliary_model(enabled=False))
        if tok == 'keep' and len(rest) >= 2 and rest[1].lower() in ('on', 'off', 'true', 'false'):
            return format_slash_output('auxiliary', manage_auxiliary_model(keep_resident=rest[1].lower() in ('on', 'true')))
        return format_slash_output('auxiliary', manage_auxiliary_model(model_id=rest[0], enabled=True))
    return 'Usage: /tiiny [status | models [modality] [--resident] | info <model_id> | default [model_id | remember on|off] | auxiliary [model_id | on|off | keep on|off] | sync [--apply] | mode [multi_fit|single_model] | limits [chat% [image%] | reset] | timeouts [image_s [tool_s] | reset] | profile [show|preset|reset]]'


def _setup_cli(parser: Any) -> None:
    parser.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')
    sub = parser.add_subparsers(dest='tiiny_action')

    st_p = sub.add_parser('status', help='Show live Tiiny Gateway health, NPU headroom, and config sync status')
    st_p.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    mp = sub.add_parser('models', help='List live installed Tiiny models')
    mp.add_argument('--modality', default=None, help='Filter by route (text, tool_use, image_generate, prompt_enhance)')
    mp.add_argument('--resident', action='store_true', help='Show only currently loaded NPU models')
    mp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    sp = sub.add_parser('sync', help='Audit or heal confirmed-deleted Tiiny models in config.yaml')
    sp.add_argument('--apply', action='store_true', help='Apply replacements under config.yaml.lock with backup')
    sp.add_argument('--capabilities-only', action='store_true', dest='capabilities_only', help='Sync per-model Thinking/Effort/Vision/Context capabilities only without touching model.default or delegation')
    sp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    pp = sub.add_parser('profile', help='Manage per-model default parameters in tiiny-model-profiles.json')
    pp.add_argument('profile_action', choices=['show', 'set', 'preset', 'reset'], default='show', nargs='?')
    pp.add_argument('model_id', nargs='?', default=None)
    pp.add_argument('--temperature', type=float, default=None)
    pp.add_argument('--top-p', type=float, default=None)
    pp.add_argument('--min-p', type=float, default=None)
    pp.add_argument('--top-k', type=int, default=None)
    pp.add_argument('--presence-penalty', type=float, default=None)
    pp.add_argument('--frequency-penalty', type=float, default=None)
    pp.add_argument('--repetition-penalty', type=float, default=None)
    pp.add_argument('--max-tokens', type=int, default=None)
    pp.add_argument('--seed', type=int, default=None)
    pp.add_argument('--thinking', default=None, dest='default_thinking')
    pp.add_argument('--notes', default=None)
    pp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    ip = sub.add_parser('info', help='Inspect full Model Store description and capabilities of any installed Tiiny model')
    ip.add_argument('model_id', help='Exact or partial model ID')
    ip.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    rmp = sub.add_parser('mode', help='Show or switch NPU residency mode (multi_fit vs single_model)')
    rmp.add_argument('residency_mode', choices=['multi_fit', 'single_model'], nargs='?', default=None)
    rmp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    lp = sub.add_parser('limits', help='Show, update, or reset live NPU memory limits (applied immediately, no restart)')
    lp.add_argument('--chat', type=float, default=None, dest='chat_limit_percent', help='Chat NPU limit percent (50-100, default 95)')
    lp.add_argument('--image', type=float, default=None, dest='image_limit_percent', help='Image NPU limit percent (50-100, default 85)')
    lp.add_argument('--reset', action='store_true', help='Reset NPU limits to defaults (95 chat / 85 image percent)')
    lp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    tp = sub.add_parser('timeouts', help='Show, update, or reset live image-generation and Hermes tool timeouts (applied immediately, no restart)')
    tp.add_argument('--image', type=int, default=None, dest='image_generation_timeout_seconds', help='Image generation timeout in seconds (120-3600, default 1500)')
    tp.add_argument('--tool', type=int, default=None, dest='hermes_tool_timeout_seconds', help='Hermes tool call timeout in seconds (180-3600, default 1800)')
    tp.add_argument('--reset', action='store_true', help='Reset timeouts to defaults (1500s image / 1800s tool)')
    tp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    dp = sub.add_parser('default', help='Show or set default chat model, default reasoning effort, and auto-remember preferences')
    dp.add_argument('default_model_id', nargs='?', default=None, help='Installed Tiiny chat model ID to set as default')
    dp.add_argument('--remember', choices=['on', 'off'], default=None, dest='remember_mode', help='Auto-remember last switched chat model in primary chats (on or off)')
    dp.add_argument('--reasoning', default=None, dest='default_reasoning_effort', help='Default reasoning effort for new chats (off/none, on, low, medium, high, xhigh)')
    dp.add_argument('--remember-reasoning', choices=['on', 'off'], default=None, dest='remember_reasoning_mode', help='Auto-remember last switched reasoning effort in primary chats (on or off)')
    dp.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')

    ap = sub.add_parser('auxiliary', help='Configure dedicated lightweight auxiliary model for Hermes service tasks (KV-cache protection)')
    ap.add_argument('aux_model_id', nargs='?', default=None, help='Installed lightweight Tiiny chat model ID for auxiliary tasks')
    ap.add_argument('--enable', action='store_true', dest='aux_enable', help='Enable dedicated auxiliary model in Multi-Model Fit mode')
    ap.add_argument('--disable', action='store_true', dest='aux_disable', help='Disable dedicated auxiliary model')
    ap.add_argument('--keep-resident', choices=['on', 'off'], default=None, dest='aux_keep_resident', help='Keep auxiliary model resident in RAM-NPU (on) or unload after each service call (off)')
    ap.add_argument('--reasoning', default=None, dest='aux_reasoning_effort', help='Reasoning effort for auxiliary model (off/none, on, low, medium, high, xhigh)')
    ap.add_argument('--json', action='store_true', dest='as_json', help='Print raw JSON output')


def _handle_cli(args: Any) -> int:
    action = getattr(args, 'tiiny_action', None) or 'status'
    as_json = bool(getattr(args, 'as_json', False))
    if action == 'models':
        payload = list_tiiny_models(
            modality=getattr(args, 'modality', None),
            only_resident=bool(getattr(args, 'resident', False)),
        )
    elif action == 'sync':
        if bool(getattr(args, 'capabilities_only', False)):
            payload = sync_tiiny_capabilities_only()
        else:
            payload = sync_tiiny_models(apply=bool(getattr(args, 'apply', False)))
    elif action == 'profile':
        settings: dict[str, Any] = {}
        for attr in (
            'temperature', 'top_p', 'min_p', 'top_k',
            'presence_penalty', 'frequency_penalty', 'repetition_penalty',
            'max_tokens', 'seed', 'default_thinking', 'notes',
        ):
            val = getattr(args, attr, None)
            if val is not None:
                settings[attr] = val
        payload = manage_tiiny_profile(
            action=getattr(args, 'profile_action', 'show') or 'show',
            model_id=getattr(args, 'model_id', None),
            settings=settings or None,
        )
    elif action == 'info':
        payload = inspect_tiiny_model(getattr(args, 'model_id', '') or '')
    elif action == 'mode':
        payload = manage_residency_mode(mode=getattr(args, 'residency_mode', None))
    elif action == 'limits':
        payload = manage_npu_limits(
            chat_limit_percent=getattr(args, 'chat_limit_percent', None),
            image_limit_percent=getattr(args, 'image_limit_percent', None),
            reset=bool(getattr(args, 'reset', False)),
        )
    elif action == 'timeouts':
        payload = manage_timeouts(
            image_generation_timeout_seconds=getattr(args, 'image_generation_timeout_seconds', None),
            hermes_tool_timeout_seconds=getattr(args, 'hermes_tool_timeout_seconds', None),
            reset=bool(getattr(args, 'reset', False)),
        )
    elif action == 'default':
        rem_raw = getattr(args, 'remember_mode', None)
        rem_flag = None if rem_raw is None else (rem_raw == 'on')
        rem_re_raw = getattr(args, 'remember_reasoning_mode', None)
        rem_re_flag = None if rem_re_raw is None else (rem_re_raw == 'on')
        payload = manage_default_model(
            model_id=getattr(args, 'default_model_id', None),
            remember_last_chat_model=rem_flag,
            reasoning_effort=getattr(args, 'default_reasoning_effort', None),
            remember_reasoning_effort=rem_re_flag,
        )
    elif action == 'auxiliary':
        en_flag: bool | None = None
        if getattr(args, 'aux_enable', False):
            en_flag = True
        elif getattr(args, 'aux_disable', False):
            en_flag = False
        keep_raw = getattr(args, 'aux_keep_resident', None)
        keep_flag = None if keep_raw is None else (keep_raw == 'on')
        payload = manage_auxiliary_model(
            enabled=en_flag,
            model_id=getattr(args, 'aux_model_id', None),
            keep_resident=keep_flag,
            reasoning_effort=getattr(args, 'aux_reasoning_effort', None),
        )
    else:
        action = 'status'
        payload = get_tiiny_status()
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(format_slash_output(action, payload))
    return 0 if payload.get('ok') else 1


def register(ctx: Any) -> None:
    """Official Hermes v1.0.4+ plugin entrypoint."""
    ctx.register_tool(
        name='tiiny_status',
        toolset='tiiny',
        schema=_STATUS_SCHEMA,
        handler=_tool_status,
        description='Live Tiiny Pocket Lab Gateway health, NPU headroom, and config sync audit.',
    )
    ctx.register_tool(
        name='tiiny_models',
        toolset='tiiny',
        schema=_MODELS_SCHEMA,
        handler=_tool_models,
        description='Live installed Tiiny models, NPU usage, context limits, Thinking modes, and profiles.',
    )
    ctx.register_tool(
        name='tiiny_sync_models',
        toolset='tiiny',
        schema=_SYNC_SCHEMA,
        handler=_tool_sync,
        description='Safe two-read dead-model audit and optional self-heal for Hermes config.yaml.',
    )
    ctx.register_tool(
        name='tiiny_profile',
        toolset='tiiny',
        schema=_PROFILE_SCHEMA,
        handler=_tool_profile,
        description='Inspect, validate, save, or reset per-model default parameters in tiiny-model-profiles.json.',
    )
    ctx.register_tool(
        name='tiiny_model_info',
        toolset='tiiny',
        schema=_MODEL_INFO_SCHEMA,
        handler=_tool_model_info,
        description='Inspect full Tiiny Model Store description, supported tasks, and usage of any installed model.',
    )
    ctx.register_tool(
        name='tiiny_image_generate',
        toolset='tiiny',
        schema=_IMAGE_GEN_SCHEMA,
        handler=_tool_image_generate,
        description='Generate or edit images locally on Tiiny with explicit model and prompt-enhancer selection.',
    )
    ctx.register_tool(
        name='tiiny_delegate',
        toolset='tiiny',
        schema=_DELEGATE_SCHEMA,
        handler=_tool_delegate,
        description='Synchronously delegate a coding fix, independent review, or second opinion to another Tiiny model.',
    )
    ctx.register_hook('transform_api_error_classification', transform_api_error_classification)
    ctx.register_middleware('llm_request', apply_tiiny_profile_middleware)
    if hasattr(ctx, 'register_system_prompt_section'):
        ctx.register_system_prompt_section(
            'tiiny_pocket_lab',
            render_tiiny_prompt_section,
            position='after_memory',
            max_chars=3200,
        )
    ctx.register_command(
        'tiiny',
        handle_slash_command,
        description='Tiiny Pocket Lab status, live models, profiles, NPU mode, and safe config sync',
        args_hint='[status|models|sync [--apply]|mode [multi_fit|single_model]|profile [show|preset|reset]]',
        busy_policy='dispatch',
    )
    ctx.register_cli_command(
        name='tiiny',
        help='Tiiny Pocket Lab status, live models, per-model profiles, and config sync',
        setup_fn=_setup_cli,
        handler_fn=_handle_cli,
        description='Inspect live Tiiny Gateway models/health, tune per-model defaults, and sync config.yaml.',
    )
