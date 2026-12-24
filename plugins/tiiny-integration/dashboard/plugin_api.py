"""Hermes Web Dashboard backend API for `tiiny-integration`.

Mounted automatically by Hermes Dashboard at `/api/plugins/tiiny-integration/`
with Hermes's own session authentication and profile scoping.
Lives strictly inside `~/.hermes/plugins/tiiny-integration/dashboard/` (zero core patches).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict


def _load_service():
    plugin_root = Path(__file__).resolve().parent.parent
    pkg_name = '_tiiny_integration_dash_pkg'
    if pkg_name not in sys.modules:
        init_spec = importlib.util.spec_from_file_location(
            pkg_name,
            str(plugin_root / '__init__.py'),
            submodule_search_locations=[str(plugin_root)],
        )
        assert init_spec is not None and init_spec.loader is not None
        pkg_mod = importlib.util.module_from_spec(init_spec)
        sys.modules[pkg_name] = pkg_mod
        init_spec.loader.exec_module(pkg_mod)
    svc_name = f'{pkg_name}.service'
    if svc_name in sys.modules:
        return sys.modules[svc_name]
    spec = importlib.util.spec_from_file_location(svc_name, str(plugin_root / 'service.py'))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[svc_name] = mod
    spec.loader.exec_module(mod)
    return mod


_svc = _load_service()
router = APIRouter()


class ProfileSaveBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model_id: str
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    min_p: Optional[float] = None
    top_k: Optional[int] = None
    presence_penalty: Optional[float] = None
    frequency_penalty: Optional[float] = None
    repetition_penalty: Optional[float] = None
    max_tokens: Optional[int] = None
    seed: Optional[int] = None
    default_thinking: Optional[str] = None
    notes: Optional[str] = None


class ResidencyModeBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    residency_mode: str


class NpuLimitsBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    chat_limit_percent: Optional[float] = None
    image_limit_percent: Optional[float] = None
    reset: bool = False


class TimeoutsBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    image_generation_timeout_seconds: Optional[int] = None
    hermes_tool_timeout_seconds: Optional[int] = None
    reset: bool = False


class DefaultModelBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model_id: Optional[str] = None
    remember_last_chat_model: Optional[bool] = None
    reasoning_effort: Optional[str] = None
    remember_reasoning_effort: Optional[bool] = None


class AuxiliaryModelBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: Optional[bool] = None
    model_id: Optional[str] = None
    keep_resident: Optional[bool] = None
    reasoning_effort: Optional[str] = None


class ModelIdBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model_id: str


class SyncBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    apply: bool = False


@router.get('/status')
def api_status() -> dict[str, Any]:
    return _svc.get_tiiny_status()


@router.get('/models')
def api_models(modality: Optional[str] = None, only_resident: bool = False) -> dict[str, Any]:
    return _svc.list_tiiny_models(modality=modality, only_resident=only_resident)


@router.get('/profiles')
def api_profiles() -> dict[str, Any]:
    return _svc.manage_tiiny_profile(action='show')


@router.post('/profiles')
def api_save_profile(body: ProfileSaveBody) -> dict[str, Any]:
    settings = {
        k: v
        for k, v in body.model_dump().items()
        if k != 'model_id' and v is not None and v != ''
    }
    res = _svc.manage_tiiny_profile(action='set', model_id=body.model_id, settings=settings)
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Validation failed'))
    return res


@router.post('/profiles/preset')
def api_apply_preset(body: ModelIdBody) -> dict[str, Any]:
    res = _svc.manage_tiiny_profile(action='preset', model_id=body.model_id)
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Preset unavailable'))
    return res


@router.post('/profiles/reset')
def api_reset_profile(body: ModelIdBody) -> dict[str, Any]:
    res = _svc.manage_tiiny_profile(action='reset', model_id=body.model_id)
    if not res.get('ok'):
        raise HTTPException(status_code=400, detail=res.get('error', 'Reset failed'))
    return res


@router.post('/mode')
def api_set_mode(body: ResidencyModeBody) -> dict[str, Any]:
    res = _svc.manage_residency_mode(mode=body.residency_mode)
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Invalid residency mode'))
    return res


@router.get('/limits')
def api_get_limits() -> dict[str, Any]:
    return _svc.manage_npu_limits()


@router.post('/limits')
def api_set_limits(body: NpuLimitsBody) -> dict[str, Any]:
    res = _svc.manage_npu_limits(
        chat_limit_percent=body.chat_limit_percent,
        image_limit_percent=body.image_limit_percent,
        reset=body.reset,
    )
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Invalid NPU limits'))
    return res


@router.get('/timeouts')
def api_get_timeouts() -> dict[str, Any]:
    return _svc.manage_timeouts()


@router.post('/timeouts')
def api_set_timeouts(body: TimeoutsBody) -> dict[str, Any]:
    res = _svc.manage_timeouts(
        image_generation_timeout_seconds=body.image_generation_timeout_seconds,
        hermes_tool_timeout_seconds=body.hermes_tool_timeout_seconds,
        reset=body.reset,
    )
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Invalid timeout settings'))
    return res


@router.get('/default-model')
def api_get_default_model() -> dict[str, Any]:
    return _svc.manage_default_model()


@router.post('/default-model')
def api_set_default_model(body: DefaultModelBody) -> dict[str, Any]:
    res = _svc.manage_default_model(
        model_id=body.model_id,
        remember_last_chat_model=body.remember_last_chat_model,
        reasoning_effort=body.reasoning_effort,
        remember_reasoning_effort=body.remember_reasoning_effort,
    )
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Failed to update default model'))
    return res


@router.get('/auxiliary')
def api_get_auxiliary() -> dict[str, Any]:
    return _svc.manage_auxiliary_model()


@router.post('/auxiliary')
def api_set_auxiliary(body: AuxiliaryModelBody) -> dict[str, Any]:
    res = _svc.manage_auxiliary_model(
        enabled=body.enabled,
        model_id=body.model_id,
        keep_resident=body.keep_resident,
        reasoning_effort=body.reasoning_effort,
    )
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Failed to update auxiliary model'))
    return res


class DelegateStopBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: Optional[str] = None


class DelegateModeBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    delegate_tools_mode: str


class ExternalBusyPolicyBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    external_busy_policy: str


@router.get('/delegate-mode')
def api_get_delegate_mode() -> dict[str, Any]:
    return _svc.manage_delegate_tools_mode()


@router.post('/delegate-mode')
def api_set_delegate_mode(body: DelegateModeBody) -> dict[str, Any]:
    res = _svc.manage_delegate_tools_mode(mode=body.delegate_tools_mode)
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Invalid delegate tools mode'))
    return res


@router.get('/external-busy-policy')
def api_get_external_busy_policy() -> dict[str, Any]:
    return _svc.manage_external_busy_policy()


@router.post('/external-busy-policy')
def api_set_external_busy_policy(body: ExternalBusyPolicyBody) -> dict[str, Any]:
    res = _svc.manage_external_busy_policy(policy=body.external_busy_policy)
    if not res.get('ok'):
        raise HTTPException(status_code=422, detail=res.get('error', 'Invalid external busy policy'))
    return res


@router.get('/delegate-live')
def api_get_delegate_live() -> dict[str, Any]:
    return _svc.get_tiiny_delegate_live()


@router.post('/delegate-live/stop')
def api_stop_delegate_live(body: Optional[DelegateStopBody] = None) -> dict[str, Any]:
    rid = body.run_id if body is not None else None
    res = _svc.request_cancel_tiiny_delegate(run_id=rid)
    if not res.get('ok'):
        raise HTTPException(status_code=500, detail=res.get('error', 'Failed to request stop'))
    return res


@router.post('/delegate-live/clear')
def api_clear_delegate_live() -> dict[str, Any]:
    res = _svc.clear_tiiny_delegate_history()
    if not res.get('ok'):
        raise HTTPException(status_code=500, detail=res.get('error', 'Failed to clear delegation history'))
    return res


@router.post('/sync')
def api_sync(body: SyncBody) -> dict[str, Any]:
    res = _svc.sync_tiiny_models(apply=body.apply)
    if not res.get('ok'):
        raise HTTPException(status_code=503, detail=res.get('error', 'Sync failed'))
    return res
