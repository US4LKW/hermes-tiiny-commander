"""Trusted Dynamic Model Registry over live Tiiny Gateway declarations (CP-03 / ENG-267).

Single authority for live installed model inventory, cold management declarations,
modality/enhancer discovery, Thinking modes, provenance/freshness, scope-relevant
revision revalidation, and actionable alternatives.

Never loads unloaded models, never evicts resident models, never mutates config,
and never grants execution authority on its own.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass
import hashlib
import json
import time
from typing import Any

from projection import Projection
from recovery_policy import Intent, Inventory, digest, mid, need

DEFAULT_TTL_SECONDS = 3600  # 1-2h cache policy; live revalidation still required before admission


@dataclass(frozen=True)
class ModelRecord:
    """Normalized read-only record for one installed Tiiny model."""
    model_id: str
    status: str
    installed_ready: bool
    resident: bool
    routes: tuple[str, ...]
    capability_revision: str
    declared_context_window: int | None
    declared_input_limit: int | None
    context_binding_revision: str | None
    limit_provenance: str  # 'DECLARED' | 'UNCONFIRMED'
    thinking_modes: tuple[str, ...]
    thinking_wire_fields: dict[str, dict[str, Any]]
    enhancer_links: tuple[str, ...]
    npu_usage: float | None = None
    measured_context_limit: int | None = None
    measured_contradiction: bool = False
    model_type: str = ''
    params: str = ''
    description: str = ''
    supported: tuple[str, ...] = ()
    input_modality: str = ''
    output_modality: str = ''
    image_size: str = ''
    default_steps: int | None = None
    default_guidance_scale: float | None = None
    load_time: float | None = None


class DynamicRegistry:
    """Ephemeral, provenance-bound model registry backed by live Gateway /catalog + /v1/models."""

    def __init__(
        self,
        catalogue: dict[str, Any],
        listing: dict[str, Any],
        *,
        observed_at: float | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        measured_limits: dict[str, int] | None = None,
    ) -> None:
        need(isinstance(ttl_seconds, int) and 60 <= ttl_seconds <= 7200, 'REGISTRY_TTL_SCOPE')
        self.inventory = Inventory(catalogue, listing)
        self.projection: Projection = self.inventory.projection
        self.observed_at = float(time.time() if observed_at is None else observed_at)
        self.ttl_seconds = ttl_seconds
        self.source = 'live_management'
        self.catalogue_revision = self.inventory.revision
        self.inventory_signature = self.inventory.signature
        self.execution_authorized = False
        self.requires_fresh_admission = True

        measured = measured_limits or {}
        self.records: dict[str, ModelRecord] = {}
        for model_id, cap in sorted(self.inventory.caps.items()):
            raw_row = self.inventory.rows[model_id]
            ctx = self.inventory.facts[model_id]['context']
            declared_window = ctx[0] if ctx is not None else None
            declared_input = ctx[1] if ctx is not None else None
            ctx_rev = ctx[2] if ctx is not None else None
            resolved_modes = cap.get('thinking', {}).get('resolved_modes', {})
            wire_map: dict[str, dict[str, Any]] = {}
            if isinstance(resolved_modes, dict):
                for mode_name, mode_obj in sorted(resolved_modes.items()):
                    if isinstance(mode_obj, dict) and isinstance(mode_obj.get('wire_fields'), dict):
                        wire_map[mode_name] = copy.deepcopy(mode_obj['wire_fields'])

            # Discover enhancer/companion links if declared on raw or capability row
            enhancers: list[str] = []
            for container in (cap, raw_row):
                for key in ('enhancers', 'enhancer_models', 'linked_enhancers'):
                    val = container.get(key)
                    if isinstance(val, list):
                        for item in val:
                            if isinstance(item, str) and mid(item) and item not in enhancers:
                                enhancers.append(item)

            m_limit = measured.get(model_id)
            contradiction = (
                m_limit is not None
                and declared_input is not None
                and m_limit < declared_input
            )
            raw_npu = cap.get('declared_properties', {}).get('npu_usage')
            if raw_npu is None:
                raw_npu = cap.get('npu_usage')
            if raw_npu is None:
                raw_npu = raw_row.get('npu_usage')
            npu_val = float(raw_npu) if isinstance(raw_npu, (int, float)) and not isinstance(raw_npu, bool) else None

            m_type = str(cap.get('model_type') or cap.get('type') or raw_row.get('type') or '').strip()
            m_params = str(cap.get('params') or raw_row.get('params') or '').strip()
            m_desc = str(cap.get('desc') or cap.get('description') or raw_row.get('desc') or '').strip()
            raw_sup = cap.get('supported') if isinstance(cap.get('supported'), list) else (raw_row.get('supported') if isinstance(raw_row.get('supported'), list) else [])
            m_supported = tuple(str(s).strip() for s in raw_sup if isinstance(s, str) and s.strip())
            m_in = str(cap.get('input') or raw_row.get('input') or '').strip()
            m_out = str(cap.get('output') or raw_row.get('output') or '').strip()
            m_img_size = str(cap.get('image_size') or raw_row.get('image_size') or '').strip()
            raw_ds = cap.get('default_steps') if cap.get('default_steps') is not None else raw_row.get('default_steps')
            if raw_ds is None:
                raw_ds = raw_row.get('steps')
            m_def_steps = int(raw_ds) if isinstance(raw_ds, int) and not isinstance(raw_ds, bool) and raw_ds > 0 else None
            raw_dgs = cap.get('default_guidance_scale') if cap.get('default_guidance_scale') is not None else raw_row.get('default_guidance_scale')
            if raw_dgs is None:
                raw_dgs = raw_row.get('guidance_scale')
            m_def_gs = float(raw_dgs) if isinstance(raw_dgs, (int, float)) and not isinstance(raw_dgs, bool) else None
            raw_lt = cap.get('load_time') if cap.get('load_time') is not None else raw_row.get('load_time')
            m_load_time = float(raw_lt) if isinstance(raw_lt, (int, float)) and not isinstance(raw_lt, bool) and raw_lt >= 0 else None

            self.records[model_id] = ModelRecord(
                model_id=model_id,
                status=str(cap['status']),
                installed_ready=bool(cap['installed_ready']),
                resident=(cap['status'] == 'running'),
                routes=tuple(sorted(cap['routes'])),
                capability_revision=str(cap['revision']),
                declared_context_window=declared_window,
                declared_input_limit=declared_input,
                context_binding_revision=ctx_rev,
                limit_provenance='DECLARED' if ctx is not None else 'UNCONFIRMED',
                thinking_modes=tuple(sorted(wire_map.keys())),
                thinking_wire_fields=wire_map,
                enhancer_links=tuple(enhancers),
                npu_usage=npu_val,
                measured_context_limit=m_limit,
                measured_contradiction=contradiction,
                model_type=m_type,
                params=m_params,
                description=m_desc,
                supported=m_supported,
                input_modality=m_in,
                output_modality=m_out,
                image_size=m_img_size,
                default_steps=m_def_steps,
                default_guidance_scale=m_def_gs,
                load_time=m_load_time,
            )

    def is_fresh(self, *, now: float | None = None) -> bool:
        t = float(time.time() if now is None else now)
        return 0.0 <= (t - self.observed_at) <= self.ttl_seconds

    def modalities_summary(self) -> dict[str, list[str]]:
        by_route: dict[str, list[str]] = {}
        for m, rec in sorted(self.records.items()):
            for r in rec.routes:
                by_route.setdefault(r, []).append(m)
        return by_route

    def resident_models(self) -> list[str]:
        return sorted(m for m, rec in self.records.items() if rec.resident)

    def chat_models(self) -> list[str]:
        return sorted(m for m, rec in self.records.items() if rec.installed_ready and 'text' in rec.routes)

    def scope_fingerprint(
        self,
        model_id: str,
        *,
        task: str,
        thinking: str,
        minimum_context: int,
        preferred_model: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Compute a scope-relevant fingerprint ignoring benign unrelated catalog changes."""
        rec = self.records.get(model_id)
        if rec is None:
            return {'present': False, 'model_id': model_id}
        wire = rec.thinking_wire_fields.get(thinking)
        payload = {
            'present': True,
            'model_id': model_id,
            'status_ready': rec.installed_ready,
            'capability_revision': rec.capability_revision,
            'task_supported': task in rec.routes,
            'declared_context_window': rec.declared_context_window,
            'declared_input_limit': rec.declared_input_limit,
            'context_binding_revision': rec.context_binding_revision,
            'meets_minimum_context': (rec.declared_input_limit is not None and rec.declared_input_limit >= minimum_context),
            'thinking_supported': wire is not None,
            'thinking_wire_fields': wire,
            'preferred_returned': (
                reason == 'PREFERRED_MODEL_ABSENT_FROM_AVAILABLE_INVENTORY'
                and preferred_model is not None
                and preferred_model in self.records
            ),
        }
        return {'fingerprint_sha256': digest(payload), 'facts': payload}

    def still_valid_for_scope(self, before_fp: dict[str, Any], model_id: str, **kwargs: Any) -> bool:
        """Return True iff all scope-relevant facts remain valid (benign refresh allowed)."""
        if not before_fp.get('facts', {}).get('present'):
            return False
        after_fp = self.scope_fingerprint(model_id, **kwargs)
        facts = after_fp.get('facts', {})
        if not facts.get('present') or not facts.get('status_ready'):
            return False
        if not facts.get('task_supported') or not facts.get('meets_minimum_context') or not facts.get('thinking_supported'):
            return False
        if facts.get('preferred_returned'):
            return False
        return before_fp.get('fingerprint_sha256') == after_fp.get('fingerprint_sha256')

    def suggest_alternatives(self, intent: Intent, *, max_items: int = 5) -> list[dict[str, Any]]:
        """Build actionable, truthful installed alternatives for explicit-missing or incompatible refusals."""
        candidates: list[dict[str, Any]] = []
        for m in self.chat_models():
            rec = self.records[m]
            issue = self.inventory.compatible(m, intent)
            if issue is not None:
                continue
            candidates.append({
                'model_id': m,
                'resident': rec.resident,
                'status': rec.status,
                'declared_context_window': rec.declared_context_window,
                'declared_input_limit': rec.declared_input_limit,
                'supported_thinking_modes': list(rec.thinking_modes),
                'capability_revision': rec.capability_revision,
            })
        # Prefer already resident, then larger declared input context, then deterministic ID.
        candidates.sort(key=lambda r: (not r['resident'], -(r['declared_input_limit'] or 0), r['model_id']))
        return candidates[:max_items]

    def summary(self) -> dict[str, Any]:
        return {
            'schema': 1,
            'source': self.source,
            'catalogue_revision': self.catalogue_revision,
            'inventory_signature': self.inventory_signature,
            'ttl_seconds': self.ttl_seconds,
            'installed_count': len(self.records),
            'chat_count': len(self.chat_models()),
            'resident_models': self.resident_models(),
            'modalities': {k: len(v) for k, v in sorted(self.modalities_summary().items())},
            'measured_contradictions': sorted(m for m, r in self.records.items() if r.measured_contradiction),
            'execution_authorized': False,
            'requires_fresh_admission': True,
        }
