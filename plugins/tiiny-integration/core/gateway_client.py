"""Strict bounded Tiiny Gateway v4 HTTP client (CP-04 / ENG-269).

Implements exact live Tiiny Gateway v0.8.4 wire contracts:
  - GET  /health
  - GET  /catalog
  - GET  /v1/models
  - GET  /v1/tiiny/settlement-contract     (X-Tiiny-Receipt-Version: 4)
  - GET  /v1/tiiny/placement-contract      (no operation/version headers)
  - POST /v1/chat/completions              (strict key, stream=False, capability/context/journal/op/proof/no-eviction)
  - GET  /v1/tiiny/settlement-receipt      (X-Tiiny-Receipt-Version: 4 + journal/op/proof)
  - POST /v1/tiiny/settlement-ack          (Content-Length: 0, X-Tiiny-Receipt-Version: 4, X-Tiiny-Receipt-SHA256)

Security & safety invariants:
  - Never prints, logs, or includes the bearer key in exceptions or serialized output.
  - Never enables chunked transfer encoding on control or ACK routes.
  - Enforces strict per-request timeouts and bounded response sizes.
"""
from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
from pathlib import Path
import secrets
import socket
import time
from typing import Any
import urllib.parse

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_KEY_PATH = Path('/home/hermes/.hermes/tiiny-context-client-v87.key')


class GatewayError(RuntimeError):
    """Sanitized Gateway error (never contains credentials)."""

    def __init__(self, code: str, message: str, *, status: int | None = None, body: Any = None) -> None:
        super().__init__(f'{code}: {message}')
        self.code = code
        self.status = status
        self.body = body


@dataclass(frozen=True)
class ReceiptedChatResult:
    """Result of one correlated non-streaming chat completion + settlement receipt lookup."""
    http_status: int | None
    response_body: dict[str, Any] | None
    assistant_text: str | None
    error_code: str | None
    error_message: str | None
    elapsed_seconds: float
    journal_id: str
    operation_token: str
    operation_proof: str
    receipt_status_code: int | None
    receipt_evidence: dict[str, Any] | None


class GatewayClient:
    """Zero-dependency HTTP client for local Tiiny Gateway v0.8.4."""

    def __init__(
        self,
        *,
        base_url: str = 'http://127.0.0.1:8767',
        key_path: Path | None = DEFAULT_KEY_PATH,
        bearer_key: str | None = None,
        control_timeout_s: float = 20.0,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost') or not parsed.port:
            raise ValueError('GATEWAY_LOCAL_HTTP_ONLY')
        self.host = parsed.hostname
        self.port = parsed.port
        self.base_url = f'http://{self.host}:{self.port}'
        self.control_timeout_s = float(control_timeout_s)
        if bearer_key is not None:
            self._key = bearer_key.strip()
        elif key_path is not None:
            self._key = Path(key_path).read_text(encoding='utf-8').strip()
        else:
            raise ValueError('GATEWAY_KEY_REQUIRED')
        if not self._key:
            raise ValueError('GATEWAY_KEY_EMPTY')

    def __repr__(self) -> str:
        return f'GatewayClient(base_url={self.base_url!r}, key_loaded=True)'

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body_bytes: bytes | None = None,
        timeout_s: float | None = None,
        allow_statuses: tuple[int, ...] = (200,),
    ) -> tuple[int, dict[str, Any] | None, str]:
        hdrs: dict[str, str] = {
            'Authorization': f'Bearer {self._key}',
            'Accept': 'application/json',
            'Connection': 'close',
        }
        if headers:
            hdrs.update(headers)
        if body_bytes is not None:
            hdrs['Content-Length'] = str(len(body_bytes))
        elif method == 'POST':
            hdrs['Content-Length'] = '0'

        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout_s or self.control_timeout_s)
        try:
            conn.request(method, path, body=body_bytes if body_bytes is not None else (b'' if method == 'POST' else None), headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise GatewayError('RESPONSE_TOO_LARGE', f'{method} {path} exceeded {MAX_RESPONSE_BYTES} bytes', status=resp.status)
            text = raw.decode('utf-8', errors='replace')
            parsed: dict[str, Any] | None = None
            if text.strip():
                try:
                    val = json.loads(text)
                    if isinstance(val, dict):
                        parsed = val
                except ValueError:
                    parsed = None
            if resp.status not in allow_statuses:
                msg = text[:400]
                if isinstance(parsed, dict) and isinstance(parsed.get('error'), dict):
                    msg = str(parsed['error'].get('message') or msg)[:400]
                raise GatewayError('HTTP_STATUS_UNEXPECTED', f'{method} {path} returned {resp.status}: {msg}', status=resp.status, body=parsed)
            return resp.status, parsed, text
        except (OSError, http.client.HTTPException, socket.timeout) as exc:
            raise GatewayError('TRANSPORT_ERROR', f'{method} {path} failed: {type(exc).__name__}: {exc}') from None
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def health(self) -> dict[str, Any]:
        _, data, _ = self._request_json('GET', '/health')
        if not isinstance(data, dict):
            raise GatewayError('INVALID_JSON', 'GET /health returned non-object JSON')
        return data

    def catalog(self) -> dict[str, Any]:
        _, data, _ = self._request_json('GET', '/catalog')
        if not isinstance(data, dict):
            raise GatewayError('INVALID_JSON', 'GET /catalog returned non-object JSON')
        return data

    def models(self) -> dict[str, Any]:
        _, data, _ = self._request_json('GET', '/v1/models')
        if not isinstance(data, dict):
            raise GatewayError('INVALID_JSON', 'GET /v1/models returned non-object JSON')
        return data

    def settlement_contract(self) -> dict[str, Any]:
        _, data, _ = self._request_json(
            'GET',
            '/v1/tiiny/settlement-contract',
            headers={'X-Tiiny-Receipt-Version': '4'},
        )
        if not isinstance(data, dict):
            raise GatewayError('INVALID_JSON', 'GET /v1/tiiny/settlement-contract returned non-object JSON')
        return data

    def placement_contract(self) -> dict[str, Any]:
        _, data, _ = self._request_json('GET', '/v1/tiiny/placement-contract')
        if not isinstance(data, dict):
            raise GatewayError('INVALID_JSON', 'GET /v1/tiiny/placement-contract returned non-object JSON')
        return data

    def lookup_receipt(self, *, journal_id: str, operation_token: str, operation_proof: str) -> tuple[int, dict[str, Any] | None]:
        status, data, _ = self._request_json(
            'GET',
            '/v1/tiiny/settlement-receipt',
            headers={
                'X-Tiiny-Receipt-Version': '4',
                'X-Tiiny-Journal-Id': journal_id,
                'X-Tiiny-Operation-Id': operation_token,
                'X-Tiiny-Operation-Proof': operation_proof,
            },
            allow_statuses=(200, 404),
        )
        return status, data if status == 200 else None

    def acknowledge_receipt(
        self,
        *,
        journal_id: str,
        operation_token: str,
        operation_proof: str,
        receipt_sha256: str,
    ) -> dict[str, Any]:
        _, data, _ = self._request_json(
            'POST',
            '/v1/tiiny/settlement-ack',
            headers={
                'X-Tiiny-Receipt-Version': '4',
                'X-Tiiny-Journal-Id': journal_id,
                'X-Tiiny-Operation-Id': operation_token,
                'X-Tiiny-Operation-Proof': operation_proof,
                'X-Tiiny-Receipt-SHA256': receipt_sha256,
            },
            body_bytes=b'',
            allow_statuses=(200,),
        )
        if not isinstance(data, dict) or data.get('acknowledged') is not True:
            raise GatewayError('ACK_NOT_CONFIRMED', 'POST /v1/tiiny/settlement-ack did not confirm acknowledged=true', body=data)
        return data

    def wait_for_terminal_receipt(
        self,
        *,
        journal_id: str,
        operation_token: str,
        operation_proof: str,
        max_wait_s: float = 10.0,
    ) -> tuple[int | None, dict[str, Any] | None]:
        """Poll GET /v1/tiiny/settlement-receipt until terminal ('settled'/'cancelled') or bounded timeout.

        On real Tiiny Gateway v0.8.4, `forward_chat()` flushes the HTTP 200 completion body
        ~50-200 ms before `Q.enter.__exit__()` finishes `fsync`ing the settled receipt on disk.
        """
        deadline = time.monotonic() + max(0.0, float(max_wait_s))
        delay = 0.05
        last_status: int | None = None
        last_ev: dict[str, Any] | None = None
        while True:
            try:
                last_status, last_ev = self.lookup_receipt(
                    journal_id=journal_id,
                    operation_token=operation_token,
                    operation_proof=operation_proof,
                )
            except GatewayError:
                return last_status, last_ev
            if last_status != 200 or not isinstance(last_ev, dict):
                return last_status, last_ev
            if last_ev.get('status') in ('settled', 'cancelled'):
                return last_status, last_ev
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last_status, last_ev
            time.sleep(min(delay, remaining))
            delay = min(delay * 2.0, 0.25)

    def chat_completion_receipted(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        wire_fields: dict[str, Any],
        capability_revision: str,
        context_revision: str,
        declared_input_limit: int,
        journal_id: str,
        no_eviction: bool = True,
        temperature: float | None = 0.0,
        sampling_params: dict[str, Any] | None = None,
        timeout_s: float = 180.0,
        receipt_settle_wait_s: float = 15.0,
        operation_token: str | None = None,
        operation_proof: str | None = None,
    ) -> ReceiptedChatResult:
        """Execute ONE correlated non-streaming chat completion and wait for its terminal v4 receipt."""
        operation_token = operation_token or f'v1.{secrets.token_hex(16)}'
        operation_proof = operation_proof or f'p1.{secrets.token_hex(32)}'

        payload: dict[str, Any] = {
            'model': model,
            'messages': messages,
            'stream': False,
            'max_tokens': int(max_tokens),
        }
        if temperature is not None:
            payload['temperature'] = float(temperature)
        if sampling_params:
            for sk, sv in sampling_params.items():
                if sv is not None:
                    payload[sk] = sv
        for k, v in wire_fields.items():
            payload[k] = v

        body_bytes = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        headers = {
            'Content-Type': 'application/json',
            'X-Tiiny-Capability-Revision': capability_revision,
            'X-Tiiny-Context-Revision': f'v1.{context_revision}.{int(declared_input_limit)}',
            'X-Tiiny-Journal-Id': journal_id,
            'X-Tiiny-Operation-Id': operation_token,
            'X-Tiiny-Operation-Proof': operation_proof,
        }
        if no_eviction:
            headers['X-Tiiny-Placement-Policy'] = 'no-eviction-v1'

        t0 = time.monotonic()
        http_status: int | None = None
        resp_body: dict[str, Any] | None = None
        assistant_text: str | None = None
        err_code: str | None = None
        err_msg: str | None = None

        try:
            http_status, resp_body, raw_text = self._request_json(
                'POST',
                '/v1/chat/completions',
                headers=headers,
                body_bytes=body_bytes,
                timeout_s=timeout_s,
                allow_statuses=(200, 400, 403, 404, 409, 422, 429, 500, 502, 503, 504),
            )
            if http_status == 200 and isinstance(resp_body, dict):
                choices = resp_body.get('choices')
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    msg = choices[0].get('message')
                    if isinstance(msg, dict) and isinstance(msg.get('content'), str):
                        assistant_text = msg['content']
                if assistant_text is None:
                    err_code = 'EMPTY_OR_MALFORMED_COMPLETION'
                    err_msg = 'Gateway returned 200 without choices[0].message.content'
            else:
                err_code = f'HTTP_{http_status}'
                if isinstance(resp_body, dict) and isinstance(resp_body.get('error'), dict):
                    err_msg = str(resp_body['error'].get('message') or raw_text)[:400]
                else:
                    err_msg = raw_text[:400]
        except GatewayError as exc:
            err_code = exc.code
            err_msg = str(exc)

        elapsed = round(time.monotonic() - t0, 3)

        # Always wait briefly for Q.enter.__exit__() settlement commit so terminal receipts are cleanly observed
        r_status, r_evidence = self.wait_for_terminal_receipt(
            journal_id=journal_id,
            operation_token=operation_token,
            operation_proof=operation_proof,
            max_wait_s=receipt_settle_wait_s,
        )

        return ReceiptedChatResult(
            http_status=http_status,
            response_body=resp_body,
            assistant_text=assistant_text,
            error_code=err_code,
            error_message=err_msg,
            elapsed_seconds=elapsed,
            journal_id=journal_id,
            operation_token=operation_token,
            operation_proof=operation_proof,
            receipt_status_code=r_status,
            receipt_evidence=r_evidence,
        )
