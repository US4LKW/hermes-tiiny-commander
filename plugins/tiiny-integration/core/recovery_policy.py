"""Task-scoped model recovery policy; no admission, persistent writes or dispatch.
The caller supplies provenance and the existing resource selector. Catalogue
membership is not residency. Unknown provenance or evidence fails closed.
"""
from dataclasses import dataclass, asdict
import hashlib,json,re
from projection import Projection

ID=re.compile(r'[A-Za-z0-9_.:-]+(?:/[A-Za-z0-9_.:-]+)*\Z')
MODE=re.compile(r'(?:off|on|default|level:[A-Za-z0-9_-]{1,64})\Z')
HEX=re.compile(r'[0-9a-f]{64}\Z')

def need(ok,reason):
    if not ok: raise ValueError(reason)

def mid(value):
    return type(value) is str and len(value)<=240 and ID.fullmatch(value) is not None and all(x not in ('.','..') for x in value.split('/'))

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

@dataclass(frozen=True)
class Intent:
    provenance: str  # explicit, inherited, unknown; supplied by native seam, never inferred from names
    policy: str
    preferred: str | None = None
    explicit: str | None = None
    pinned: str | None = None
    thinking: str = 'off'
    task: str = 'text'
    role: str = 'general'
    minimum_context: int = 8192
    restore_preference: bool = True
    previous_effective: str | None = None  # current preference generation only, trusted task controller
    def __post_init__(self):
        need(self.provenance in ('explicit','inherited','unknown') and self.policy in ('strict','preferred','automatic'),'INVALID_POLICY')
        need(all(v is None or mid(v) for v in (self.preferred,self.explicit,self.pinned,self.previous_effective)),'INVALID_MODEL_ID')
        need(self.provenance!='explicit' or self.explicit is not None,'EXPLICIT_MODEL_REQUIRED')
        need(self.provenance!='inherited' or self.explicit is None,'INHERITED_MODEL_CONFLICT')
        need(type(self.thinking) is str and MODE.fullmatch(self.thinking) and self.thinking not in ('level:off','level:none','level:auto','level:default'),'INVALID_THINKING')
        need(self.task in ('text','tool_use') and type(self.role) is str and re.fullmatch('[a-z][a-z0-9_]{0,63}',self.role) is not None,'INVALID_TASK')
        need(type(self.minimum_context) is int and 0<self.minimum_context<=10**9 and type(self.restore_preference) is bool,'INVALID_CONTEXT_OR_RESTORE')

class Inventory:
    """One complete read of native /catalog plus /v1/models. No durable cache."""
    def __init__(self,cat,listing):
        p=Projection(cat,listing); caps=p.inventory(); raw=cat.get('installed')
        need(type(raw) is list,'INSTALLED_ROWS_UNCONFIRMED'); rows={}
        for row in raw:
            need(type(row) is dict,'INSTALLED_ROW_INVALID'); key=row.get('model_id') or row.get('id')
            need(mid(key) and key not in rows,'INSTALLED_ID_AMBIGUOUS');rows[key]=row
        need(set(rows)==set(caps),'INSTALLED_CAPABILITY_SCOPE')
        for key,row in rows.items():
            need(row.get('status')==caps[key].get('status') and caps[key].get('installed_ready') is (row.get('status') in ('running','downloaded','stopped')),'INSTALLED_STATUS_DRIFT')
        listed=set(x['id'] for x in listing['data']); ready=set(p.chat_ids())
        need(listed==ready and ready=={m for m,c in caps.items() if c['installed_ready'] and 'text' in c['routes']},'CHAT_CATALOGUE_DRIFT')
        self.raw=raw;self.rows=rows;self.caps=caps;self.projection=p
        self.revision=p.revision
        # Context and per-model capability evidence; no popularity or wall-clock timestamp.
        self.facts={m:{'status':c['status'],'revision':c['revision'],'context':None} for m,c in caps.items()}
        for m in sorted(ready):
            try:self.facts[m]['context']=list(p.context(m))
            except ValueError:pass
        self.signature=digest(self.facts)
    def compatible(self,model,intent):
        if model not in self.rows:return 'MODEL_NOT_INSTALLED'
        c=self.caps[model];f=self.facts[model]
        if c['installed_ready'] is not True:return 'MODEL_NOT_READY'
        if intent.task not in c['routes']:return 'TASK_ROUTE_UNAVAILABLE'
        if f['context'] is None or f['context'][1]<intent.minimum_context:return 'CONTEXT_UNCONFIRMED_OR_INSUFFICIENT'
        if not isinstance(c.get('thinking',{}).get('resolved_modes',{}).get(intent.thinking),dict):return 'THINKING_MODE_UNAVAILABLE'
        return None
    def controls(self):
        return {m:sorted(c.get('thinking',{}).get('resolved_modes',{})) for m,c in self.caps.items() if c['installed_ready'] and 'text' in c['routes']}

def decide(intent,first,second,rank):
    """One ranker call at most. Ranker is the existing trusted owner selector.
    No fallback for temporary unavailability or explicit/pinned requests.
    Results are proposals; they must never be replayed as dispatch authority.
    """
    result={'intent_sha256':digest(asdict(intent)),'preferred_model':intent.preferred,'effective_model':None,'task_model':intent.pinned,'thinking':intent.thinking,'execution_authorized':False,'requires_fresh_admission':True,'persistent_selection_changed':False,'ranker_calls':0}
    def finish(state,reason,**extra):return {**result,'state':state,'reason':reason,**extra}
    if intent.provenance=='unknown':return finish('HOLD','MODEL_SELECTION_PROVENANCE_UNKNOWN')
    if intent.pinned and intent.explicit and intent.pinned!=intent.explicit:return finish('HOLD','TASK_MODEL_PIN_CONFLICT')
    if first.signature!=second.signature:return finish('HOLD','INVENTORY_CHANGED_DURING_OBSERVATION')
    inv=second; exact=intent.pinned or intent.explicit; recovery=False
    if exact is None and intent.policy=='strict':
        exact=intent.preferred
        if exact is None:return finish('HOLD','STRICT_MODEL_REQUIRED')
    if exact is None and intent.policy=='preferred':
        if not intent.restore_preference and intent.previous_effective in inv.rows:exact=intent.previous_effective
        elif intent.preferred in inv.rows:exact=intent.preferred
        else:recovery=intent.preferred is not None
    if exact:
        reason=inv.compatible(exact,intent)
        if reason:return finish('HOLD',reason,requested_model=exact)
    eligible={m for m in inv.rows if inv.compatible(m,intent) is None and (exact is None or m==exact)}
    if not eligible:return finish('HOLD','NO_COMPATIBLE_MODEL')
    result['ranker_calls']=1
    try:r=rank(exact,frozenset(inv.rows)-eligible)
    except (ValueError,RuntimeError,OSError,TimeoutError):return finish('HOLD','RESOURCE_OBSERVATION_UNAVAILABLE')
    need(type(r) is dict and r.get('execution_authorized') is False and r.get('requires_fresh_admission') is True and r.get('model_transitions_requested')==0 and type(r.get('candidates')) is list,'RANKER_CONTRACT')
    seen=set()
    for row in r['candidates']:
        need(type(row) is dict and row.get('model') in eligible and row['model'] not in seen and row.get('thinking')==intent.thinking and row.get('placement') in ('resident','load_preview') and row.get('eviction_preview') is None,'RANKER_CANDIDATE_SCOPE')
        seen.add(row['model'])
    if not r['candidates']:return finish('HOLD','NO_RESOURCE_ELIGIBLE_MODEL',rejected=r.get('rejected',{}))
    candidate=r['candidates'][0];m=candidate['model'];f=inv.facts[m]
    return finish('PROPOSED','PREFERRED_MODEL_ABSENT_FROM_AVAILABLE_INVENTORY' if recovery else 'EXACT_OR_POLICY_SELECTION',effective_model=m,inventory_signature=inv.signature,capability_revision=f['revision'],context_binding=f['context'],placement=candidate['placement'],quality_evidence_available=r.get('quality_evidence_available',False),notice_required=recovery,selected_wire_fields=candidate.get('wire_fields'))

def revalidate(intent,proposal,current):
    """Relevant facts only: a benign unrelated catalogue refresh need not invalidate.
    Actual resource/admission and request binding always remain external gates.
    """
    if proposal.get('state')!='PROPOSED' or proposal.get('intent_sha256')!=digest(asdict(intent)):return False
    m=proposal.get('effective_model');f=current.facts.get(m)
    if not f or current.compatible(m,intent) is not None:return False
    if proposal.get('reason')=='PREFERRED_MODEL_ABSENT_FROM_AVAILABLE_INVENTORY' and intent.preferred in current.rows:return False
    return f['revision']==proposal.get('capability_revision') and f['context']==proposal.get('context_binding')
