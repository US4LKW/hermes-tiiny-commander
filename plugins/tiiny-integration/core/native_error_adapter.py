"""G07 Native Hermes v1.0.4 error classification hook & structured AMR notices (CP-03 / ENG-267).

Implements the exact Hermes v1.0.4 `transform_api_error_classification` hook
contract documented in `hermes_cli/plugins.py`:
  Kwargs: provider, model, status_code, error_type, error_code, error_message,
          error_body, error, approx_tokens, context_length, num_messages.
  Return: None (pass-through) OR {
      "reason": str,
      "retryable": bool,
      "should_compress": bool,
      "should_rotate_credential": bool,
      "should_fallback": bool,
      "message": str,
      "error_context": dict,
  }

Eliminates misleading generic fallback or "change model" prompts when Tiiny
Gateway or the task controller issues a safety/busy/transition/admission stop.
"""
from __future__ import annotations

from typing import Any


def _is_tiiny_error(provider: str | None, error_message: str, error_body: str) -> bool:
    p = (provider or '').strip().lower()
    text = f'{error_message}\n{error_body}'.lower()
    if 'tiiny' in p or 'tiiny' in text or 'programming manager settlement' in text:
        return True
    return False


def transform_api_error_classification(
    *,
    provider: str | None = None,
    model: str | None = None,
    status_code: int | None = None,
    error_type: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    error_body: str | None = None,
    error: Any = None,
    approx_tokens: int | None = None,
    context_length: int | None = None,
    num_messages: int | None = None,
    **_extra: Any,
) -> dict[str, Any] | None:
    """Native Hermes v1.0.4 hook callback for non-misleading Tiiny controller stop projection."""
    msg = str(error_message or '')
    body = str(error_body or '')
    if not _is_tiiny_error(provider, msg, body):
        return None

    low = f'{msg}\n{body}'.lower()

    # 1. Generation transition or admission lease contention (503)
    if 'generation transition in progress' in low or 'admission lease unavailable' in low:
        return {
            'reason': 'service_unavailable',
            'retryable': True,
            'should_compress': False,
            'should_rotate_credential': False,
            'should_fallback': False,
            'message': 'Tiiny Gateway is holding new requests during a managed transition or lease check; no operation was sent. Wait and retry without switching models.',
            'error_context': {
                'source': 'tiiny_gateway_control',
                'classification': 'TRANSITION_OR_LEASE_HOLD',
                'model': model,
                'status_code': status_code,
                'suggest_model_change': False,
            },
        }

    # 2. Unsettled Programming Manager / Gateway receipt quarantine (fail-closed)
    if 'settlement is not clear' in low or 'unsettled' in low or 'unacknowledged' in low:
        return {
            'reason': 'fatal',
            'retryable': False,
            'should_compress': False,
            'should_rotate_credential': False,
            'should_fallback': False,
            'message': 'Tiiny Gateway settlement state is not clear (unsettled or unacknowledged receipt); dispatch stopped safely without replay or model substitution.',
            'error_context': {
                'source': 'tiiny_gateway_control',
                'classification': 'SETTLEMENT_UNCLEAR_HOLD',
                'model': model,
                'status_code': status_code,
                'suggest_model_change': False,
            },
        }

    # 3. Busy / NPU resource hold / no-eviction policy hold
    if 'no-eviction' in low or 'busy' in low or 'npu' in low or 'resource' in low or status_code in (429, 409):
        return {
            'reason': 'rate_limit',
            'retryable': True,
            'should_compress': False,
            'should_rotate_credential': False,
            'should_fallback': False,
            'message': 'Tiiny Pocket Lab is currently busy or holding resources under no-eviction policy; waiting safely without evicting or silently substituting models.',
            'error_context': {
                'source': 'tiiny_gateway_control',
                'classification': 'RESOURCE_OR_BUSY_HOLD',
                'model': model,
                'status_code': status_code,
                'suggest_model_change': False,
            },
        }

    # 4. Context limit exceeded (actionable compression, never silent model switch)
    if 'context' in low and ('exceed' in low or 'limit' in low or 'too long' in low):
        return {
            'reason': 'context_length',
            'retryable': False,
            'should_compress': True,
            'should_rotate_credential': False,
            'should_fallback': False,
            'message': 'Request exceeds the verified Tiiny model context budget; compact context or adjust reservation without silently changing models.',
            'error_context': {
                'source': 'tiiny_gateway_control',
                'classification': 'CONTEXT_BUDGET_EXCEEDED',
                'model': model,
                'approx_tokens': approx_tokens,
                'context_length': context_length,
                'suggest_model_change': False,
            },
        }

    # 5. Explicit model missing / unsupported Thinking mode
    if status_code in (400, 404) or 'not installed' in low or 'thinking' in low:
        return {
            'reason': 'invalid_request',
            'retryable': False,
            'should_compress': False,
            'should_rotate_credential': False,
            'should_fallback': False,
            'message': f'Requested Tiiny model or Thinking setting ({model or "unknown"}) is unavailable or unsupported; choose an installed compatible model/Thinking mode explicitly.',
            'error_context': {
                'source': 'tiiny_gateway_control',
                'classification': 'EXPLICIT_SELECTION_REFUSED',
                'model': model,
                'status_code': status_code,
                'suggest_model_change': True,
            },
        }

    return None


def format_amr_notice(proposal: dict[str, Any], *, preferred_model: str | None) -> dict[str, Any]:
    """Produce a structured, user-visible notice for inherited AMR recovery (never rewrites config)."""
    effective = proposal.get('effective_model')
    thinking = proposal.get('thinking')
    reason = proposal.get('reason')
    return {
        'schema': 1,
        'kind': 'AMR_INHERITED_RECOVERY_NOTICE',
        'preferred_model': preferred_model,
        'effective_model': effective,
        'thinking_preserved': thinking,
        'reason': reason,
        'config_modified': False,
        'restore_when_preferred_returns': True,
        'message': (
            f'Configured default model {preferred_model!r} is absent from the live Tiiny inventory; '
            f'using installed compatible model {effective!r} (thinking={thinking}) for this task only. '
            f'Configuration file was not modified.'
        ),
    }
