"""Ephemeral view of the existing Gateway catalogue, never an admission grant."""
import copy
import json
import re

HEX = re.compile(r'[0-9a-f]{64}\Z')

def require(ok, reason):
    if not ok:
        raise ValueError(reason)

def digest_ok(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None

def positive(value):
    return type(value) is int and value > 0

class Projection:
    def __init__(self, catalogue, listing):
        require(type(catalogue) is dict and type(listing) is dict, 'CATALOG_SHAPE')
        caps = catalogue.get('tiiny_capabilities', {})
        require(type(caps) is dict and caps.get('schema') == 1 and caps.get('source') == 'live_management' and caps.get('execution_authorized') is False and caps.get('requires_fresh_admission') is True and digest_ok(caps.get('revision')), 'CATALOG_CONTRACT')
        require(type(caps.get('models')) is dict and listing.get('object') == 'list' and type(listing.get('data')) is list, 'CATALOG_ROWS')
        self._caps = copy.deepcopy(caps['models'])
        self._chat = {}
        for row in listing['data']:
            require(type(row) is dict and type(row.get('id')) is str and row['id'] and row['id'] not in self._chat, 'CHAT_IDENTITY')
            self._chat[row['id']] = copy.deepcopy(row)
        for model, cap in self._caps.items():
            require(type(model) is str and model and type(cap) is dict and cap.get('model') == model and cap.get('schema') == 1 and cap.get('execution_authorized') is False and cap.get('requires_fresh_admission') is True and digest_ok(cap.get('revision')) and type(cap.get('routes')) is list and all(type(r) is str for r in cap['routes']), 'MODEL_CAPABILITY_CONTRACT')
        self.revision = caps['revision']
    def inventory(self):
        return copy.deepcopy(self._caps)
    def chat_ids(self):
        return sorted(m for m in self._chat if m in self._caps and self._caps[m].get('installed_ready') is True and 'text' in self._caps[m]['routes'])
    def context(self, model):
        require(model in self.chat_ids(), 'EXACT_CHAT_MODEL_UNAVAILABLE')
        marker = self._chat[model].get('tiiny_context')
        require(type(marker) is dict and marker.get('schema') == 1 and marker.get('model_id') == model and marker.get('state') == 'DECLARED' and marker.get('execution_authorized') is False and marker.get('binding_schema') == 1 and digest_ok(marker.get('binding_revision')) and positive(marker.get('declared_tokens')), 'CONTEXT_UNCONFIRMED')
        window = marker['declared_tokens']
        limits = [window]
        for key in ('management_reported_input_limit_tokens', 'openai_reported_input_limit_tokens'):
            if key in marker:
                require(positive(marker[key]), 'INPUT_LIMIT_UNCONFIRMED')
                limits.append(marker[key])
        return window, min(limits), marker['binding_revision']
    def plan(self, model, task, thinking, output, *, sampling=None):
        window, input_limit, context_rev = self.context(model)
        cap = self._caps[model]
        require(task in ('text', 'tool_use') and task in cap['routes'], 'TASK_ROUTE_UNAVAILABLE')
        require(positive(output) and output < window, 'OUTPUT_RESERVATION_INVALID')
        modes = cap.get('thinking', {}).get('resolved_modes', {})
        require(type(modes) is dict and type(modes.get(thinking)) is dict, 'THINKING_UNCONFIRMED')
        fields = modes[thinking].get('wire_fields')
        require(type(fields) is dict and set(fields) <= {'reasoning_effort','reasoning','chat_template_kwargs'}, 'THINKING_WIRE_UNCONFIRMED')
        # Current Gateway declarations do not attest per-model sampling support/ranges.
        # Do not mistake numeric syntax validation for capability evidence.
        require(sampling is None or sampling == {}, 'SAMPLING_CAPABILITY_UNQUALIFIED')
        return {'model':model,'task':task,'thinking':thinking,'wire_fields':copy.deepcopy(fields),'max_output':output,'input_budget':min(window-output,input_limit),'context_revision':context_rev,'capability_revision':cap['revision'],'catalogue_revision':self.revision,'execution_authorized':False}
