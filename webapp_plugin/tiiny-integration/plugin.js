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
  Tooltip,
  TooltipContent,
  TooltipTrigger,
  useQuery,
  useQueryClient
} from '@hermes/plugin-sdk'
import { useCallback, useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = 'tiiny-integration'
const STATUS_KEY = ['tiiny-integration', 'status']
const MODELS_KEY = ['tiiny-integration', 'models']
const DELEGATE_LIVE_KEY = ['tiiny-integration', 'delegate-live']

function shortModelName(mid) {
  if (!mid || typeof mid !== 'string') return '?'
  const parts = mid.split('/')
  return parts[parts.length - 1] || mid
}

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

function fmtGb(mb) {
  if (typeof mb !== 'number' || !Number.isFinite(mb)) return '?'
  return (mb / 1024).toFixed(1)
}

function TiinyStatusPill({ rest }) {
  const { data: status } = useQuery({
    queryKey: STATUS_KEY,
    queryFn: () => rest('/status'),
    refetchInterval: 3_000,
    retry: 1
  })

  if (!status || !status.ok) return null

  const gw = status.gateway_health || {}
  const hw = status.hardware || null
  const aux = status.auxiliary || {}
  const fwVer = gw.device_firmware_version ? String(gw.device_firmware_version).trim() : ''
  const extBusy = Boolean(gw.external_busy)
  const extOcc = Array.isArray(gw.external_occupants) ? gw.external_occupants : []
  const liveProg = gw.live_progress && gw.live_progress.active ? gw.live_progress : null
  const alloc = Math.round(gw.resident_allocated_percent || 0)
  const limit = Math.round(gw.npu_limit_percent || 95)
  const hasUtil = hw && typeof hw.util_percent === 'number'
  const hasMem = hw && typeof hw.mem_percent === 'number'
  const utilPct = hasUtil ? Math.round(hw.util_percent) : null
  const ramPct = hasMem ? Math.round(hw.mem_percent) : alloc
  const isBusy = Boolean(gw.active || extBusy || liveProg || (utilPct !== null && utilPct >= 15))
  const tone = !gw.ok ? 'error' : (extBusy || isBusy || ramPct >= limit - 5 ? 'warning' : 'success')
  const modeLabel = status.residency_mode === 'single_model' ? 'Single-Model' : 'Multi-Model Fit'
  const phaseLabel = extBusy
    ? `External Busy (${extOcc[0]?.display_type || extOcc[0]?.app_id || 'Other App'})`
    : (liveProg
        ? `${liveProg.phase === 'loading' ? 'Loading' : (liveProg.phase === 'image' ? 'Rendering Image' : (liveProg.phase === 'waiting_external' ? 'Waiting External' : liveProg.phase))}${liveProg.percent != null ? ` ${Math.round(liveProg.percent)}%` : ''}`
        : (gw.active ? `Busy (${gw.phase || 'active'}${gw.queued ? `, Q:${gw.queued}` : ''})` : 'Idle'))
  const resModels = status.resident_models || []
  const actDel = status.active_delegation && status.active_delegation.status === 'running' ? status.active_delegation : null
  const hwSuffix = hasUtil ? `NPU ${utilPct}% · RAM ${ramPct}%` : `RAM ${ramPct}%`
  const basePillText = hasUtil
    ? `Tiiny NPU ${utilPct}% · RAM ${ramPct}%`
    : `Tiiny RAM ${ramPct}% · ${gw.active ? 'Busy' : 'Idle'}`
  let pillText = basePillText
  if (actDel) {
    pillText = `Delegate · ${shortModelName(actDel.model_used)} (${actDel.phase || 'running'} ${Math.round(actDel.elapsed_seconds || 0)}s) · ${hwSuffix}`
  } else if (liveProg) {
    const pctTag = liveProg.percent != null ? ` ${Math.round(liveProg.percent)}%` : ''
    if (liveProg.phase === 'loading') {
      pillText = `Loading ${shortModelName(liveProg.model)}${pctTag} · ${hwSuffix}`
    } else if (liveProg.phase === 'image') {
      pillText = `Rendering image${pctTag} · ${hwSuffix}`
    } else if (liveProg.phase === 'waiting_external') {
      pillText = `Waiting External · ${hwSuffix}`
    }
  } else if (extBusy) {
    pillText = `Tiiny External Busy · ${hwSuffix}`
  }

  const auxSummary = aux.paused_by_single_model
    ? 'Paused (Single-Model mode)'
    : (aux.enabled && aux.model
        ? `${aux.model} (${aux.keep_resident ? 'resident' : 'unload after'})`
        : 'Off')

  return jsxs(Tooltip, {
    children: [
      jsx(TooltipTrigger, {
        asChild: true,
        children: jsxs('button', {
          type: 'button',
          onClick: () => host.navigate('/tiiny'),
          style: extBusy ? { color: '#f59e0b' } : undefined,
          className: cn(
            'inline-flex h-full items-center gap-1.5 rounded-none px-2 text-[0.6875rem] tabular-nums transition-colors',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
          ),
          children: [
            jsx(StatusDot, { tone, size: 'sm' }),
            jsx(Codicon, { name: 'server', size: '0.7rem' }),
            jsx('span', { children: pillText })
          ]
        })
      }),
      jsx(TooltipContent, {
        side: 'top',
        align: 'end',
        className: 'w-80 p-3 text-xs leading-relaxed',
        children: jsxs('div', {
          className: 'space-y-1.5',
          children: [
            jsxs('div', {
              className: 'border-b border-current/15 pb-1.5 space-y-0.5',
              children: [
                jsx('div', {
                  className: 'font-semibold',
                  children: fwVer ? `Tiiny AI Pocket LAB v${fwVer}` : 'Tiiny AI Pocket LAB'
                }),
                jsx('div', {
                  className: 'opacity-80 font-normal text-[11px]',
                  style: extBusy ? { color: '#d97706', fontWeight: 600 } : undefined,
                  children: `${phaseLabel} · ${modeLabel}`
                })
              ]
            }),
            extBusy && extOcc.length ? jsxs('div', {
              className: 'rounded border px-2 py-1 space-y-0.5',
              style: { borderColor: 'rgba(245, 158, 11, 0.45)', background: 'rgba(245, 158, 11, 0.12)' },
              children: [
                jsx('div', { className: 'font-semibold text-[11px]', style: { color: '#d97706' }, children: 'Occupied by Another Agent / App:' }),
                ...extOcc.slice(0, 3).map((o, idx) => jsx('div', {
                  key: idx,
                  className: 'font-mono text-[11px] truncate',
                  children: `• ${o.display_type || o.app_id || 'External'}${o.model_name ? ` · ${shortModelName(o.model_name)}` : ''} (${o.modality || 'task'})`
                }))
              ]
            }) : null,
            liveProg ? jsxs('div', {
              className: 'rounded border border-current/15 px-2 py-1 space-y-1',
              children: [
                jsxs('div', {
                  className: 'flex items-center justify-between gap-2 text-[11px]',
                  children: [
                    jsx('span', {
                      className: 'font-medium truncate',
                      children: `${liveProg.phase === 'loading' ? 'Loading' : (liveProg.phase === 'image' ? 'Rendering' : 'Activity')}: ${shortModelName(liveProg.model)}`
                    }),
                    liveProg.percent != null ? jsx('span', { className: 'font-semibold tabular-nums', children: `${Math.round(liveProg.percent)}%` }) : null
                  ]
                }),
                liveProg.percent != null ? jsx('div', {
                  style: { height: '5px', width: '100%', borderRadius: '9999px', background: 'rgba(128,128,128,0.25)', overflow: 'hidden' },
                  children: jsx('div', {
                    style: { height: '100%', width: `${Math.max(2, Math.min(100, liveProg.percent))}%`, background: '#3b82f6', borderRadius: '9999px', transition: 'width 0.25s ease' }
                  })
                }) : null
              ]
            }) : null,
            jsxs('div', {
              className: 'space-y-0.5 tabular-nums',
              children: [
                jsxs('div', {
                  className: 'grid grid-cols-2 gap-x-3',
                  children: [
                    jsxs('div', {
                      children: [
                        jsx('span', { className: 'opacity-70', children: 'NPU Load: ' }),
                        jsx('span', { className: 'font-semibold', children: utilPct !== null ? `${utilPct}%` : (gw.active ? 'Active' : '0%') })
                      ]
                    }),
                    hw && typeof hw.cpu_percent === 'number' ? jsxs('div', {
                      children: [
                        jsx('span', { className: 'opacity-70', children: 'Device CPU: ' }),
                        jsx('span', { className: 'font-medium', children: `${Math.round(hw.cpu_percent)}%` })
                      ]
                    }) : null
                  ]
                }),
                jsxs('div', {
                  children: [
                    jsx('span', { className: 'opacity-70', children: 'NPU RAM: ' }),
                    jsx('span', {
                      className: 'font-semibold',
                      children: hasMem && hw.mem_used_mb != null && hw.mem_total_mb != null
                        ? `${fmtGb(hw.mem_used_mb)} / ${fmtGb(hw.mem_total_mb)} GB (${ramPct}%)`
                        : `${alloc}% / ${limit}%`
                    })
                  ]
                }),
                hw && typeof hw.sys_mem_percent === 'number' ? jsxs('div', {
                  children: [
                    jsx('span', { className: 'opacity-70', children: 'Sys RAM: ' }),
                    jsx('span', { className: 'font-medium', children: `${Math.round(hw.sys_mem_percent)}%` })
                  ]
                }) : null,
                hw && hw.storage && typeof hw.storage.used_gb === 'number' && typeof hw.storage.total_gb === 'number' ? jsxs('div', {
                  children: [
                    jsx('span', { className: 'opacity-70', children: 'Tiiny Storage: ' }),
                    jsx('span', {
                      className: 'font-medium',
                      children: `${hw.storage.used_gb.toFixed(1)} / ${hw.storage.total_gb.toFixed(1)} GB (${Math.round(hw.storage.used_percent || 0)}%)`
                    })
                  ]
                }) : null
              ]
            }),
            jsxs('div', {
              className: 'border-t border-current/15 pt-1 space-y-0.5',
              children: [
                jsx('div', { className: 'opacity-70', children: 'Resident Models:' }),
                resModels.length
                  ? resModels.map(mid => jsx('div', { key: mid, className: 'font-mono text-[11px] truncate', children: `• ${mid}` }))
                  : jsx('div', { className: 'font-mono text-[11px] opacity-75', children: '• none' })
              ]
            }),
            jsxs('div', {
              className: 'border-t border-current/15 pt-1 space-y-0.5',
              children: [
                jsxs('div', {
                  className: 'truncate',
                  children: [
                    jsx('span', { className: 'opacity-70', children: 'Default: ' }),
                    jsx('span', { className: 'font-mono text-[11px]', children: status.default_model || 'unset' })
                  ]
                }),
                jsxs('div', {
                  className: 'truncate',
                  children: [
                    jsx('span', { className: 'opacity-70', children: 'Auxiliary: ' }),
                    jsx('span', { className: 'font-mono text-[11px]', children: auxSummary })
                  ]
                }),
                actDel ? jsxs('div', {
                  className: 'truncate text-amber-500 font-medium',
                  children: [
                    jsx('span', { children: 'Active Delegate: ' }),
                    jsx('span', { className: 'font-mono text-[11px]', children: `${actDel.model_used} (${actDel.role_used}, ${actDel.phase} ${Math.round(actDel.elapsed_seconds || 0)}s)` })
                  ]
                }) : null
              ]
            }),
            jsx('div', { className: 'pt-0.5 text-[10px] opacity-65', children: 'Click to open Tiiny Lab control panel' })
          ]
        })
      })
    ]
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

function ScrollableStreamBox({ text, placeholder, className, defaultHeight = 200 }) {
  const boxRef = useRef(null)
  const stickRef = useRef(true)

  const handleScroll = useCallback(() => {
    const el = boxRef.current
    if (!el) return
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    stickRef.current = distFromBottom <= 32
  }, [])

  useEffect(() => {
    const el = boxRef.current
    if (!el || !stickRef.current) return
    el.scrollTop = el.scrollHeight
  }, [text])

  return jsx('pre', {
    ref: boxRef,
    onScroll: handleScroll,
    className,
    style: {
      height: `${defaultHeight}px`,
      minHeight: '84px',
      maxHeight: '640px',
      overflowY: 'auto',
      resize: 'vertical'
    },
    children: text || placeholder
  })
}

function LiveDelegationSection({ rest, delegateToolsMode, onChangeDelegateToolsMode, busyMode }) {
  const queryClient = useQueryClient()
  const [selectedRunId, setSelectedRunId] = useState('latest')
  const [showThinking, setShowThinking] = useState(true)
  const [stopping, setStopping] = useState(false)
  const [clearing, setClearing] = useState(false)

  const liveQuery = useQuery({
    queryKey: DELEGATE_LIVE_KEY,
    queryFn: () => rest('/delegate-live'),
    refetchInterval: query => {
      const d = query && query.state && query.state.data
      return d && d.active && d.active.status === 'running' ? 1_500 : 5_000
    },
    retry: 1
  })

  const clearHistory = useCallback(async () => {
    setClearing(true)
    try {
      await rest('/delegate-live/clear', { method: 'POST', body: '{}' })
      setSelectedRunId('latest')
      queryClient.invalidateQueries({ queryKey: DELEGATE_LIVE_KEY })
    } catch (_err) {
      // ignore transient UI error
    } finally {
      setClearing(false)
    }
  }, [rest, queryClient])

  const stopDelegation = useCallback(async runId => {
    setStopping(true)
    try {
      await rest('/delegate-live/stop', {
        method: 'POST',
        body: JSON.stringify({ run_id: runId || null })
      })
      queryClient.invalidateQueries({ queryKey: DELEGATE_LIVE_KEY })
      queryClient.invalidateQueries({ queryKey: STATUS_KEY })
    } catch (_err) {
      // ignore transient UI error; next poll reflects actual state
    } finally {
      setStopping(false)
    }
  }, [rest, queryClient])

  const data = liveQuery.data || null
  const active = (data && data.active) || null
  const history = (data && Array.isArray(data.history) ? data.history : [])
  const runs = []
  if (active) runs.push(active)
  for (const h of history) {
    if (h && h.run_id && !runs.some(r => r.run_id === h.run_id)) {
      runs.push(h)
    }
  }

  const current = selectedRunId === 'latest'
    ? (runs[0] || null)
    : (runs.find(r => r.run_id === selectedRunId) || runs[0] || null)

  const isRunning = Boolean(current && current.status === 'running')
  const usage = (current && current.usage) || null
  const filesInc = (current && Array.isArray(current.files_included) ? current.files_included : [])
  const toolTrace = (current && Array.isArray(current.tool_trace) ? current.tool_trace : [])
  const filesCreated = (current && Array.isArray(current.files_created) ? current.files_created : [])
  const filesModified = (current && Array.isArray(current.files_modified) ? current.files_modified : [])
  const reasoningTxt = (current && current.reasoning_text) || ''
  const responseTxt = (current && current.response_text) || ''
  const reasoningTok = (current && typeof current.reasoning_tokens === 'number' && current.reasoning_tokens > 0)
    ? current.reasoning_tokens
    : Math.round(reasoningTxt.length / 4)
  const responseTok = (current && typeof current.response_tokens === 'number' && current.response_tokens > 0)
    ? current.response_tokens
    : Math.round(responseTxt.length / 4)
  const tokPerSec = (current && typeof current.tokens_per_sec === 'number' && current.tokens_per_sec > 0)
    ? current.tokens_per_sec
    : null
  const effMode = delegateToolsMode || 'consult_only'

  return jsxs(SectionCard, {
    className: cn('space-y-3', isRunning && 'ring-1 ring-amber-500/50'),
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2 flex-wrap',
        children: [
          jsxs('div', {
            className: 'flex items-center gap-2 flex-wrap',
            children: [
              jsx(StatusDot, { tone: isRunning ? 'warning' : (current && current.status === 'error' ? 'error' : 'success'), size: 'sm' }),
              jsx('span', { className: 'font-semibold text-sm', children: 'Live Delegation Monitor' }),
              current ? jsx(Badge, {
                variant: isRunning ? 'default' : (current.status === 'error' ? 'destructive' : 'secondary'),
                children: isRunning
                  ? `RUNNING · ${current.phase || 'working'} (${Math.round(current.elapsed_seconds || 0)}s)`
                  : `${String(current.status || 'done').toUpperCase()} (${current.elapsed_seconds != null ? `${current.elapsed_seconds}s` : '-'})`
              }) : jsx(Badge, { variant: 'outline', children: 'Idle' }),
              isRunning ? jsx(Button, {
                size: 'sm',
                variant: 'destructive',
                disabled: stopping,
                onClick: () => stopDelegation(current.run_id),
                children: stopping ? 'Stopping...' : 'Stop Delegation'
              }) : null,
              current && current.finish_reason === 'anti_loop_guard'
                ? jsx(Badge, { variant: 'destructive', children: 'ANTI-LOOP GUARD' })
                : (current && current.truncated && !current.stopped_by_user
                    ? jsx(Badge, { variant: 'destructive', children: 'TRUNCATED (max_tokens)' })
                    : null)
            ]
          }),
          runs.length > 0 ? jsxs('div', {
            className: 'flex items-center gap-1.5 flex-wrap',
            children: [
              ...(runs.length > 1 ? runs.slice(0, 5).map((r, idx) => jsx(Button, {
                key: r.run_id || idx,
                size: 'sm',
                variant: (current && current.run_id === r.run_id) ? 'default' : 'outline',
                onClick: () => setSelectedRunId(idx === 0 ? 'latest' : r.run_id),
                children: `${idx === 0 && r.status === 'running' ? '● ' : ''}${shortModelName(r.model_used)} (${r.role_used || 'review'})`
              })) : []),
              jsx(Button, {
                size: 'sm',
                variant: 'outline',
                disabled: clearing,
                onClick: clearHistory,
                children: clearing ? 'Clearing...' : 'Clear History'
              })
            ]
          }) : null
        ]
      }),

      jsxs('div', {
        className: 'flex items-center justify-between gap-2 flex-wrap border-t border-(--ui-border) pt-2.5',
        children: [
          jsxs('div', {
            className: 'flex items-center gap-2 flex-wrap',
            children: [
              jsx('span', { className: 'text-xs font-medium text-(--ui-text-secondary)', children: 'Specialist Tools Mode:' }),
              jsxs('select', {
                className: 'rounded-md border border-(--ui-border) bg-background px-2.5 py-1 text-xs text-foreground focus:outline-none focus:ring-2 focus:ring-ring disabled:opacity-50',
                disabled: Boolean(busyMode),
                value: effMode,
                onChange: e => onChangeDelegateToolsMode && onChangeDelegateToolsMode(e.target.value),
                children: [
                  jsx('option', { value: 'consult_only', children: 'Consult Only (No tools — text review only)' }),
                  jsx('option', { value: 'read_only', children: 'Read-Only Tools (read_file, list_dir, grep)' }),
                  jsx('option', { value: 'full_agent', children: 'Full Agent Tools (read, edit, write & run tests)' })
                ]
              })
            ]
          }),
          jsx('span', {
            className: 'text-[11px] text-(--ui-text-secondary)',
            children: effMode === 'full_agent'
              ? 'Sandboxed to project folder; all created/edited files & test results are reported back to the main model.'
              : (effMode === 'read_only'
                  ? 'Specialist can inspect project files & grep autonomously without modifying disk.'
                  : 'Default safe mode: specialist reviews attached files and returns advice only.')
          })
        ]
      }),

      !current ? jsx('div', {
        className: 'text-xs text-(--ui-text-secondary)',
        children: 'No active delegation yet. When Hermes calls `tiiny_delegate`, the task, attached files, live Thinking, and streaming specialist response will appear here in real time.'
      }) : jsxs('div', {
        className: 'space-y-3',
        children: [
          jsxs('div', {
            className: 'grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 text-xs rounded-lg border border-(--ui-border) bg-muted/20 p-2.5',
            children: [
              jsxs('div', {
                className: 'truncate',
                children: [
                  jsx('span', { className: 'text-(--ui-text-secondary)', children: 'Specialist: ' }),
                  jsx('span', { className: 'font-mono font-medium', children: current.model_used || '-' })
                ]
              }),
              jsxs('div', {
                className: 'truncate',
                children: [
                  jsx('span', { className: 'text-(--ui-text-secondary)', children: 'Role / Caller: ' }),
                  jsx('span', { className: 'font-mono', children: `${current.role_used || '-'} ← ${shortModelName(current.caller_model)}` })
                ]
              }),
              jsxs('div', {
                children: [
                  jsx('span', { className: 'text-(--ui-text-secondary)', children: 'Max Tokens / Finish: ' }),
                  jsx('span', { className: 'font-mono', children: `${current.max_tokens || '-'} / ${current.finish_reason || (isRunning ? 'streaming' : '-')}` })
                ]
              }),
              jsxs('div', {
                children: [
                  jsx('span', { className: 'text-(--ui-text-secondary)', children: 'Usage / Speed: ' }),
                  jsx('span', {
                    className: 'font-mono',
                    children: usage
                      ? `${usage.prompt_tokens || 0} in / ${usage.completion_tokens || 0} out${tokPerSec ? ` (${tokPerSec} tok/s)` : ''}`
                      : (isRunning ? `~${reasoningTok + responseTok} tok${tokPerSec ? ` (${tokPerSec} tok/s)` : ''}` : '-')
                  })
                ]
              })
            ]
          }),

          jsxs('div', {
            className: 'space-y-1',
            children: [
              jsx('div', { className: 'text-xs font-medium text-(--ui-text-secondary)', children: 'Task Sent to Specialist' }),
              jsx('div', {
                className: 'rounded-md border border-(--ui-border) bg-background/60 p-2.5 text-xs whitespace-pre-wrap',
                style: { maxHeight: '110px', overflowY: 'auto', resize: 'vertical' },
                children: current.task || '-'
              }),
              filesInc.length > 0 ? jsxs('div', {
                className: 'flex items-center gap-1.5 flex-wrap pt-1',
                children: [
                  jsx('span', { className: 'text-[11px] text-(--ui-text-secondary)', children: `Files (${filesInc.length}):` }),
                  ...filesInc.map(f => jsx(Badge, {
                    key: f.path,
                    variant: 'outline',
                    className: 'font-mono text-[10px]',
                    children: `${shortModelName(f.path)} (${Math.round((f.chars || 0) / 100) / 10}K)`
                  }))
                ]
              }) : null
            ]
          }),

          current.error ? jsx('div', {
            className: 'rounded-md border border-red-500/40 bg-red-500/10 p-2.5 text-xs text-red-400 font-mono',
            children: `Error: ${current.error}`
          }) : null,

          (toolTrace.length > 0 || filesCreated.length > 0 || filesModified.length > 0) ? jsxs('div', {
            className: 'space-y-1.5 rounded-md border border-(--ui-border) bg-muted/20 p-2.5 text-xs',
            children: [
              jsxs('div', {
                className: 'flex items-center gap-2 flex-wrap font-medium text-(--ui-text-secondary)',
                children: [
                  jsx('span', { children: `Specialist Tool Activity (${toolTrace.length} calls, ${current.steps_used || 1} step(s), mode: ${current.tools_mode || 'consult_only'})` }),
                  filesCreated.length ? jsx(Badge, { variant: 'default', children: `+${filesCreated.length} created` }) : null,
                  filesModified.length ? jsx(Badge, { variant: 'secondary', children: `~${filesModified.length} edited` }) : null
                ]
              }),
              toolTrace.length > 0 ? jsx('div', {
                className: 'font-mono text-[11px] space-y-0.5',
                style: { maxHeight: '110px', overflowY: 'auto' },
                children: toolTrace.map((t, i) => jsx('div', {
                  key: `${t.step}-${t.tool}-${i}`,
                  className: t.ok ? 'text-foreground/85' : 'text-red-400',
                  children: `[S${t.step}] ${t.ok ? '✓' : '✗'} ${t.tool}: ${t.summary}`
                }))
              }) : null
            ]
          }) : null,

          (reasoningTxt || (isRunning && current.phase === 'thinking')) ? jsxs('div', {
            className: 'space-y-1',
            children: [
              jsxs('div', {
                className: 'flex items-center justify-between gap-2',
                children: [
                  jsx('span', {
                    className: 'text-xs font-medium text-(--ui-text-secondary)',
                    children: `Specialist Thinking (~${reasoningTok.toLocaleString()} tok${isRunning && current.phase === 'thinking' && tokPerSec ? ` · ${tokPerSec} tok/s` : ''})${isRunning && current.phase === 'thinking' ? ' · streaming...' : ''}`
                  }),
                  jsx(Button, {
                    size: 'sm',
                    variant: 'outline',
                    onClick: () => setShowThinking(v => !v),
                    children: showThinking ? 'Hide Thinking' : 'Show Thinking'
                  })
                ]
              }),
              showThinking ? jsx(ScrollableStreamBox, {
                text: reasoningTxt,
                placeholder: 'Waiting for reasoning tokens...',
                defaultHeight: 190,
                className: 'rounded-md border border-(--ui-border) bg-muted/30 p-2.5 text-[11px] font-mono whitespace-pre-wrap break-words text-(--ui-text-secondary)'
              }) : null
            ]
          }) : null,

          jsxs('div', {
            className: 'space-y-1',
            children: [
              jsx('div', {
                className: 'text-xs font-medium text-(--ui-text-secondary)',
                children: `Specialist Response (~${responseTok.toLocaleString()} tok${isRunning && current.phase === 'writing' && tokPerSec ? ` · ${tokPerSec} tok/s` : ''})${isRunning && current.phase === 'writing' ? ' · streaming...' : ''}`
              }),
              jsx(ScrollableStreamBox, {
                text: responseTxt,
                placeholder: isRunning
                  ? (current.phase === 'loading' ? 'Loading specialist model into NPU...' : 'Model is reasoning; final answer will stream here...')
                  : '(No final response text returned)',
                defaultHeight: 230,
                className: 'rounded-md border border-(--ui-border) bg-background p-3 text-xs font-mono whitespace-pre-wrap break-words'
              })
            ]
          })
        ]
      })
    ]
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

  function updateDelegateToolsMode(nextMode) {
    postAction('/delegate-mode', { delegate_tools_mode: nextMode }, () => {
      const labels = {
        consult_only: 'Consult Only (text review only)',
        read_only: 'Read-Only Tools (read_file, list_dir, grep)',
        full_agent: 'Full Agent Tools (read, edit, write & run tests)'
      }
      setNotice(`Delegation Specialist Tools switched to ${labels[nextMode] || nextMode} — active immediately.`)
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

  function setDefaultReasoning(effort) {
    if (!effort) return
    postAction('/default-model', { reasoning_effort: effort }, res => {
      setNotice(`Default reasoning effort set to ${res.default_reasoning_effort} — new WebApp & TUI chats will start with this level.`)
    })
  }

  function toggleRememberReasoning(nextVal) {
    postAction('/default-model', { remember_reasoning_effort: Boolean(nextVal) }, res => {
      const msg = res.remember_reasoning_effort
        ? 'ON — switching reasoning effort in a primary chat automatically updates Default.'
        : 'OFF — Default reasoning stays pinned to the level selected here for every new chat.'
      setNotice(`Auto-remember reasoning effort: ${msg}`)
    })
  }

  function updateAuxiliary(patch) {
    postAction('/auxiliary', patch, res => {
      const reTag = res.reasoning_effort ? `, reasoning=${res.reasoning_effort}` : ''
      const st = res.paused_by_single_model
        ? 'saved (paused while Single-Model Only mode is active)'
        : (res.enabled
            ? `ON (${res.model || 'auto'}${reTag}, ${res.keep_resident ? 'keep resident' : 'unload after each call'})`
            : 'OFF (using KV-cache prompt stabilization only)')
      setNotice(`Auxiliary Model (KV-Cache Protection): ${st}`)
    })
  }

  function runSync(applyFlag) {
    postAction('/sync', { apply: applyFlag }, res => {
      setNotice(`Config sync (${applyFlag ? 'APPLIED' : 'DRY-RUN'}): ${res.status} (dead=${res.confirmed_dead_count}, modified=${res.modified})`)
    })
  }

  function updateExternalBusyPolicy(nextPolicy) {
    postAction('/external-busy-policy', { external_busy_policy: nextPolicy }, res => {
      const desc = res.external_busy_policy === 'wait_queue'
        ? 'Wait in Queue — Hermes will wait until the external task finishes.'
        : 'Notify & Reject (4s grace) — Hermes will report immediately when another app occupies Tiiny.'
      setNotice(`External Busy Policy: ${desc}`)
    })
  }

  const gw = (status && status.gateway_health) || {}
  const hw = (status && status.hardware) || null
  const ch = (status && status.config_health) || {}
  const aux = (status && status.auxiliary) || {}
  const fwVer = gw.device_firmware_version ? String(gw.device_firmware_version).trim() : ''
  const extBusy = Boolean(gw.external_busy)
  const extOcc = Array.isArray(gw.external_occupants) ? gw.external_occupants : []
  const liveProg = gw.live_progress && gw.live_progress.active ? gw.live_progress : null
  const externalBusyPolicy = (status && status.external_busy_policy) || gw.external_busy_policy || 'wait_queue'
  const residencyMode = (status && status.residency_mode) || 'multi_fit'
  const defaultModel = (status && status.default_model) || ''
  const defaultReasoning = (status && status.default_reasoning_effort) || ''
  const defaultReasoningOpts = (status && status.default_reasoning_options) || { supported: false, options: [] }
  const rememberLastChat = status && status.remember_last_chat_model !== undefined ? Boolean(status.remember_last_chat_model) : true
  const rememberReasoning = status && status.remember_reasoning_effort !== undefined ? Boolean(status.remember_reasoning_effort) : true
  const auxEnabled = aux.enabled !== undefined ? Boolean(aux.enabled) : true
  const auxKeepResident = aux.keep_resident !== undefined ? Boolean(aux.keep_resident) : true
  const auxModel = aux.model || ''
  const auxReasoning = aux.reasoning_effort || ''
  const auxReasoningOpts = aux.reasoning_options || { supported: false, options: [] }
  const auxPaused = Boolean(aux.paused_by_single_model || residencyMode === 'single_model')

  const chatModels = models.filter(m => {
    const r = m.routes || []
    return m.installed_ready && r.includes('text') && !r.includes('prompt_enhance')
  })
  const auxCandidates = [...chatModels].sort((a, b) => {
    const na = typeof a.npu_usage === 'number' ? a.npu_usage : 999
    const nb = typeof b.npu_usage === 'number' ? b.npu_usage : 999
    return na !== nb ? na - nb : a.model_id.localeCompare(b.model_id)
  })
  const imageModels = models.filter(m => (m.routes || []).includes('image_generate'))
  const hasDefaultInList = chatModels.some(m => m.model_id === defaultModel)
  const hasAuxInList = auxCandidates.some(m => m.model_id === auxModel)
  const defRec = chatModels.find(m => m.model_id === defaultModel)
  const auxRec = auxCandidates.find(m => m.model_id === auxModel)
  const defNpu = defRec && typeof defRec.npu_usage === 'number' ? defRec.npu_usage : 0
  const auxNpu = auxRec && typeof auxRec.npu_usage === 'number' ? auxRec.npu_usage : 0
  const limitPct = Number(gw.npu_limit_percent || 95)
  const auxMayNotFit = Boolean(
    !auxPaused && auxEnabled && auxModel && defaultModel && auxModel !== defaultModel && (defNpu + auxNpu) > limitPct
  )

  const filtered = models.filter(m => {
    if (filter === 'all') return true
    return (m.routes || []).includes(filter)
  })

  const allocPct = Math.min(100, Math.max(0, Number(gw.resident_allocated_percent || 0)))
  const hwUtilPct = hw && typeof hw.util_percent === 'number' ? Math.round(hw.util_percent) : null
  const hwRamPct = hw && typeof hw.mem_percent === 'number' ? Math.round(hw.mem_percent) : null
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
                    jsx('h1', { className: 'text-xl font-semibold tracking-tight', children: fwVer ? `Tiiny AI Pocket LAB v${fwVer}` : 'Tiiny AI Pocket LAB' }),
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
                    jsx(StatusDot, { tone: !gw.ok ? 'error' : (extBusy || gw.active || liveProg ? 'warning' : 'success'), size: 'sm' }),
                    jsx('span', { className: 'text-sm font-semibold', children: `Tiiny Gateway v${gw.version || '?'}` }),
                    jsx(Badge, {
                      variant: !gw.ok ? 'destructive' : (extBusy ? 'outline' : 'default'),
                      style: extBusy ? { borderColor: 'rgba(245, 158, 11, 0.6)', color: '#f59e0b' } : undefined,
                      children: !gw.ok
                        ? 'UNHEALTHY'
                        : (extBusy
                            ? 'EXTERNAL BUSY'
                            : (liveProg
                                ? `${(liveProg.phase || 'WORKING').toUpperCase()}${liveProg.percent != null ? ` ${Math.round(liveProg.percent)}%` : ''}`
                                : (gw.active ? `BUSY (${gw.phase || 'active'})` : 'IDLE / OK')))
                    })
                  ]
                })
              ]
            }),

            // Live External Client Banner (when another app / agent occupies Tiiny NPU)
            extBusy && extOcc.length ? jsxs('div', {
              className: 'rounded-lg border px-3 py-2.5 text-xs space-y-1.5',
              style: { borderColor: 'rgba(245, 158, 11, 0.5)', background: 'rgba(245, 158, 11, 0.10)' },
              children: [
                jsxs('div', {
                  className: 'flex flex-wrap items-center justify-between gap-2',
                  children: [
                    jsx('span', { className: 'font-semibold', style: { color: '#f59e0b' }, children: 'Tiiny NPU is currently occupied by another agent / app' }),
                    jsx('span', { className: 'text-(--ui-text-secondary)', children: externalBusyPolicy === 'notify_fast' ? 'New Hermes chats will report busy after 4s grace' : 'New Hermes chats will wait in queue' })
                  ]
                }),
                jsxs('div', {
                  className: 'space-y-0.5 font-mono text-[11px]',
                  children: extOcc.map((o, idx) => {
                    const elSec = o.started_at ? Math.max(0, Math.round(Date.now() / 1000 - o.started_at)) : null
                    return jsx('div', {
                      key: idx,
                      children: `• ${o.display_type || o.app_id || 'External'}${o.model_name ? ` · ${o.model_name}` : ''} (${o.modality || 'task'}${elSec != null && elSec < 86400 ? ` · ${elSec}s` : ''})`
                    })
                  })
                })
              ]
            }) : null,

            // Live Model Loading / Image Render Progress Banner
            liveProg ? jsxs('div', {
              className: 'rounded-lg border border-blue-500/35 bg-blue-500/10 px-3 py-2.5 text-xs space-y-1.5',
              children: [
                jsxs('div', {
                  className: 'flex items-center justify-between gap-2',
                  children: [
                    jsx('span', {
                      className: 'font-semibold',
                      children: `${liveProg.phase === 'loading' ? 'Loading model into NPU' : (liveProg.phase === 'image' ? 'Rendering image' : 'Waiting for external task')}: ${liveProg.model || ''}`
                    }),
                    liveProg.percent != null ? jsx('span', { className: 'font-mono font-semibold tabular-nums', children: `${Math.round(liveProg.percent)}%` }) : null
                  ]
                }),
                liveProg.message ? jsx('div', { className: 'text-[11px] text-(--ui-text-secondary)', children: liveProg.message }) : null,
                liveProg.percent != null ? jsx('div', {
                  style: { height: '6px', width: '100%', borderRadius: '9999px', background: 'rgba(128,128,128,0.25)', overflow: 'hidden' },
                  children: jsx('div', {
                    style: { height: '100%', width: `${Math.max(2, Math.min(100, liveProg.percent))}%`, background: '#3b82f6', borderRadius: '9999px', transition: 'width 0.25s ease' }
                  })
                }) : null
              ]
            }) : null,

            // Telemetry grid
            jsxs('div', {
              className: 'grid grid-cols-1 gap-4 md:grid-cols-3 text-sm',
              children: [
                jsxs('div', {
                  className: 'space-y-1.5',
                  children: [
                    jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: 'Live NPU, System & Storage' }),
                    jsx('div', {
                      className: 'font-medium tabular-nums',
                      children: hwUtilPct !== null && hwRamPct !== null
                        ? `NPU ${hwUtilPct}% · NPU RAM ${fmtGb(hw.mem_used_mb)} / ${fmtGb(hw.mem_total_mb)} GB (${hwRamPct}% · limit ${limitPct}%)`
                        : `${allocPct}% / ${limitPct}% chat (${gw.image_npu_limit_percent ?? 85}% image · ${gw.available_headroom_percent ?? 0}% free)`
                    }),
                    jsx('div', {
                      style: {
                        height: '8px',
                        width: '100%',
                        maxWidth: '560px',
                        borderRadius: '9999px',
                        background: '#16a34a',
                        border: '1px solid rgba(255,255,255,0.12)',
                        overflow: 'hidden'
                      },
                      children: jsx('div', {
                        style: {
                          height: '100%',
                          width: `${Math.min(100, Math.max(0, hwRamPct ?? allocPct))}%`,
                          background: '#ef4444',
                          borderRadius: '9999px 0 0 9999px',
                          transition: 'width 0.3s ease'
                        }
                      })
                    }),
                    hw && (typeof hw.cpu_percent === 'number' || typeof hw.sys_mem_percent === 'number') ? jsx('div', {
                      className: 'text-xs text-(--ui-text-secondary) tabular-nums',
                      children: [
                        typeof hw.cpu_percent === 'number' ? `Device CPU ${Math.round(hw.cpu_percent)}%` : null,
                        typeof hw.sys_mem_percent === 'number' ? `Sys RAM ${Math.round(hw.sys_mem_percent)}%` : null
                      ].filter(Boolean).join(' · ')
                    }) : null,
                    hw && hw.storage && typeof hw.storage.used_gb === 'number' && typeof hw.storage.total_gb === 'number' ? jsxs('div', {
                      className: 'space-y-1 pt-0.5',
                      children: [
                        jsx('div', {
                          className: 'text-xs text-(--ui-text-secondary) tabular-nums',
                          children: `Tiiny Storage: ${hw.storage.used_gb.toFixed(1)} / ${hw.storage.total_gb.toFixed(1)} GB (${Math.round(hw.storage.used_percent || 0)}% used · ${hw.storage.free_gb.toFixed(1)} GB available)`
                        }),
                        jsx('div', {
                          style: {
                            height: '8px',
                            width: '100%',
                            maxWidth: '560px',
                            borderRadius: '9999px',
                            background: '#16a34a',
                            border: '1px solid rgba(255,255,255,0.12)',
                            overflow: 'hidden'
                          },
                          children: jsx('div', {
                            style: {
                              height: '100%',
                              width: `${Math.min(100, Math.max(0, hw.storage.used_percent || 0))}%`,
                              background: '#ef4444',
                              borderRadius: '9999px 0 0 9999px',
                              transition: 'width 0.3s ease'
                            }
                          })
                        })
                      ]
                    }) : null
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

            // NPU Residency Mode & External Busy Behavior (mutually exclusive toggle switches)
            jsxs('div', {
              className: 'border-t border-(--ui-border) pt-3 space-y-3',
              children: [
                jsxs('div', {
                  className: 'space-y-1.5',
                  children: [
                    jsx(FieldLabel, { children: 'NPU Residency Mode' }),
                    jsxs('div', {
                      className: 'flex flex-wrap items-center gap-3',
                      children: [
                        jsxs('div', {
                          className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                          children: [
                            jsx(Switch, {
                              checked: residencyMode === 'multi_fit',
                              disabled: busy,
                              onCheckedChange: val => switchMode(val ? 'multi_fit' : 'single_model')
                            }),
                            jsxs('div', {
                              className: 'text-xs',
                              children: [
                                jsx('div', { className: 'font-medium', children: 'Multi-Model Fit (Recommended)' }),
                                jsx('div', { className: 'text-(--ui-text-secondary)', children: 'Keep main + auxiliary models co-resident while NPU RAM permits.' })
                              ]
                            })
                          ]
                        }),
                        jsxs('div', {
                          className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                          children: [
                            jsx(Switch, {
                              checked: residencyMode === 'single_model',
                              disabled: busy,
                              onCheckedChange: val => switchMode(val ? 'single_model' : 'multi_fit')
                            }),
                            jsxs('div', {
                              className: 'text-xs',
                              children: [
                                jsx('div', { className: 'font-medium', children: 'Single-Model Only' }),
                                jsx('div', { className: 'text-(--ui-text-secondary)', children: 'Unload all other models for max NPU headroom (pauses Auxiliary).' })
                              ]
                            })
                          ]
                        })
                      ]
                    })
                  ]
                }),
                jsxs('div', {
                  className: 'space-y-1.5',
                  children: [
                    jsx(FieldLabel, { children: 'External Busy Behavior (when another app or Tiiny Vault uses NPU)' }),
                    jsxs('div', {
                      className: 'flex flex-wrap items-center gap-3',
                      children: [
                        jsxs('div', {
                          className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                          children: [
                            jsx(Switch, {
                              checked: externalBusyPolicy === 'wait_queue',
                              disabled: busy,
                              onCheckedChange: val => updateExternalBusyPolicy(val ? 'wait_queue' : 'notify_fast')
                            }),
                            jsxs('div', {
                              className: 'text-xs',
                              children: [
                                jsx('div', { className: 'font-medium', children: 'Wait in Queue (Default)' }),
                                jsx('div', { className: 'text-(--ui-text-secondary)', children: 'Wait quietly until the external task finishes so autonomous runs never fail.' })
                              ]
                            })
                          ]
                        }),
                        jsxs('div', {
                          className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                          children: [
                            jsx(Switch, {
                              checked: externalBusyPolicy === 'notify_fast',
                              disabled: busy,
                              onCheckedChange: val => updateExternalBusyPolicy(val ? 'notify_fast' : 'wait_queue')
                            }),
                            jsxs('div', {
                              className: 'text-xs',
                              children: [
                                jsx('div', { className: 'font-medium', children: 'Notify & Reject (4s grace)' }),
                                jsx('div', { className: 'text-(--ui-text-secondary)', children: 'Return a busy notice to chat after 4s if another app still occupies Tiiny.' })
                              ]
                            })
                          ]
                        })
                      ]
                    })
                  ]
                })
              ]
            }),

            // Default Chat Model + Default Reasoning + Remember Switches
            jsxs('div', {
              className: 'border-t border-(--ui-border) pt-3 space-y-2.5',
              children: [
                jsxs('div', {
                  className: 'flex flex-wrap items-end gap-3',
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
                      className: 'min-w-[170px] w-48',
                      children: [
                        jsx(FieldLabel, { children: 'Default Reasoning' }),
                        jsxs('select', {
                          className: 'w-full rounded-md border border-(--ui-border) bg-background px-2.5 py-1.5 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-ring disabled:opacity-50',
                          disabled: busy || !defaultReasoningOpts.supported,
                          value: defaultReasoningOpts.supported ? (defaultReasoning || defaultReasoningOpts.default_lowest || '') : '',
                          onChange: e => setDefaultReasoning(e.target.value),
                          children: !defaultReasoningOpts.supported
                            ? [jsx('option', { value: '', children: 'Not supported' })]
                            : (defaultReasoningOpts.options || []).map(opt => jsx('option', {
                                key: opt.value,
                                value: opt.value,
                                children: opt.label
                              }))
                        })
                      ]
                    })
                  ]
                }),
                jsxs('div', {
                  className: 'flex flex-wrap items-center gap-3',
                  children: [
                    jsxs('div', {
                      className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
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
                                ? 'Primary chat model switches update Default automatically.'
                                : 'Pinned — new chats always open with the Default model selected here.'
                            })
                          ]
                        })
                      ]
                    }),
                    jsxs('div', {
                      className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                      children: [
                        jsx(Switch, {
                          checked: rememberReasoning,
                          disabled: busy,
                          onCheckedChange: val => toggleRememberReasoning(val)
                        }),
                        jsxs('div', {
                          className: 'text-xs',
                          children: [
                            jsx('div', {
                              className: 'font-medium',
                              children: rememberReasoning ? 'Remember Reasoning: ON' : 'Remember Reasoning: OFF'
                            }),
                            jsx('div', {
                              className: 'text-(--ui-text-secondary)',
                              children: rememberReasoning
                                ? 'Primary chat effort switches update Default Reasoning automatically.'
                                : 'Pinned — new chats always start with the Default Reasoning level selected here.'
                            })
                          ]
                        })
                      ]
                    })
                  ]
                })
              ]
            }),

            // Auxiliary Model (KV-Cache Protection) row
            jsxs('div', {
              className: 'border-t border-(--ui-border) pt-3 space-y-2.5',
              children: [
                jsxs('div', {
                  className: 'flex flex-wrap items-end gap-3',
                  children: [
                    jsxs('div', {
                      className: 'min-w-[260px] flex-1 max-w-md',
                      children: [
                        jsx(FieldLabel, { children: 'Auxiliary Service Model (KV-Cache Protection)' }),
                        jsxs('select', {
                          className: 'w-full rounded-md border border-(--ui-border) bg-background px-2.5 py-1.5 text-sm font-mono text-foreground focus:outline-none focus:ring-2 focus:ring-ring disabled:opacity-50',
                          disabled: busy || auxPaused || !auxEnabled || auxCandidates.length === 0,
                          value: auxModel,
                          onChange: e => updateAuxiliary({ model_id: e.target.value }),
                          children: [
                            !auxModel ? jsx('option', { value: '', children: '(Auto-select lightest model)' }) : null,
                            auxModel && !hasAuxInList ? jsx('option', { value: auxModel, children: `${auxModel} (not installed)` }) : null,
                            auxCandidates.map(cm => {
                              const npuTag = typeof cm.npu_usage === 'number' ? ` (${Math.round(cm.npu_usage)}% NPU)` : ''
                              const recTag = aux.recommended_model === cm.model_id ? ' [Recommended]' : ''
                              return jsx('option', {
                                key: cm.model_id,
                                value: cm.model_id,
                                children: `${cm.model_id}${npuTag}${recTag}`
                              })
                            })
                          ]
                        })
                      ]
                    }),
                    jsxs('div', {
                      className: 'min-w-[170px] w-48',
                      children: [
                        jsx(FieldLabel, { children: 'Auxiliary Reasoning' }),
                        jsxs('select', {
                          className: 'w-full rounded-md border border-(--ui-border) bg-background px-2.5 py-1.5 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-ring disabled:opacity-50',
                          disabled: busy || auxPaused || !auxEnabled || !auxReasoningOpts.supported,
                          value: auxReasoningOpts.supported ? (auxReasoning || auxReasoningOpts.default_lowest || '') : '',
                          onChange: e => updateAuxiliary({ reasoning_effort: e.target.value }),
                          children: !auxReasoningOpts.supported
                            ? [jsx('option', { value: '', children: 'Not supported' })]
                            : (auxReasoningOpts.options || []).map(opt => jsx('option', {
                                key: opt.value,
                                value: opt.value,
                                children: opt.label
                              }))
                        })
                      ]
                    })
                  ]
                }),
                jsxs('div', {
                  className: 'flex flex-wrap items-center gap-3',
                  children: [
                    jsxs('div', {
                      className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                      children: [
                        jsx(Switch, {
                          checked: auxEnabled && !auxPaused,
                          disabled: busy || auxPaused,
                          onCheckedChange: val => updateAuxiliary({ enabled: val })
                        }),
                        jsxs('div', {
                          className: 'text-xs',
                          children: [
                            jsx('div', {
                              className: 'font-medium',
                              children: auxPaused
                                ? 'Auxiliary: Paused (Single-Model)'
                                : (auxEnabled ? 'Auxiliary Model: ON' : 'Auxiliary Model: OFF')
                            }),
                            jsx('div', {
                              className: 'text-(--ui-text-secondary)',
                              children: auxPaused
                                ? 'Disabled in Single-Model Only mode.'
                                : (auxEnabled ? 'Routes approval, compression & review off main KV-cache.' : 'Uses main model + prompt stabilization only.')
                            })
                          ]
                        })
                      ]
                    }),
                    jsxs('div', {
                      className: 'flex items-center gap-2.5 rounded-lg border border-(--ui-border) px-3 py-2',
                      children: [
                        jsx(Switch, {
                          checked: auxKeepResident,
                          disabled: busy || auxPaused || !auxEnabled,
                          onCheckedChange: val => updateAuxiliary({ keep_resident: val })
                        }),
                        jsxs('div', {
                          className: 'text-xs',
                          children: [
                            jsx('div', {
                              className: 'font-medium',
                              children: auxKeepResident ? 'Keep Auxiliary Resident: ON' : 'Keep Auxiliary Resident: OFF'
                            }),
                            jsx('div', {
                              className: 'text-(--ui-text-secondary)',
                              children: auxKeepResident
                                ? 'Instant ~0.3s service calls; LRU auto-evicts if RAM needed.'
                                : 'Unloads right after each service call to free NPU RAM.'
                            })
                          ]
                        })
                      ]
                    })
                  ]
                }),
                jsx('div', {
                  className: 'text-xs text-(--ui-text-secondary)',
                  children: 'Choose a lightweight model (ideally ≤ 25–30% NPU) so it fits alongside your main chat model and keeps its KV-cache intact. Vision stays on your main model; Smart Fit-Guard automatically avoids evicting >90% models.'
                }),
                auxMayNotFit ? jsx('div', {
                  className: 'rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-500',
                  children: `Note: Default (${Math.round(defNpu)}%) + Auxiliary (${Math.round(auxNpu)}%) = ${Math.round(defNpu + auxNpu)}% exceeds Chat NPU Limit (${limitPct}%). Smart Fit-Guard will fall back to your resident model instead of evicting it.`
                }) : null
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

        // Live Delegation Monitor (real-time task, Thinking, tool trace, and streaming specialist response)
        jsx(LiveDelegationSection, {
          rest,
          delegateToolsMode: (status && status.delegate_tools_mode) || 'consult_only',
          onChangeDelegateToolsMode: updateDelegateToolsMode,
          busyMode: busy
        }),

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
