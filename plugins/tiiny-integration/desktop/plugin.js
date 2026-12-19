/**
 * Native Hermes WebApp & Desktop plugin UI for Tiiny Pocket Lab (v2.0.0).
 *
 * Loaded automatically by Hermes WebApp & Desktop runtime-loader using the
 * official `@hermes/plugin-sdk` + React singletons (zero core patches).
 * Talks to `plugins/tiiny-integration/dashboard/plugin_api.py` through the
 * namespace-scoped `ctx.rest('/...')` door (`/api/plugins/tiiny-integration/*`).
 */

import {
  Badge,
  Button,
  cn,
  Codicon,
  host,
  Input,
  PALETTE_AREA,
  ROUTES_AREA,
  SegmentedControl,
  SIDEBAR_NAV_AREA,
  STATUSBAR_AREAS,
  StatusDot,
  Switch,
  Tip,
  useQuery,
  useQueryClient
} from '@hermes/plugin-sdk'
import { useCallback, useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = 'tiiny-integration'
const STATUS_KEY = ['tiiny-integration', 'status']
const MODELS_KEY = ['tiiny-integration', 'models']

function numOrNull(v) {
  if (v === '' || v === null || v === undefined) return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function intOrNull(v) {
  if (v === '' || v === null || v === undefined) return null
  const n = parseInt(String(v), 10)
  return Number.isFinite(n) ? n : null
}

function errText(err) {
  if (!err) return 'Unknown error'
  if (typeof err === 'string') return err
  if (err.detail) return String(err.detail)
  if (err.message) return String(err.message)
  return String(err)
}

function TiinyStatusPill({ rest }) {
  const { data: status } = useQuery({
    queryKey: STATUS_KEY,
    queryFn: () => rest('/status'),
    refetchInterval: 30_000,
    retry: 1
  })

  if (!status || !status.ok) return null

  const gw = status.gateway_health || {}
  const alloc = Math.round(gw.resident_allocated_percent || 0)
  const limit = Math.round(gw.npu_limit_percent || 95)
  const resList = (status.resident_models || []).join(', ') || 'none'
  const defModel = status.default_model || 'unset'
  const tone = gw.ok ? (alloc >= limit - 5 ? 'warning' : 'success') : 'error'

  return jsx(Tip, {
    label: `Tiiny Pocket Lab · NPU ${alloc}% / ${limit}% · Resident: ${resList} · Default: ${defModel} (click to open)`,
    children: jsxs('button', {
      type: 'button',
      onClick: () => host.navigate('/tiiny'),
      className: cn(
        'inline-flex h-full items-center gap-1.5 rounded-none px-2 text-[0.6875rem] tabular-nums transition-colors',
        'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
      ),
      children: [
        jsx(StatusDot, { tone, size: 'sm' }),
        jsx(Codicon, { name: 'server', size: '0.7rem' }),
        jsx('span', { children: `Tiiny NPU ${alloc}%` })
      ]
    })
  })
}

function FieldLabel({ children }) {
  return jsx('label', {
    className: 'block text-xs font-medium text-(--ui-text-secondary) mb-1',
    children
  })
}

function SectionCard({ children, className }) {
  return jsx('div', {
    className: cn('rounded-xl border border-(--ui-border) bg-(--ui-surface) p-4 shadow-xs', className),
    children
  })
}

function TiinyLabPage({ rest }) {
  const queryClient = useQueryClient()
  const [filter, setFilter] = useState('text')
  const [notice, setNotice] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState({})
  const [chatLimitInput, setChatLimitInput] = useState('95')
  const [imageLimitInput, setImageLimitInput] = useState('85')
  const [imageTimeoutInput, setImageTimeoutInput] = useState('1500')
  const [toolTimeoutInput, setToolTimeoutInput] = useState('1800')

  const statusQuery = useQuery({
    queryKey: STATUS_KEY,
    queryFn: () => rest('/status'),
    refetchInterval: 30_000
  })

  const modelsQuery = useQuery({
    queryKey: MODELS_KEY,
    queryFn: () => rest('/models'),
    refetchInterval: 30_000
  })

  const status = statusQuery.data || null
  const models = (modelsQuery.data && modelsQuery.data.models) || []
  const loading = statusQuery.isFetching || modelsQuery.isFetching

  useEffect(() => {
    if (!status || !status.ok) return
    const lims = status.npu_limits || {}
    const gwh = status.gateway_health || {}
    const cLim = lims.chat_limit_percent !== undefined ? lims.chat_limit_percent : (gwh.npu_limit_percent ?? 95)
    const iLim = lims.image_limit_percent !== undefined ? lims.image_limit_percent : (gwh.image_npu_limit_percent ?? 85)
    setChatLimitInput(String(cLim))
    setImageLimitInput(String(iLim))
    const tos = status.timeouts || {}
    const iTo = tos.image_generation_timeout_seconds !== undefined ? tos.image_generation_timeout_seconds : (gwh.image_timeout_seconds ?? 1500)
    const tTo = tos.hermes_tool_timeout_seconds !== undefined ? tos.hermes_tool_timeout_seconds : 1800
    setImageTimeoutInput(String(iTo))
    setToolTimeoutInput(String(tTo))
  }, [status])

  const reload = useCallback(() => {
    setError(null)
    queryClient.invalidateQueries({ queryKey: STATUS_KEY })
    queryClient.invalidateQueries({ queryKey: MODELS_KEY })
  }, [queryClient])

  const postAction = useCallback(async (path, body, onSuccess) => {
    setBusy(true)
    setError(null)
    try {
      const res = await rest(path, { method: 'POST', body: body || {} })
      if (onSuccess) onSuccess(res)
      reload()
    } catch (err) {
      setError(errText(err))
    } finally {
      setBusy(false)
    }
  }, [rest, reload])

  function openEditor(model) {
    const p = model.profile || {}
    setEditing(model.model_id)
    setForm({
      temperature: p.temperature !== undefined ? String(p.temperature) : '',
      top_p: p.top_p !== undefined ? String(p.top_p) : '',
      min_p: p.min_p !== undefined ? String(p.min_p) : '',
      top_k: p.top_k !== undefined ? String(p.top_k) : '',
      presence_penalty: p.presence_penalty !== undefined ? String(p.presence_penalty) : '',
      frequency_penalty: p.frequency_penalty !== undefined ? String(p.frequency_penalty) : '',
      repetition_penalty: p.repetition_penalty !== undefined ? String(p.repetition_penalty) : '',
      max_tokens: p.max_tokens !== undefined ? String(p.max_tokens) : '',
      seed: p.seed !== undefined ? String(p.seed) : '',
      default_thinking: p.default_thinking || '',
      notes: p.notes || ''
    })
    setNotice(null)
  }

  function saveProfile(modelId) {
    const payload = {
      model_id: modelId,
      temperature: numOrNull(form.temperature),
      top_p: numOrNull(form.top_p),
      min_p: numOrNull(form.min_p),
      top_k: intOrNull(form.top_k),
      presence_penalty: numOrNull(form.presence_penalty),
      frequency_penalty: numOrNull(form.frequency_penalty),
      repetition_penalty: numOrNull(form.repetition_penalty),
      max_tokens: intOrNull(form.max_tokens),
      seed: intOrNull(form.seed),
      default_thinking: form.default_thinking || null,
      notes: form.notes || null
    }
    postAction('/profiles', payload, () => {
      setNotice(`Saved validated profile for ${modelId} (active immediately across all Hermes chats).`)
      setEditing(null)
    })
  }

  function applyPreset(modelId) {
    postAction('/profiles/preset', { model_id: modelId }, () => {
      setNotice(`Applied recommended preset for ${modelId} (active immediately via llm_request middleware).`)
      setEditing(null)
    })
  }

  function resetProfile(modelId) {
    postAction('/profiles/reset', { model_id: modelId }, () => {
      setNotice(`Reset profile for ${modelId} to TiinyOS defaults.`)
      setEditing(null)
    })
  }

  function switchMode(newMode) {
    postAction('/mode', { residency_mode: newMode }, () => {
      const label = newMode === 'single_model'
        ? 'Single-Model Only (unloads idle models before loading target for max NPU speed)'
        : 'Multi-Model Fit (default: keeps models resident while NPU headroom permits)'
      setNotice(`NPU residency mode switched to: ${label}`)
    })
  }

  function saveNpuLimits(resetFlag) {
    const payload = resetFlag
      ? { reset: true }
      : {
          chat_limit_percent: numOrNull(chatLimitInput),
          image_limit_percent: numOrNull(imageLimitInput)
        }
    if (!resetFlag && (payload.chat_limit_percent === null || payload.image_limit_percent === null)) {
      setError('Enter valid numbers between 50 and 100 for both Chat and Image NPU limits.')
      return
    }
    postAction('/limits', payload, res => {
      setNotice(`NPU limits updated (Chat: ${res.chat_limit_percent}% / Image: ${res.image_limit_percent}%) — active immediately.`)
    })
  }

  function saveTimeouts(resetFlag) {
    const payload = resetFlag
      ? { reset: true }
      : {
          image_generation_timeout_seconds: intOrNull(imageTimeoutInput),
          hermes_tool_timeout_seconds: intOrNull(toolTimeoutInput)
        }
    if (!resetFlag && (payload.image_generation_timeout_seconds === null || payload.hermes_tool_timeout_seconds === null)) {
      setError('Enter valid integer seconds (Image: 120–3600s, Hermes Tool: 180–3600s, Tool >= Image).')
      return
    }
    postAction('/timeouts', payload, res => {
      setNotice(`Timeouts updated (Image: ${res.image_generation_timeout_seconds}s / Hermes Tool: ${res.hermes_tool_timeout_seconds}s) — active immediately.`)
    })
  }

  function setDefaultModel(modelId) {
    if (!modelId) return
    postAction('/default-model', { model_id: modelId }, res => {
      setNotice(`Default chat model set to ${res.default_model} — new WebApp & TUI chats will start with this model.`)
    })
  }

  function toggleRememberLastChat(nextVal) {
    postAction('/default-model', { remember_last_chat_model: Boolean(nextVal) }, res => {
      const msg = res.remember_last_chat_model
        ? 'ON — switching models in a primary chat automatically updates Default.'
        : 'OFF — Default stays pinned to the model selected here for every new chat.'
      setNotice(`Auto-remember last chat model: ${msg}`)
    })
  }

  function runSync(applyFlag) {
    postAction('/sync', { apply: applyFlag }, res => {
      setNotice(`Config sync (${applyFlag ? 'APPLIED' : 'DRY-RUN'}): ${res.status} (dead=${res.confirmed_dead_count}, modified=${res.modified})`)
    })
  }

  const gw = (status && status.gateway_health) || {}
  const ch = (status && status.config_health) || {}
  const residencyMode = (status && status.residency_mode) || 'multi_fit'
  const defaultModel = (status && status.default_model) || ''
  const rememberLastChat = status && status.remember_last_chat_model !== undefined ? Boolean(status.remember_last_chat_model) : true

  const chatModels = models.filter(m => {
    const r = m.routes || []
    return m.installed_ready && r.includes('text') && !r.includes('prompt_enhance')
  })
  const imageModels = models.filter(m => (m.routes || []).includes('image_generate'))
  const hasDefaultInList = chatModels.some(m => m.model_id === defaultModel)

  const filtered = models.filter(m => {
    if (filter === 'all') return true
    return (m.routes || []).includes(filter)
  })

  const allocPct = Math.min(100, Math.max(0, Number(gw.resident_allocated_percent || 0)))
  const limitPct = Number(gw.npu_limit_percent || 95)
  const loadErr = statusQuery.error || modelsQuery.error
  const displayError = error || (loadErr ? errText(loadErr) : null) || (status && status.ok === false ? (status.error || 'Tiiny Gateway unavailable') : null)

  return jsx('div', {
    className: 'h-full overflow-y-auto',
    children: jsxs('div', {
      className: 'mx-auto max-w-5xl space-y-4 p-5 pb-12',
      children: [
        // Header
        jsxs('div', {
          className: 'flex flex-wrap items-start justify-between gap-3',
          children: [
            jsxs('div', {
              className: 'space-y-1',
              children: [
                jsxs('div', {
                  className: 'flex flex-wrap items-center gap-2',
                  children: [
                    jsx(Codicon, { name: 'server', size: '1.1rem' }),
                    jsx('h1', { className: 'text-xl font-semibold tracking-tight', children: 'Tiiny Pocket Lab' }),
                    jsx(Badge, { variant: 'outline', children: 'Native WebApp' }),
                    jsx(Badge, { variant: 'secondary', children: 'llm_request Middleware Active' })
                  ]
                }),
                jsx('p', {
                  className: 'text-xs text-(--ui-text-secondary)',
                  children: 'Live NPU residency, Default chat model, timeouts, and per-model sampling/Thinking profiles for Hermes WebApp, Desktop, TUI & subagents.'
                })
              ]
            }),
            jsxs('div', {
              className: 'flex flex-wrap items-center gap-2',
              children: [
                jsx(Button, { variant: 'outline', size: 'sm', disabled: loading || busy, onClick: reload, children: loading ? 'Refreshing…' : 'Refresh' }),
                jsx(Button, { variant: 'outline', size: 'sm', disabled: busy, onClick: () => runSync(false), children: 'Dry-Run Sync' }),
                jsx(Button, { size: 'sm', disabled: busy, onClick: () => runSync(true), children: 'Sync Models & Capabilities' })
              ]
            })
          ]
        }),

        // Alerts
        displayError ? jsxs('div', {
          className: 'flex items-center justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive',
          children: [
            jsx('span', { children: displayError }),
            error ? jsx(Button, { variant: 'ghost', size: 'sm', onClick: () => setError(null), children: 'Dismiss' }) : null
          ]
        }) : null,

        notice ? jsxs('div', {
          className: 'flex items-center justify-between gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-sm',
          children: [
            jsx('span', { children: notice }),
            jsx(Button, { variant: 'ghost', size: 'sm', onClick: () => setNotice(null), children: 'Dismiss' })
          ]
        }) : null,

        // Top Global Controls Card (zero scrolling needed)
        status && status.ok ? jsxs(SectionCard, {
          className: 'space-y-4',
          children: [
            // Gateway header + NPU Mode segmented switch
            jsxs('div', {
              className: 'flex flex-wrap items-center justify-between gap-3',
              children: [
                jsxs('div', {
                  className: 'flex items-center gap-2',
                  children: [
                    jsx(StatusDot, { tone: gw.ok ? 'success' : 'error', size: 'sm' }),
                    jsx('span', { className: 'text-sm font-semibold', children: `Tiiny Gateway v${gw.version || '?'}` }),
                    jsx(Badge, { variant: gw.ok ? 'default' : 'destructive', children: gw.ok ? `IDLE / OK (${gw.phase || 'idle'})` : 'UNHEALTHY' })
                  ]
                }),
                jsxs('div', {
                  className: 'flex items-center gap-2',
                  children: [
                    jsx('span', { className: 'text-xs text-(--ui-text-secondary)', children: 'NPU Mode:' }),
                    jsx(SegmentedControl, {
                      value: residencyMode,
                      onChange: val => { if (!busy && val !== residencyMode) switchMode(val) },
                      options: [
                        { id: 'multi_fit', label: 'Multi-Model Fit' },
                        { id: 'single_model', label: 'Single-Model Only' }
                      ]
                    })
                  ]
                })
              ]
            }),

            // Telemetry grid
            jsxs('div', {
              className: 'grid grid-cols-1 gap-4 md:grid-cols-3 text-sm',
              children: [
                jsxs('div', {
                  className: 'space-y-1.5',
                  children: [
                    jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: 'NPU Allocation' }),
                    jsx('div', {
                      className: 'font-medium tabular-nums',
                      children: `${allocPct}% / ${limitPct}% chat (${gw.image_npu_limit_percent ?? 85}% image · ${gw.available_headroom_percent ?? 0}% free)`
                    }),
                    jsx('div', {
                      className: 'h-1.5 w-full overflow-hidden rounded-full bg-(--ui-border)',
                      children: jsx('div', {
                        className: cn('h-full rounded-full transition-all', allocPct >= limitPct - 5 ? 'bg-amber-500' : 'bg-emerald-500'),
                        style: { width: `${allocPct}%` }
                      })
                    })
                  ]
                }),
                jsxs('div', {
                  children: [
                    jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: 'Resident Models on NPU' }),
                    jsx('div', { className: 'font-mono text-xs mt-1 break-all', children: (status.resident_models || []).join(', ') || 'none' })
                  ]
                }),
                jsxs('div', {
                  children: [
                    jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: 'Config Health' }),
                    jsx('div', {
                      className: 'font-medium mt-0.5',
                      children: `${ch.status || 'unchecked'} (dead=${ch.confirmed_dead_count || 0}, profiles=${status.saved_profiles_count || 0})`
                    })
                  ]
                })
              ]
            }),

            // Default Chat Model + Remember Last Chat Switch
            jsxs('div', {
              className: 'border-t border-(--ui-border) pt-3 flex flex-wrap items-end justify-between gap-4',
              children: [
                jsxs('div', {
                  className: 'min-w-[260px] flex-1 max-w-md',
                  children: [
                    jsx(FieldLabel, { children: 'Default Chat Model (new chats)' }),
                    jsxs('select', {
                      className: 'w-full rounded-md border border-(--ui-border) bg-background px-2.5 py-1.5 text-sm font-mono text-foreground focus:outline-none focus:ring-2 focus:ring-ring',
                      disabled: busy || chatModels.length === 0,
                      value: defaultModel,
                      onChange: e => setDefaultModel(e.target.value),
                      children: [
                        !defaultModel ? jsx('option', { value: '', children: '(Select default chat model)' }) : null,
                        defaultModel && !hasDefaultInList ? jsx('option', { value: defaultModel, children: `${defaultModel} (not installed)` }) : null,
                        chatModels.map(cm => jsx('option', {
                          key: cm.model_id,
                          value: cm.model_id,
                          children: cm.model_id + (cm.resident ? ' [RUNNING]' : '')
                        }))
                      ]
                    })
                  ]
                }),
                jsxs('div', {
                  className: 'flex items-center gap-3 rounded-lg border border-(--ui-border) px-3 py-2',
                  children: [
                    jsx(Switch, {
                      checked: rememberLastChat,
                      disabled: busy,
                      onCheckedChange: val => toggleRememberLastChat(val)
                    }),
                    jsxs('div', {
                      className: 'text-xs',
                      children: [
                        jsx('div', {
                          className: 'font-medium',
                          children: rememberLastChat ? 'Remember Last Chat: ON' : 'Remember Last Chat: OFF'
                        }),
                        jsx('div', {
                          className: 'text-(--ui-text-secondary)',
                          children: rememberLastChat
                            ? 'Primary chat model switches update Default automatically (subagents ignored).'
                            : 'Pinned — new chats always open with the Default model selected here.'
                        })
                      ]
                    })
                  ]
                })
              ]
            }),

            // NPU Limits row
            jsxs('div', {
              className: 'border-t border-(--ui-border) pt-3 flex flex-wrap items-end gap-3',
              children: [
                jsxs('div', {
                  className: 'w-44',
                  children: [
                    jsx(FieldLabel, { children: 'Chat NPU Limit (50–100%)' }),
                    jsx(Input, {
                      type: 'number',
                      min: 50,
                      max: 100,
                      step: 1,
                      disabled: busy,
                      value: chatLimitInput,
                      onChange: e => setChatLimitInput(e.target.value)
                    })
                  ]
                }),
                jsxs('div', {
                  className: 'w-44',
                  children: [
                    jsx(FieldLabel, { children: 'Image NPU Limit (50–100%)' }),
                    jsx(Input, {
                      type: 'number',
                      min: 50,
                      max: 100,
                      step: 1,
                      disabled: busy,
                      value: imageLimitInput,
                      onChange: e => setImageLimitInput(e.target.value)
                    })
                  ]
                }),
                jsx(Button, { size: 'sm', disabled: busy, onClick: () => saveNpuLimits(false), children: 'Apply NPU Limits' }),
                jsx(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: () => saveNpuLimits(true), children: 'Defaults (95% / 85%)' }),
                jsx('span', { className: 'text-xs text-(--ui-text-secondary)', children: 'Active immediately without restart. Keep ≥15% headroom for image models.' })
              ]
            }),

            // Timeouts row
            jsxs('div', {
              className: 'border-t border-(--ui-border) pt-3 flex flex-wrap items-end gap-3',
              children: [
                jsxs('div', {
                  className: 'w-48',
                  children: [
                    jsx(FieldLabel, { children: 'Image Gen Timeout (120–3600s)' }),
                    jsx(Input, {
                      type: 'number',
                      min: 120,
                      max: 3600,
                      step: 30,
                      disabled: busy,
                      value: imageTimeoutInput,
                      onChange: e => setImageTimeoutInput(e.target.value)
                    })
                  ]
                }),
                jsxs('div', {
                  className: 'w-48',
                  children: [
                    jsx(FieldLabel, { children: 'Hermes Tool Timeout (180–3600s)' }),
                    jsx(Input, {
                      type: 'number',
                      min: 180,
                      max: 3600,
                      step: 30,
                      disabled: busy,
                      value: toolTimeoutInput,
                      onChange: e => setToolTimeoutInput(e.target.value)
                    })
                  ]
                }),
                jsx(Button, { size: 'sm', disabled: busy, onClick: () => saveTimeouts(false), children: 'Apply Timeouts' }),
                jsx(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: () => saveTimeouts(true), children: 'Defaults (1500s / 1800s)' }),
                jsx('span', { className: 'text-xs text-(--ui-text-secondary)', children: 'Active immediately. Allows slow 2K local NPU renders; Stop cancels in ~1s.' })
              ]
            })
          ]
        }) : null,

        // Model filter tabs
        jsxs('div', {
          className: 'flex items-center justify-between gap-2 flex-wrap',
          children: [
            jsx(SegmentedControl, {
              value: filter,
              onChange: setFilter,
              options: [
                { id: 'text', label: `Chat Models (${chatModels.length})` },
                { id: 'image_generate', label: `Image Models (${imageModels.length})` },
                { id: 'all', label: `All (${models.length})` }
              ]
            }),
            jsx('span', {
              className: 'text-xs text-(--ui-text-secondary)',
              children: `Showing ${filtered.length} installed model(s)`
            })
          ]
        }),

        // Model cards
        jsx('div', {
          className: 'space-y-3',
          children: filtered.map(m => {
            const isEditing = editing === m.model_id
            const routesArr = m.routes || []
            const isChat = routesArr.includes('text')
            const isPrimaryChat = isChat && !routesArr.includes('prompt_enhance')
            const isDefault = Boolean(isPrimaryChat && defaultModel && m.model_id === defaultModel)
            const ctxStr = m.declared_input_limit ? `${Math.round(m.declared_input_limit / 1024)}K` : '-'
            const npuStr = m.npu_usage !== null && m.npu_usage !== undefined ? `${m.npu_usage}% NPU` : '-'

            return jsxs(SectionCard, {
              key: m.model_id,
              className: cn('space-y-3', isDefault && 'ring-1 ring-emerald-500/40'),
              children: [
                jsxs('div', {
                  className: 'flex items-start justify-between gap-3 flex-wrap',
                  children: [
                    jsxs('div', {
                      className: 'space-y-1 min-w-0',
                      children: [
                        jsxs('div', {
                          className: 'font-mono text-sm font-semibold flex items-center gap-2 flex-wrap',
                          children: [
                            jsx('span', { children: m.model_id }),
                            isDefault ? jsx(Badge, { variant: 'default', children: 'DEFAULT' }) : null,
                            m.resident ? jsx(Badge, { variant: 'default', children: 'RUNNING' }) : jsx(Badge, { variant: 'secondary', children: m.status }),
                            m.profile ? jsx(Badge, { variant: 'outline', children: 'Custom Profile' }) : null
                          ]
                        }),
                        jsx('div', {
                          className: 'text-xs text-(--ui-text-secondary)',
                          children: `${npuStr} · Context: ${ctxStr} · Routes: ${routesArr.join(', ') || 'none'}${m.thinking_modes && m.thinking_modes.length ? ` · Thinking: ${m.thinking_modes.join(', ')}` : ''}`
                        }),
                        m.profile ? jsx('div', {
                          className: 'text-xs font-mono bg-muted/40 rounded px-2 py-1 mt-1 break-all',
                          children: JSON.stringify(m.profile)
                        }) : null
                      ]
                    }),
                    isChat ? jsxs('div', {
                      className: 'flex items-center gap-2 flex-wrap',
                      children: [
                        isPrimaryChat && !isDefault && m.installed_ready ? jsx(Button, {
                          size: 'sm',
                          variant: 'outline',
                          disabled: busy,
                          onClick: () => setDefaultModel(m.model_id),
                          children: 'Set as Default'
                        }) : null,
                        m.recommended_preset ? jsx(Button, {
                          size: 'sm',
                          variant: 'outline',
                          disabled: busy,
                          onClick: () => applyPreset(m.model_id),
                          children: 'Recommended Preset'
                        }) : null,
                        jsx(Button, {
                          size: 'sm',
                          variant: isEditing ? 'secondary' : 'outline',
                          onClick: () => (isEditing ? setEditing(null) : openEditor(m)),
                          children: isEditing ? 'Close' : 'Configure'
                        })
                      ]
                    }) : null
                  ]
                }),

                isEditing ? jsxs('div', {
                  className: 'border-t border-(--ui-border) pt-3 grid grid-cols-1 gap-3 md:grid-cols-3 text-sm',
                  children: [
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Default Thinking (live /catalog)' }),
                        jsxs('select', {
                          className: 'w-full rounded-md border border-(--ui-border) bg-background px-2.5 py-1.5 text-sm text-foreground',
                          value: form.default_thinking,
                          onChange: e => setForm({ ...form, default_thinking: e.target.value }),
                          children: [
                            jsx('option', { value: '', children: '(Device default)' }),
                            (m.thinking_modes || []).map(mode => jsx('option', { key: mode, value: mode, children: mode }))
                          ]
                        })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Temperature (0.0 – 2.0)' }),
                        jsx(Input, { type: 'number', step: '0.05', placeholder: 'e.g. 0.7', value: form.temperature, onChange: e => setForm({ ...form, temperature: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Top-P (0.0 – 1.0)' }),
                        jsx(Input, { type: 'number', step: '0.01', placeholder: 'e.g. 0.95', value: form.top_p, onChange: e => setForm({ ...form, top_p: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Min-P (0.0 – 1.0)' }),
                        jsx(Input, { type: 'number', step: '0.01', placeholder: 'e.g. 0.05', value: form.min_p, onChange: e => setForm({ ...form, min_p: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Top-K (0 – 1000)' }),
                        jsx(Input, { type: 'number', step: '1', placeholder: 'e.g. 20', value: form.top_k, onChange: e => setForm({ ...form, top_k: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Presence Penalty (-2.0 – 2.0)' }),
                        jsx(Input, { type: 'number', step: '0.1', placeholder: 'e.g. 1.5 for Qwen4', value: form.presence_penalty, onChange: e => setForm({ ...form, presence_penalty: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Frequency Penalty (-2.0 – 2.0)' }),
                        jsx(Input, { type: 'number', step: '0.1', placeholder: 'optional', value: form.frequency_penalty, onChange: e => setForm({ ...form, frequency_penalty: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Repetition Penalty (0.1 – 5.0)' }),
                        jsx(Input, { type: 'number', step: '0.05', placeholder: 'e.g. 1.0', value: form.repetition_penalty, onChange: e => setForm({ ...form, repetition_penalty: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Max Output Tokens' }),
                        jsx(Input, { type: 'number', step: '256', placeholder: 'optional (e.g. 8192)', value: form.max_tokens, onChange: e => setForm({ ...form, max_tokens: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      children: [
                        jsx(FieldLabel, { children: 'Seed (deterministic)' }),
                        jsx(Input, { type: 'number', step: '1', placeholder: 'optional integer', value: form.seed, onChange: e => setForm({ ...form, seed: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      className: 'md:col-span-2',
                      children: [
                        jsx(FieldLabel, { children: 'Notes' }),
                        jsx(Input, { type: 'text', placeholder: 'Optional note for this model profile', value: form.notes, onChange: e => setForm({ ...form, notes: e.target.value }) })
                      ]
                    }),
                    jsxs('div', {
                      className: 'md:col-span-3 flex justify-end gap-2',
                      children: [
                        m.profile ? jsx(Button, { size: 'sm', variant: 'destructive', disabled: busy, onClick: () => resetProfile(m.model_id), children: 'Reset to Default' }) : null,
                        jsx(Button, { size: 'sm', disabled: busy, onClick: () => saveProfile(m.model_id), children: 'Save Profile' })
                      ]
                    })
                  ]
                }) : null
              ]
            })
          })
        })
      ]
    })
  })
}

export default {
  id: PLUGIN_ID,
  name: 'Tiiny Pocket Lab',
  description: 'Native Tiiny Pocket Lab control panel inside Hermes WebApp & Desktop: Default chat model, auto-remember toggle, NPU residency mode, NPU limits, timeouts, and per-model sampling/Thinking profiles.',
  defaultEnabled: true,
  register(ctx) {
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: '/tiiny' },
        render: () => jsx(TiinyLabPage, { rest: ctx.rest })
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 45,
        data: { codicon: 'server', label: 'Tiiny Lab', path: '/tiiny' }
      },
      {
        id: 'npu-pill',
        area: STATUSBAR_AREAS.right,
        order: 85,
        render: () => jsx(TiinyStatusPill, { rest: ctx.rest })
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'tiiny-integration.open',
          label: 'Open Tiiny Pocket Lab',
          keywords: ['tiiny', 'npu', 'models', 'default', 'timeout', 'residency', 'profile'],
          run: () => host.navigate('/tiiny')
        }
      }
    ])
  }
}
