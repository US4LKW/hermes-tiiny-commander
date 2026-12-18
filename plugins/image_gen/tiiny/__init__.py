"""Dynamic local Tiiny Pocket Lab Image Generation Provider for Hermes Agent (v1.0.0).

Replaces the obsolete Dec 1 v0.3.3 plugin that hardcoded deleted models
(`Qwen/Qwen3.6-35B-A3B`, `Z-Image-Turbo`, `Viggle`) and pinned SHA-256 of removed
`tiiny-model-registry`.

Design invariants:
  - 100% dynamic live discovery via Tiiny Gateway (`http://127.0.0.1:8767/catalog` & `/v1/models`).
  - Zero hardcoded model IDs: automatically supports any installed `image_generate` and
    `prompt_enhance` model on the device.
  - Strict explicit selection: if a specific image model or enhancer is requested and is
    not currently installed/ready, returns an actionable error listing actually installed models.
  - Optional prompt enhancement via installed `prompt_enhance` route (`A13`) and dynamic
    non-English prompt translation via the active configured/resident chat model.
  - Saves verified image bytes via `agent.image_gen_provider.save_b64_image`.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from agent.image_gen_provider import (
    DEFAULT_ASPECT_RATIO,
    ImageGenProvider,
    error_response,
    normalize_reference_images,
    resolve_aspect_ratio,
    save_b64_image,
    success_response,
)
from agent.secret_scope import get_secret
from hermes_cli.config import load_config

LOG = logging.getLogger(__name__)

PROVIDER = 'tiiny'
DEFAULT_GATEWAY_BASE = 'http://127.0.0.1:8767'
MAX_BODY_BYTES = 64 * 1024 * 1024

_ASPECT_SIZES_1K = {
    'square': '1024x1024',
    'landscape': '1280x768',
    'portrait': '768x1280',
}
_ASPECT_SIZES_FAST = {
    'square': '512x512',
    'landscape': '768x512',
    'portrait': '512x768',
}
_ASPECT_SIZES_2K = {
    'square': '1536x1536',
    'landscape': '1536x1024',
    'portrait': '1024x1536',
}


def _gateway_base() -> str:
    return (os.environ.get('TIINY_GATEWAY_URL') or DEFAULT_GATEWAY_BASE).rstrip('/')


def _api_key() -> str:
    val = get_secret('TIINY_API_KEY')
    if isinstance(val, str) and val.strip():
        return val.strip()
    val2 = get_secret('TIINY_CONTEXT_CHAT_API_KEY')
    if isinstance(val2, str) and val2.strip():
        return val2.strip()
    return ''


def _http_json(path: str, *, payload: dict[str, Any] | None = None, timeout_s: float = 30.0) -> dict[str, Any]:
    url = _gateway_base() + path
    headers = {'Accept': 'application/json'}
    key = _api_key()
    if key:
        headers['Authorization'] = f'Bearer {key}'
    data = None
    method = 'GET'
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(data) > MAX_BODY_BYTES:
            raise ValueError('Image request exceeds local gateway size limit.')
        headers['Content-Type'] = 'application/json'
        method = 'POST'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout_s) as resp:
        raw = resp.read(MAX_BODY_BYTES + 1)
        if not raw or len(raw) > MAX_BODY_BYTES:
            raise ValueError('Empty or oversized gateway response.')
        parsed = json.loads(raw.decode('utf-8'))
        if not isinstance(parsed, dict):
            raise ValueError('Unexpected non-object gateway JSON response.')
        return parsed


def _discover_live_inventory() -> dict[str, Any]:
    """Query live Tiiny Gateway `/catalog` & `/v1/models` using the exact v0.8.4 contract."""
    cat = _http_json('/catalog', timeout_s=15.0)
    mods = _http_json('/v1/models', timeout_s=15.0)

    models_by_id: dict[str, dict[str, Any]] = {}
    for row in (mods.get('data') or []):
        if isinstance(row, dict) and isinstance(row.get('id'), str):
            models_by_id[row['id']] = row

    # Collect npu_usage from raw catalog installed/models lists if present
    npu_by_id: dict[str, float] = {}
    for list_key in ('installed', 'models', 'data'):
        rows = cat.get(list_key)
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    rmid = r.get('model_id') or r.get('id')
                    rnpu = r.get('npu_usage')
                    if isinstance(rmid, str) and isinstance(rnpu, (int, float)):
                        npu_by_id[rmid] = float(rnpu)

    image_models: list[dict[str, Any]] = []
    enhancer_models: list[dict[str, Any]] = []
    chat_models: list[dict[str, Any]] = []

    caps_models = (cat.get('tiiny_capabilities') or {}).get('models')
    if isinstance(caps_models, dict):
        items = list(caps_models.items())
    else:
        items = []

    for mid, cap in items:
        if not isinstance(mid, str) or not isinstance(cap, dict):
            continue
        if cap.get('installed_ready') is not True:
            continue
        routes = [str(r) for r in (cap.get('routes') or [])]
        meta = models_by_id.get(mid) or {}
        npu = npu_by_id.get(mid)
        if npu is None and isinstance(cap.get('npu_usage'), (int, float)):
            npu = float(cap['npu_usage'])
        if npu is None and isinstance(meta.get('npu_usage'), (int, float)):
            npu = float(meta['npu_usage'])
        low = mid.lower()
        desc = str(cap.get('desc') or meta.get('desc') or '').strip()
        desc_low = desc.lower()
        supported = [str(s) for s in (cap.get('supported') or meta.get('supported') or []) if isinstance(s, str)]
        sup_low = ' '.join(supported).lower()
        supports_edit = (
            'image editing' in sup_low
            or 'image editing' in desc_low
            or 'edit' in low
            or 'i2i' in low
            or 'qwen-image' in low
            or 'flux-3' in low
            or 'hidream' in low
        )
        supports_multi_ref = ('multi-reference' in desc_low or 'up to ten reference' in desc_low or 'flux-3' in low)
        entry = {
            'id': mid,
            'routes': routes,
            'npu_usage': npu,
            'resident': bool(cap.get('resident') or meta.get('resident') or str(cap.get('status') or '').lower() == 'running'),
            'supports_edit': supports_edit,
            'supports_multi_ref': supports_multi_ref,
            'desc': desc,
            'supported': supported,
        }
        if 'image_generate' in routes:
            image_models.append(entry)
        if 'prompt_enhance' in routes:
            enhancer_models.append(entry)
        if 'text' in routes:
            chat_models.append(entry)

    image_models.sort(key=lambda x: (not x['resident'], x['npu_usage'] if x['npu_usage'] is not None else 999.0, x['id']))
    enhancer_models.sort(key=lambda x: x['id'])
    return {
        'image_models': image_models,
        'enhancer_models': enhancer_models,
        'chat_models': chat_models,
    }


def _pick_translator_model(chat_models: list[dict[str, Any]]) -> str | None:
    """Resolve dynamic chat model for non-English prompt translation (prefer already-resident for zero swap)."""
    for m in chat_models:
        if m.get('resident'):
            return m['id']
    installed_ids = {m['id'] for m in chat_models}
    try:
        cfg = load_config()
        default_mid = ((cfg or {}).get('model') or {}).get('default')
        if isinstance(default_mid, str) and default_mid in installed_ids:
            return default_mid
    except Exception:
        pass
    return chat_models[0]['id'] if chat_models else None


def _needs_english_translation(prompt: str) -> bool:
    return bool(re.search(r'[\u0400-\u04FF\u4E00-\u9FFF\u3040-\u30FF]', prompt))


def _translate_prompt_to_english(prompt: str, model_id: str) -> str:
    resp = _http_json(
        '/v1/chat/completions',
        payload={
            'model': model_id,
            'messages': [
                {
                    'role': 'system',
                    'content': (
                        'Translate the user image generation prompt faithfully into clear English. '
                        'Return ONLY the translated prompt text with no quotes, markdown, or explanation.'
                    ),
                },
                {'role': 'user', 'content': prompt},
            ],
            'stream': False,
            'temperature': 0.0,
            'max_tokens': 512,
            'chat_template_kwargs': {'enable_thinking': False},
        },
        timeout_s=120.0,
    )
    choices = resp.get('choices') or []
    content = ((choices[0].get('message') or {}).get('content') or '').strip() if choices else ''
    return content or prompt


def _unwrap_enhancer_output(raw_text: str, fallback: str) -> str:
    """Clean <think> blocks and unwrap JSON objects returned by Qwen-Image-2.1-PE-T2I / PE-I2I."""
    cleaned = re.sub(r'<think>.*?</think>', '', raw_text or '', flags=re.DOTALL).strip()
    if not cleaned:
        return fallback
    # Strip optional markdown code fences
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


def _enhance_prompt(
    prompt: str,
    enhancer_id: str,
    *,
    edit: bool = False,
    thinking: bool = False,
    reference_images: list[str] | None = None,
) -> str:
    sys_msg = (
        'Inspect the provided image(s) and rewrite this image editing prompt clearly and concisely, preserving all requested details.'
        if edit
        else 'Expand this image generation prompt into a vivid, clear, concise English prompt preserving all subject and style constraints.'
    )
    if edit and reference_images and 'pe-i2i' in enhancer_id.lower():
        user_content: Any = [
            {'type': 'image_url', 'image_url': {'url': ref}}
            for ref in reference_images[:4]
        ] + [{'type': 'text', 'text': prompt}]
    else:
        user_content = prompt
    payload: dict[str, Any] = {
        'model': enhancer_id,
        'messages': [
            {'role': 'system', 'content': sys_msg},
            {'role': 'user', 'content': user_content},
        ],
        'stream': False,
        'temperature': 0.3,
        'max_tokens': 768,
        'chat_template_kwargs': {'enable_thinking': bool(thinking)},
    }
    resp = _http_json('/v1/chat/completions', payload=payload, timeout_s=180.0)
    choices = resp.get('choices') or []
    msg = (choices[0].get('message') or {}) if choices else {}
    content = str(msg.get('content') or '').strip()
    if not content and msg.get('reasoning_content'):
        # Some builds put output in reasoning_content if thinking couldn't be disabled
        content = str(msg.get('reasoning_content') or '').strip()
    return _unwrap_enhancer_output(content, prompt)


def _detect_image_ext(raw: bytes) -> str:
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if raw.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
        return 'webp'
    return 'png'


def _default_steps_for(model_id: str) -> int:
    low = model_id.lower()
    if 'flux-3' in low or 'klein' in low:
        return 16
    if 'turbo' in low:
        return 8
    if 'hidream' in low:
        return 28
    if 'qwen-image' in low:
        return 20
    return 16


def _default_guidance_for(model_id: str) -> float | None:
    # Omit guidance_scale by default so TiinyOS applies each model's exact native default
    # (FLUX 3 Image Klein strictly rejects guidance_scale != 1).
    return None


class TiinyImageProvider(ImageGenProvider):
    """Dynamic local Tiiny Pocket Lab image generation backend."""

    name = PROVIDER

    def capabilities(self) -> dict[str, Any]:
        return {
            'modalities': ['text', 'image'],
            'max_reference_images': 10,
            'creative_controls': ['creativity', 'thinking', 'resolution'],
        }

    def list_models(self) -> list[dict[str, Any]]:
        try:
            inv = _discover_live_inventory()
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for m in inv['image_models']:
            npu_s = f"{int(m['npu_usage'])}% NPU" if m['npu_usage'] is not None else 'local'
            out.append({
                'id': m['id'],
                'name': m['id'],
                'description': f"Local Tiiny image model ({npu_s})",
                'speed': 'fast' if (m['npu_usage'] or 100) <= 30 else 'balanced',
                'price': 'free (local NPU)',
            })
        return out

    def generate(
        self,
        prompt: str,
        aspect_ratio: str = DEFAULT_ASPECT_RATIO,
        *,
        image_url: Optional[str] = None,
        reference_image_urls: Optional[list[str]] = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        start = time.monotonic()
        aspect = resolve_aspect_ratio(aspect_ratio)
        refs = normalize_reference_images(reference_image_urls)
        source_ref = image_url or (refs[0] if refs else None)
        is_edit = bool(source_ref)

        try:
            cfg = load_config() or {}
            ig_cfg = cfg.get('image_gen') or {}
            tiiny_cfg = ig_cfg.get('tiiny') or {}
        except Exception:
            ig_cfg = {}
            tiiny_cfg = {}

        requested_model = kwargs.get('model') or ig_cfg.get('model') or 'auto'
        requested_enhancer = kwargs.get('enhancer') or kwargs.get('enhancer_model')
        enhance_flag = bool(kwargs.get('enhance')) or bool(requested_enhancer) or (kwargs.get('creativity') in ('medium', 'high'))
        enhancer_thinking = bool(
            kwargs.get('thinking') == 'high' or tiiny_cfg.get('enhancer_thinking', False)
        )
        resolution = str(kwargs.get('resolution') or tiiny_cfg.get('resolution') or '1K').upper()

        try:
            inv = _discover_live_inventory()
        except Exception as exc:
            return error_response(
                error=f'Failed to query live Tiiny Gateway catalog: {exc}',
                error_type='transport_error',
                provider=PROVIDER,
                model=str(requested_model),
                prompt=prompt,
                aspect_ratio=aspect,
            )

        image_models = inv['image_models']
        enhancer_models = inv['enhancer_models']
        installed_img_ids = [m['id'] for m in image_models]
        installed_pe_ids = [m['id'] for m in enhancer_models]

        if not image_models:
            return error_response(
                error='No image_generate models are currently installed on Tiiny Pocket Lab.',
                error_type='configuration',
                provider=PROVIDER,
                model=str(requested_model),
                prompt=prompt,
                aspect_ratio=aspect,
            )

        # Resolve target image model strictly (smart auto selection uses live capabilities)
        all_refs: list[str] = []
        if image_url:
            all_refs.append(image_url)
        for r in refs:
            if r not in all_refs:
                all_refs.append(r)

        if requested_model == 'auto':
            if len(all_refs) > 1:
                mr = [m for m in image_models if m.get('supports_multi_ref')]
                chosen = mr[0] if mr else image_models[0]
            elif is_edit:
                edit_candidates = [m for m in image_models if m['supports_edit']]
                chosen = edit_candidates[0] if edit_candidates else image_models[0]
            else:
                chosen = image_models[0]
            model_id = chosen['id']
        else:
            if requested_model not in installed_img_ids:
                return error_response(
                    error=(
                        f"Requested image model '{requested_model}' is not installed on Tiiny. "
                        f"Installed image models: {', '.join(installed_img_ids)}."
                    ),
                    error_type='configuration',
                    provider=PROVIDER,
                    model=str(requested_model),
                    prompt=prompt,
                    aspect_ratio=aspect,
                )
            model_id = str(requested_model)

        # Optional dynamic translation (only if non-English & a live chat model exists)
        effective_prompt = prompt.strip()
        translator_used: str | None = None
        if _needs_english_translation(effective_prompt):
            tr_model = _pick_translator_model(inv['chat_models'])
            if tr_model:
                try:
                    effective_prompt = _translate_prompt_to_english(effective_prompt, tr_model)
                    translator_used = tr_model
                except Exception as exc:
                    LOG.warning('Tiiny prompt translation skipped (%s); using original prompt', exc)

        # Optional strict prompt enhancer (`A13`)
        enhancer_used: str | None = None
        if enhance_flag:
            if requested_enhancer:
                if requested_enhancer not in installed_pe_ids:
                    return error_response(
                        error=(
                            f"Requested prompt enhancer '{requested_enhancer}' is not installed on Tiiny. "
                            f"Installed enhancers: {', '.join(installed_pe_ids) or 'none'}."
                        ),
                        error_type='configuration',
                        provider=PROVIDER,
                        model=model_id,
                        prompt=prompt,
                        aspect_ratio=aspect,
                    )
                pe_id = str(requested_enhancer)
            else:
                want_token = 'pe-i2i' if is_edit else 'pe-t2i'
                pe_id = next((p for p in installed_pe_ids if want_token in p.lower()), installed_pe_ids[0] if installed_pe_ids else '')
            if pe_id:
                try:
                    effective_prompt = _enhance_prompt(
                        effective_prompt,
                        pe_id,
                        edit=is_edit,
                        thinking=enhancer_thinking,
                        reference_images=(all_refs or ([source_ref] if source_ref else None)),
                    )
                    enhancer_used = pe_id
                except Exception as exc:
                    return error_response(
                        error=f"Prompt enhancer '{pe_id}' failed: {exc}. No silent retry performed.",
                        error_type='api_error',
                        provider=PROVIDER,
                        model=model_id,
                        prompt=prompt,
                        aspect_ratio=aspect,
                    )

        # Compute size & generation params
        explicit_size = kwargs.get('size')
        if isinstance(explicit_size, str) and re.fullmatch(r'\d+x\d+', explicit_size.strip()):
            size = explicit_size.strip()
        elif resolution == '2K':
            size = _ASPECT_SIZES_2K[aspect]
        elif resolution in ('FAST', '512'):
            size = _ASPECT_SIZES_FAST[aspect]
        else:
            size = _ASPECT_SIZES_1K[aspect]

        steps = int(kwargs.get('steps') or _default_steps_for(model_id))
        guidance = (
            float(kwargs['guidance_scale'])
            if kwargs.get('guidance_scale') is not None
            else _default_guidance_for(model_id)
        )

        gen_payload: dict[str, Any] = {
            'model': model_id,
            'prompt': effective_prompt,
            'size': size,
            'steps': steps,
            'n': 1,
            'response_format': 'b64_json',
        }
        if guidance is not None:
            gen_payload['guidance_scale'] = guidance
        if kwargs.get('seed') is not None:
            gen_payload['seed'] = int(kwargs['seed'])
        if len(all_refs) > 1:
            gen_payload['images'] = all_refs[:10]
        elif source_ref:
            gen_payload['image'] = source_ref

        img_timeout_s = 1500.0
        try:
            prof_p = Path(os.environ.get('HERMES_HOME', str(Path.home() / '.hermes'))) / 'tiiny-model-profiles.json'
            if prof_p.is_file():
                gw_s = (json.loads(prof_p.read_text(encoding='utf-8')).get('gateway_settings') or {})
                raw_ito = gw_s.get('image_generation_timeout_seconds')
                if isinstance(raw_ito, (int, float)) and not isinstance(raw_ito, bool) and 120 <= float(raw_ito) <= 3600:
                    img_timeout_s = float(raw_ito)
        except Exception:
            pass
        try:
            resp = _http_json('/v1/images/generations', payload=gen_payload, timeout_s=img_timeout_s + 30.0)
            items = resp.get('data') or []
            b64 = items[0].get('b64_json') if (items and isinstance(items[0], dict)) else None
            if not isinstance(b64, str) or not b64:
                return error_response(
                    error='Tiiny Gateway returned no b64_json image payload. Do not retry automatically.',
                    error_type='response_error',
                    provider=PROVIDER,
                    model=model_id,
                    prompt=prompt,
                    aspect_ratio=aspect,
                )
            raw_bytes = base64.b64decode(b64)
            ext = _detect_image_ext(raw_bytes)
            saved_path = Path(save_b64_image(b64, prefix='tiiny', extension=ext))
            if not saved_path.is_file() or saved_path.stat().st_size != len(raw_bytes):
                return error_response(
                    error='Saved image file could not be verified on disk.',
                    error_type='io_error',
                    provider=PROVIDER,
                    model=model_id,
                    prompt=prompt,
                    aspect_ratio=aspect,
                )
        except urllib.error.HTTPError as exc:
            body_preview = ''
            try:
                body_preview = exc.read(512).decode('utf-8', errors='replace')
            except Exception:
                pass
            return error_response(
                error=f'Tiiny Gateway HTTP {exc.code} during image generation: {body_preview}',
                error_type='api_error',
                provider=PROVIDER,
                model=model_id,
                prompt=prompt,
                aspect_ratio=aspect,
            )
        except Exception as exc:
            return error_response(
                error=f'Tiiny image generation error ({type(exc).__name__}): {exc}',
                error_type='transport_error',
                provider=PROVIDER,
                model=model_id,
                prompt=prompt,
                aspect_ratio=aspect,
            )

        return success_response(
            image=str(saved_path),
            model=model_id,
            prompt=prompt,
            aspect_ratio=aspect,
            provider=PROVIDER,
            modality='image' if is_edit else 'text',
            extra={
                'size': size,
                'steps': steps,
                'guidance_scale': guidance,
                'bytes': len(raw_bytes),
                'format': ext,
                'effective_prompt': effective_prompt,
                'translator_model': translator_used,
                'enhancer_model': enhancer_used,
                'elapsed_s': round(time.monotonic() - start, 3),
                'local_only': True,
            },
        )


def register(ctx: Any) -> None:
    """Official Hermes v1.0.4+ image generation provider registration."""
    ctx.register_image_gen_provider(TiinyImageProvider())
