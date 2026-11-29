import React, { useEffect, useMemo, useRef, useState } from 'react'
import L from 'leaflet'
import { MapContainer, TileLayer, Marker, Polyline, Popup, Tooltip, useMap } from 'react-leaflet'
import EVAL from './impact.json'

const GATEWAY = (import.meta.env.VITE_GATEWAY_URL || 'http://localhost:8000').replace(/\/$/, '')
const TOKEN = import.meta.env.VITE_SCENARIO_TOKEN || ''
const CENTER = [18.53, 73.86]

const RISK_COLOR = { OK: '#1f9d55', AT_RISK: '#e3a008', CRITICAL: '#e02424' }
const C_COPILOT = '#1d4ed8'
const C_BASE = '#9ca3af'
const STATE_LABEL = {
  driving: 'Driving', at_stop: 'At stop', to_charger: 'Heading to charger', queued: 'Queued',
  charging: 'Charging', returning: 'Returning to hub', done: 'Route done', stranded: 'Stranded', waiting: 'Waiting',
}

// ------------------------------------------------------------------ live data
function useLiveSnapshot() {
  const [snap, setSnap] = useState(null)
  const [link, setLink] = useState('connecting')
  useEffect(() => {
    let ws, es, poll, stopped = false
    const onData = (d) => { setSnap(d); setLink('live') }
    const startPoll = () => {
      setLink('polling')
      poll = setInterval(() => fetch(`${GATEWAY}/snapshot`).then(r => r.json()).then(onData).catch(() => setLink('offline')), 2000)
    }
    const startSse = () => {
      try {
        es = new EventSource(`${GATEWAY}/stream`)
        es.onmessage = (e) => onData(JSON.parse(e.data))
        es.onerror = () => { es.close(); if (!stopped) startPoll() }
      } catch { startPoll() }
    }
    try {
      ws = new WebSocket(GATEWAY.replace(/^http/, 'ws') + '/ws')
      ws.onmessage = (e) => onData(JSON.parse(e.data))
      ws.onerror = () => { ws.close() }
      ws.onclose = () => { if (!stopped && !es && !poll) startSse() }
    } catch { startSse() }
    return () => { stopped = true; ws && ws.close(); es && es.close(); poll && clearInterval(poll) }
  }, [])
  return [snap, link]
}

async function sendScenario(body) {
  const r = await fetch(`${GATEWAY}/scenario`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', ...(TOKEN ? { 'x-scenario-token': TOKEN } : {}) },
    body: JSON.stringify(body),
  })
  if (!r.ok) throw new Error(await r.text())
  return r.json()
}

// ------------------------------------------------------------------ helpers
const hhmm = (ts) => (ts ? ts.slice(11, 16) : '--:--')
const fmt = (x, d = 0) => (x === undefined || x === null ? '–' : Number(x).toFixed(d))
const inr = (x) => Math.round(Number(x || 0)).toLocaleString('en-IN')
const tsMin = (ts) => (ts ? Number(ts.slice(11, 13)) * 60 + Number(ts.slice(14, 16)) : null)
const minLabel = (m) => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`
const socColor = (s) => (s < 20 ? '#e02424' : s < 40 ? '#e3a008' : '#1f9d55')
const nice = (m) => {
  if (!(m > 0)) return 1
  const p = 10 ** Math.floor(Math.log10(m)), f = m / p
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p
}

// The gateway only sends the current state, so the dashboard keeps its own
// history of the running simulated day (cleared when the sim clock restarts).
function useHistory(snap) {
  const ref = useRef({ pts: [], veh: {}, lastT: null })
  return useMemo(() => {
    const h = ref.current
    const t = tsMin(snap?.sim_ts)
    if (t === null) return h
    if (h.lastT !== null && t < h.lastT - 2) { h.pts = []; h.veh = {} }
    const vs = snap.vehicles || []
    for (const v of vs) {
      const a = h.veh[v.id] || (h.veh[v.id] = [])
      const last = a[a.length - 1]
      if (!last || last.t !== t) {
        a.push({ t, soc: v.soc, lat: v.lat, lon: v.lon })
        if (a.length > 900) a.shift()
      }
    }
    if (h.lastT !== t) {
      const c = snap.kpi?.copilot || {}, b = snap.kpi?.baseline || {}
      const socs = (f) => vs.filter(v => v.fleet === f).map(v => Number(v.soc)).filter(Number.isFinite)
      const sc = socs('copilot'), sb = socs('baseline')
      const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null)
      const min = (a) => (a.length ? Math.min(...a) : null)
      h.pts.push({
        t, qC: c.queue_min_total, qB: b.queue_min_total, sC: c.stops_done, sB: b.stops_done,
        socAvgC: avg(sc), socMinC: min(sc), socMinB: min(sb),
      })
      if (h.pts.length > 1500) h.pts.shift()
    }
    h.lastT = t
    return { ...h }
  }, [snap])
}

function useWidth() {
  const ref = useRef(null)
  const [w, setW] = useState(280)
  useEffect(() => {
    if (!ref.current || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(e => setW(e[0].contentRect.width))
    ro.observe(ref.current)
    return () => ro.disconnect()
  }, [])
  return [ref, w]
}

// ------------------------------------------------------------------ charts
function LineChart({ title, series, unit = '', digits = 0, yMax, refLine, height = 132 }) {
  const [ref, w] = useWidth()
  const [hover, setHover] = useState(null)
  const m = { l: 32, r: 8, t: 6, b: 18 }
  const clean = series.map(s => ({ ...s, points: s.points.filter(p => Number.isFinite(p[1])) }))
  const all = clean.flatMap(s => s.points)
  const has = all.length > 1
  const t0 = has ? Math.min(...all.map(p => p[0])) : 480
  const t1 = Math.max(has ? Math.max(...all.map(p => p[0])) : 0, t0 + 60)
  const ym = yMax ?? nice(Math.max(1, ...all.map(p => p[1])))
  const iw = Math.max(40, w - m.l - m.r), ih = height - m.t - m.b
  const x = (t) => m.l + ((t - t0) / (t1 - t0)) * iw
  const y = (v) => m.t + ih - (Math.min(v, ym) / ym) * ih
  const path = (pts) => pts.map((p, i) => `${i ? 'L' : 'M'}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join('')
  const span = t1 - t0
  const step = [30, 60, 120, 180, 240, 360].find(s => span / s <= 4) || 480
  const ticks = []
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) ticks.push(t)
  const near = (pts, t) => pts.reduce((best, p) => (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t) ? p : best), null)
  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    setHover(Math.max(t0, Math.min(t1, t0 + ((e.clientX - r.left - m.l) / iw) * span)))
  }
  return (
    <div className="chart" ref={ref}>
      <div className="chart-title">{title}{hover !== null && has && <span className="muted"> · {minLabel(hover)}</span>}</div>
      <div className="chart-legend">
        {clean.map(s => {
          const p = hover !== null ? near(s.points, hover) : s.points[s.points.length - 1]
          return (
            <span key={s.name}>
              <i className="swatch" style={{ background: s.color, opacity: s.dash ? 0.55 : 1 }} />
              {s.name} <b>{p ? fmt(p[1], digits) : '–'}{unit}</b>
            </span>
          )
        })}
      </div>
      <svg width={w} height={height} onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        {[0, 0.5, 1].map(f => (
          <g key={f}>
            <line x1={m.l} x2={m.l + iw} y1={y(ym * f)} y2={y(ym * f)} stroke="#e5e7eb" />
            <text x={m.l - 5} y={y(ym * f) + 3} textAnchor="end" className="axis">{fmt(ym * f, ym < 10 ? 1 : 0)}</text>
          </g>
        ))}
        {ticks.map(t => <text key={t} x={x(t)} y={height - 4} textAnchor="middle" className="axis">{minLabel(t)}</text>)}
        {refLine !== undefined && (
          <g>
            <line x1={m.l} x2={m.l + iw} y1={y(refLine.value)} y2={y(refLine.value)} stroke="#e02424" strokeDasharray="3 3" />
            <text x={m.l + iw} y={y(refLine.value) - 3} textAnchor="end" className="axis" fill="#e02424">{refLine.label}</text>
          </g>
        )}
        {has && clean.map(s => (
          <path key={s.name} d={path(s.points)} fill="none" stroke={s.color} strokeWidth="2"
            strokeDasharray={s.dash ? '4 3' : undefined} strokeLinejoin="round" />
        ))}
        {has && hover !== null && <line x1={x(hover)} x2={x(hover)} y1={m.t} y2={m.t + ih} stroke="#94a3b8" />}
        {!has && <text x={m.l + iw / 2} y={m.t + ih / 2} textAnchor="middle" className="axis">Collecting live data…</text>}
      </svg>
    </div>
  )
}

function CostBars({ rows }) {
  const max = Math.max(1, ...rows.flatMap(r => [r.copilot, r.baseline]))
  return (
    <div className="bars">
      <div className="chart-title">Energy cost per day <span className="muted">15 vehicles, same routes</span></div>
      {rows.map(r => (
        <div key={r.label} className="bar-row">
          <div className="bar-label">{r.label}</div>
          <div className="bar-pair">
            <div className="bar"><i style={{ width: `${(r.copilot / max) * 100}%`, background: C_COPILOT }} /><b>₹{inr(r.copilot)}</b></div>
            <div className="bar"><i style={{ width: `${(r.baseline / max) * 100}%`, background: C_BASE }} /><b>₹{inr(r.baseline)}</b></div>
          </div>
          <div className="bar-save good">−{fmt(((r.baseline - r.copilot) / r.baseline) * 100)}%</div>
        </div>
      ))}
      <div className="chart-legend">
        <span><i className="swatch" style={{ background: C_COPILOT }} />Copilot</span>
        <span><i className="swatch" style={{ background: C_BASE }} />Baseline (no copilot)</span>
      </div>
    </div>
  )
}

function Trends({ hist, chargers, onPickCharger }) {
  const [tab, setTab] = useState('live')
  const pts = hist.pts
  const line = (k) => pts.map(p => [p.t, p[k]])
  return (
    <section className="panel trends">
      <div className="tabs">
        <button className={tab === 'live' ? 'on' : ''} onClick={() => setTab('live')}>Live trends (today)</button>
        <button className={tab === 'chargers' ? 'on' : ''} onClick={() => setTab('chargers')}>Chargers and tariff</button>
      </div>
      {tab === 'live' && (
        <div className="chart-grid">
          <LineChart title="Time lost in charger queues" unit=" min" series={[
            { name: 'Copilot', color: C_COPILOT, points: line('qC') },
            { name: 'Baseline', color: C_BASE, points: line('qB') },
          ]} />
          <LineChart title="Deliveries completed" series={[
            { name: 'Copilot', color: C_COPILOT, points: line('sC') },
            { name: 'Baseline', color: C_BASE, points: line('sB') },
          ]} />
          <LineChart title="Fleet battery" unit="%" yMax={100} refLine={{ value: 20, label: 'reserve 20%' }} series={[
            { name: 'Avg', color: C_COPILOT, points: line('socAvgC') },
            { name: 'Lowest', color: C_COPILOT, dash: true, points: line('socMinC') },
            { name: 'Baseline lowest', color: C_BASE, points: line('socMinB') },
          ]} />
        </div>
      )}
      {tab === 'chargers' && (
        <div className="charger-grid">
          {chargers.map(c => (
            <button key={c.charger_id} className={`charger-card ${c.status}`} onClick={() => onPickCharger(c.charger_id)} title="Select as chaos target">
              <div><b>{c.charger_id}</b> <span className={`st ${c.status}`}>{c.status}</span></div>
              <div className="muted">{c.site}</div>
              <div>{fmt(c.effective_kw ?? c.power_kw, 1)} kW · ₹{c.tariff_inr_per_kwh}/kWh</div>
              <div className={c.queue_len ? 'bad' : 'muted'}>Queue {c.queue_len ?? 0}</div>
            </button>
          ))}
          {!chargers.length && <div className="muted small">Waiting for charger status…</div>}
        </div>
      )}
    </section>
  )
}

// ------------------------------------------------------------------ impact
function KpiCard({ label, copilot, baseline, unit = '', better = 'lower', digits = 0 }) {
  const c = Number(copilot ?? 0), b = Number(baseline ?? 0)
  const win = better === 'lower' ? c < b : c > b
  const tie = c === b
  return (
    <div className="kpi">
      <div className="kpi-label">{label}</div>
      <div className="kpi-row">
        <span className={`kpi-val ${tie ? '' : win ? 'good' : 'bad'}`}>{fmt(copilot, digits)}{unit}</span>
        <span className="kpi-vs">vs {fmt(baseline, digits)}{unit}</span>
      </div>
    </div>
  )
}

function Savings({ c, b, view }) {
  const cost = Number(b.energy_cost_inr ?? 0) - Number(c.energy_cost_inr ?? 0)
  const pct = b.energy_cost_inr ? (cost / b.energy_cost_inr) * 100 : 0
  const hrs = (Number(b.queue_min_total ?? 0) - Number(c.queue_min_total ?? 0)) / 60
  const ptsUp = Number(c.on_time_pct ?? 0) - Number(b.on_time_pct ?? 0)
  const more = c.stops_total ? Math.round((ptsUp / 100) * c.stops_total) : null
  const today = view === 'today'
  return (
    <div className="savings">
      <div className="save">
        <div className="save-val">{today ? 'At day end' : `₹${inr(cost)}`}</div>
        <div className="save-label">{today ? 'energy bill is compared once the baseline has charged overnight' : `energy saved per day (${fmt(pct)}% lower bill)`}</div>
      </div>
      <div className="save">
        <div className="save-val">{fmt(hrs, 1)} h</div>
        <div className="save-label">driver time not spent in charger queues</div>
      </div>
      <div className="save">
        <div className="save-val">{ptsUp >= 0 ? '+' : ''}{fmt(ptsUp, 1)} pts</div>
        <div className="save-label">on-time deliveries{more !== null && !today ? ` (about ${more} more on time)` : ''}</div>
      </div>
    </div>
  )
}

function ImpactPanel({ kpi, finalKpi }) {
  const hasFinal = Boolean(finalKpi?.copilot && finalKpi?.baseline)
  const [view, setView] = useState('eval')
  useEffect(() => { if (hasFinal) setView('final') }, [hasFinal])
  const pick = (e, f) => Object.fromEntries(Object.entries(e).map(([k, v]) => [k, v[f]]))
  let c = {}, b = {}, note = ''
  if (view === 'today') { c = kpi?.copilot || {}; b = kpi?.baseline || {}; note = `Running totals. Stops done ${c.stops_done ?? 0}/${c.stops_total ?? 0}.` }
  if (view === 'final') { c = finalKpi?.copilot || {}; b = finalKpi?.baseline || {}; note = 'Last completed simulated day, identical routes and seeds.' }
  if (view === 'eval') {
    c = pick(EVAL.stress, 'copilot'); b = pick(EVAL.stress, 'baseline')
    note = `Mean of ${EVAL.days} simulated stress days (heatwave, 2 charger faults, extra orders).`
  }
  const rows = [
    { label: 'Normal day', copilot: EVAL.normal.energy_cost_inr.copilot, baseline: EVAL.normal.energy_cost_inr.baseline },
    { label: 'Stress day', copilot: EVAL.stress.energy_cost_inr.copilot, baseline: EVAL.stress.energy_cost_inr.baseline },
  ]
  if (hasFinal) rows.push({ label: 'Last live day', copilot: finalKpi.copilot.energy_cost_inr, baseline: finalKpi.baseline.energy_cost_inr })
  return (
    <section className="panel">
      <h2>Impact <span className="muted">copilot vs baseline, same routes</span></h2>
      <div className="tabs">
        <button className={view === 'today' ? 'on' : ''} onClick={() => setView('today')}>Today so far</button>
        <button className={view === 'final' ? 'on' : ''} disabled={!hasFinal} onClick={() => setView('final')}>Last full day</button>
        <button className={view === 'eval' ? 'on' : ''} onClick={() => setView('eval')}>{EVAL.days}-day evaluation</button>
      </div>
      <Savings c={c} b={b} view={view} />
      <div className="kpis">
        <KpiCard label="On-time deliveries" copilot={c.on_time_pct} baseline={b.on_time_pct} unit="%" better="higher" digits={1} />
        <KpiCard label="Avg wait per charge" copilot={c.avg_queue_min} baseline={b.avg_queue_min} unit=" min" digits={1} />
        <KpiCard label="Strandings" copilot={c.strandings} baseline={b.strandings} digits={view === 'eval' ? 1 : 0} />
        <KpiCard label="Energy cost / day" copilot={c.energy_cost_inr} baseline={b.energy_cost_inr} unit=" ₹" />
      </div>
      <div className="muted small">{note} Simulated data.</div>
      <CostBars rows={rows} />
    </section>
  )
}

// ------------------------------------------------------------------ chaos, feed, driver
function ChaosPanel({ chargers, heatwave, target, setTarget }) {
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const fire = async (body, label) => {
    setBusy(true); setMsg('')
    try { await sendScenario(body); setMsg(`Sent: ${label}`) } catch (e) { setMsg(`Failed: ${e.message}`) }
    setBusy(false)
  }
  const ids = chargers.map(c => c.charger_id)
  const faulted = chargers.filter(c => c.status === 'faulted').map(c => c.charger_id)
  return (
    <section className="panel">
      <h2>Chaos panel <span className="muted">inject live events</span></h2>
      <div className="row">
        <select value={target} onChange={e => setTarget(e.target.value)}>
          <option value="auto">Busiest charger</option>
          {ids.map(id => <option key={id} value={id}>{id}</option>)}
        </select>
        <button disabled={busy} className="danger" onClick={() => fire({ cmd: 'charger_fault', target }, 'charger fault')}>Fail charger</button>
        <button disabled={busy || !faulted.length} onClick={() => faulted.forEach(t => fire({ cmd: 'charger_restore', target: t }, `restore ${t}`))}>Restore all</button>
      </div>
      <div className="row">
        <button disabled={busy} className={heatwave ? 'active' : ''} onClick={() => fire({ cmd: 'heatwave', on: !heatwave }, heatwave ? 'heatwave off' : 'heatwave on')}>
          {heatwave ? 'End heatwave' : 'Heatwave +8 °C'}
        </button>
        <button disabled={busy} onClick={() => fire({ cmd: 'extra_route', count: 3 }, '3 urgent extra routes')}>Urgent orders</button>
        <button disabled={busy} onClick={() => fire({ cmd: 'corrupt', count: 20 }, '20 corrupt packets')}>Corrupt packets</button>
        <button disabled={busy} onClick={() => fire({ cmd: 'reset' }, 'reset day')}>Reset day</button>
      </div>
      {msg && <div className="small muted">{msg}</div>}
    </section>
  )
}

function Feed({ alerts, onPick }) {
  const label = { critical: 'CRITICAL', escalated: 'ESCALATED', rerouted: 'RE-ROUTED', decision: 'PLAN', geofence: 'GEOFENCE', rule: 'RULE ALERT' }
  return (
    <section className="panel feed">
      <h2>Decisions and alerts <span className="muted">every one with a reason</span></h2>
      {!alerts?.length && <div className="muted small">Waiting for the first decision…</div>}
      {alerts?.map((a, i) => (
        <div key={i} className={`feed-item ${a.kind}`} onClick={() => onPick(a.vehicle_id)}>
          <div className="feed-head">
            <span className={`tag ${a.kind}`}>{label[a.kind] || a.kind}</span>
            <b>{a.vehicle_id}</b>
            <span className="muted">{hhmm(a.ts)}</span>
            <span className="muted">{a.action?.replaceAll('_', ' ').toLowerCase()} {a.charger_id || ''}</span>
          </div>
          <div className="small">{a.reason}</div>
        </div>
      ))}
    </section>
  )
}

function Meter({ label, value, max, color, unit }) {
  return (
    <div className="meter">
      <span className="muted">{label}</span>
      <div className="meter-track"><i style={{ width: `${Math.max(0, Math.min(100, (Number(value || 0) / max) * 100))}%`, background: color }} /></div>
      <b>{fmt(value)}{unit}</b>
    </div>
  )
}

function DriverCard({ v, track, onClose }) {
  if (!v) return (
    <section className="panel driver"><h2>Driver view</h2><div className="muted small">Click a vehicle on the map or in the feed.</div></section>
  )
  let headline = 'Continue your route.'
  if (v.action === 'CHARGE_NOW' && v.charger_id) headline = `Go to ${v.charger_id} now. Your slot is held.`
  if (v.state === 'charging') headline = `Charging at ${v.charger_id || 'charger'}. Unplug when the app says.`
  if (v.state === 'queued') headline = 'In the queue. Stay put, you are next soon.'
  if (v.action === 'CHARGE_AFTER_ROUTE') headline = 'Finish your stops, then charge at the hub after 22:00.'
  if (v.state === 'stranded') headline = 'Stranded. Roadside help dispatched.'
  const kmMax = Math.max(10, Number(v.range_km || 0), Number(v.km_left || 0))
  return (
    <section className="panel driver">
      <h2>Driver view <span className="muted">{v.id} · {STATE_LABEL[v.state] || v.state}</span>
        <button className="link" onClick={onClose}>clear</button></h2>
      <div className={`driver-headline ${v.risk}`}>{headline}</div>
      <Meter label="Battery" value={v.soc} max={100} color={socColor(v.soc)} unit="%" />
      {v.range_km !== null && v.range_km !== undefined && (
        <>
          <Meter label="Range" value={v.range_km} max={kmMax} color={Number(v.range_km) >= Number(v.km_left) ? '#1f9d55' : '#e02424'} unit=" km" />
          <Meter label="Route left" value={v.km_left} max={kmMax} color="#64748b" unit=" km" />
        </>
      )}
      <div className="driver-grid">
        <div><span className="muted">Pack temp</span><b className={v.heat ? 'bad' : ''}>{fmt(v.temp, 1)} °C</b></div>
        <div><span className="muted">Wh/km (learned)</span><b>{fmt(v.wh_per_km, 1)}</b></div>
        <div><span className="muted">Speed</span><b>{fmt(v.speed)} km/h</b></div>
      </div>
      <LineChart title="Battery today" unit="%" yMax={100} height={110} refLine={{ value: 20, label: 'reserve 20%' }}
        series={[{ name: v.id, color: C_COPILOT, points: (track || []).map(p => [p.t, p.soc]) }]} />
      <div className="small muted why">Why: {v.reason || '—'}</div>
    </section>
  )
}

// ------------------------------------------------------------------ map
const iconCache = new Map()
function vehicleIcon({ color, soc, base, selected, flip, badge, dim, label }) {
  const bucket = Math.round(Math.max(0, Math.min(100, soc || 0)) / 5) * 5
  const key = [color, bucket, base, selected, flip, badge, dim, label].join('|')
  if (iconCache.has(key)) return iconCache.get(key)
  const s = base ? 0.72 : selected ? 1.3 : 1
  const w = Math.round(34 * s), h = Math.round(24 * s)
  const html = `
    <div class="veh${base ? ' base' : ''}${selected ? ' sel' : ''}${dim ? ' dim' : ''}">
      ${label ? `<div class="veh-label">${label}</div>` : ''}
      <svg viewBox="0 0 34 24" width="${w}" height="${h}" style="transform:scaleX(${flip ? -1 : 1})">
        <rect x="2" y="4" width="17" height="12" rx="2" fill="${color}" stroke="#fff" stroke-width="1.5"/>
        <path d="M19 7h6l6 6v3H19z" fill="${color}" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/>
        <path d="M21.2 9h3l2.9 3.4h-5.9z" fill="#e0f2fe"/>
        <circle cx="8" cy="18.5" r="3.3" fill="#111827" stroke="#fff" stroke-width="1.2"/>
        <circle cx="25.5" cy="18.5" r="3.3" fill="#111827" stroke="#fff" stroke-width="1.2"/>
      </svg>
      ${badge ? `<span class="veh-badge">${badge}</span>` : ''}
      ${base ? '' : `<div class="veh-soc"><i style="width:${bucket}%;background:${socColor(bucket)}"></i></div>`}
    </div>`
  const icon = L.divIcon({ html, className: 'veh-icon', iconSize: [w, h + 8], iconAnchor: [w / 2, h / 2 + 2] })
  iconCache.set(key, icon)
  return icon
}

function chargerIcon(c, isTarget) {
  const key = ['ch', c.status, c.queue_len || 0, c.public, isTarget].join('|')
  if (iconCache.has(key)) return iconCache.get(key)
  const html = `
    <div class="chg ${c.status}${c.public ? ' public' : ' hub'}${isTarget ? ' target' : ''}">
      <svg viewBox="0 0 24 24" width="14" height="14"><path d="M13 2 5 13.5h5.5L9.5 22 19 9.5h-6z" fill="currentColor"/></svg>
      ${c.queue_len ? `<span class="chg-q">${c.queue_len}</span>` : ''}
    </div>`
  const icon = L.divIcon({ html, className: 'chg-icon', iconSize: [28, 28], iconAnchor: [14, 14] })
  iconCache.set(key, icon)
  return icon
}

function MapControl({ vehicles, selected }) {
  const map = useMap()
  const once = useRef(false)
  useEffect(() => { if (!once.current) { map.setView(CENTER, 12); once.current = true } }, [map])
  const sel = vehicles.find(v => v.id === selected)
  useEffect(() => {
    if (sel) map.flyTo([sel.lat, sel.lon], Math.max(map.getZoom(), 13), { duration: 0.6 })
  }, [selected]) // eslint-disable-line react-hooks/exhaustive-deps
  const box = useRef(null)
  useEffect(() => { if (box.current) { L.DomEvent.disableClickPropagation(box.current); L.DomEvent.disableScrollPropagation(box.current) } }, [])
  const fit = () => {
    const pts = vehicles.filter(v => v.fleet === 'copilot').map(v => [v.lat, v.lon])
    if (pts.length) map.fitBounds(pts, { padding: [40, 40] })
  }
  return (
    <div className="map-overlay" ref={box}>
      <button onClick={fit}>Fit fleet</button>
      <div className="legend">
        <div><i className="dot" style={{ background: RISK_COLOR.OK }} />On track</div>
        <div><i className="dot" style={{ background: RISK_COLOR.AT_RISK }} />At risk</div>
        <div><i className="dot" style={{ background: RISK_COLOR.CRITICAL }} />Critical</div>
        <div><i className="dot" style={{ background: '#9ca3af' }} />Route done</div>
        <div><i className="dot ring" />Charger (red = faulted)</div>
        <div className="muted">Bar under vehicle = battery</div>
      </div>
    </div>
  )
}

const FILTERS = {
  all: () => true,
  ok: v => v.risk === 'OK',
  risk: v => v.risk === 'AT_RISK',
  crit: v => v.risk === 'CRITICAL' && v.state !== 'charging',
  charging: v => v.state === 'charging',
}

function FleetMap({ vehicles, chargers, showBaseline, selected, onPick, hist, filter, target, onPickCharger }) {
  const shown = vehicles.filter(v => showBaseline || v.fleet === 'copilot')
  const sel = vehicles.find(v => v.id === selected)
  const trail = (hist.veh[selected] || []).slice(-90).map(p => [p.lat, p.lon])
  const facing = (id) => {
    const a = hist.veh[id] || []
    for (let i = a.length - 1; i > 0; i--) if (a[i].lon !== a[i - 1].lon) return a[i].lon < a[i - 1].lon
    return false
  }
  return (
    <MapContainer center={CENTER} zoom={12} className="map">
      <MapControl vehicles={vehicles} selected={selected} />
      <TileLayer attribution='&copy; OpenStreetMap contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
      {trail.length > 1 && <Polyline positions={trail} pathOptions={{ color: C_COPILOT, weight: 4, opacity: 0.55 }} />}
      {shown.filter(v => v.fleet === 'copilot' && v.action === 'CHARGE_NOW' && v.charger_lat && v.state !== 'charging').map(v => (
        <Polyline key={`l-${v.id}`} positions={[[v.lat, v.lon], [v.charger_lat, v.charger_lon]]}
          pathOptions={{ color: RISK_COLOR[v.risk] || '#555', weight: selected === v.id ? 3 : 2, dashArray: '6 6' }} />
      ))}
      {chargers.filter(c => c.fleet === 'copilot').map(c => (
        <Marker key={c.charger_id} position={[c.lat, c.lon]} icon={chargerIcon(c, target === c.charger_id)} zIndexOffset={-500}>
          <Tooltip direction="top" offset={[0, -12]}><b>{c.charger_id}</b> · {c.site} · {c.status}</Tooltip>
          <Popup>
            <div className="pop">
              <b>{c.charger_id}</b> · {c.site}<br />
              Status: <b className={c.status === 'faulted' ? 'bad' : ''}>{c.status}</b>{c.occupant ? ` (${c.occupant})` : ''}<br />
              Queue: {c.queue_len ?? 0} · {c.power_kw} kW{c.site_cap_kw ? ` (site cap ${c.site_cap_kw} kW, now ${c.effective_kw} kW)` : ''}<br />
              Tariff now: ₹{c.tariff_inr_per_kwh}/kWh · {c.public ? 'public' : 'own hub'}<br />
              <button onClick={() => onPickCharger(c.charger_id)}>Use as chaos target</button>
            </div>
          </Popup>
        </Marker>
      ))}
      {shown.map(v => {
        const base = v.fleet === 'baseline'
        const color = base ? '#9ca3af' : v.state === 'stranded' ? '#111827' : v.state === 'done' ? '#9ca3af' : RISK_COLOR[v.risk] || '#555'
        const badge = v.state === 'stranded' ? '!' : v.state === 'charging' ? '⚡' : v.state === 'queued' ? '⏳' : ''
        const dim = !base && filter !== 'all' && !FILTERS[filter](v)
        const isSel = selected === v.id
        return (
          <Marker key={v.id} position={[v.lat, v.lon]} zIndexOffset={isSel ? 1000 : base ? -200 : 0}
            icon={vehicleIcon({ color, soc: v.soc, base, selected: isSel, flip: facing(v.id), badge, dim, label: isSel ? v.id : '' })}
            eventHandlers={{ click: () => onPick(v.id) }}>
            <Tooltip direction="top" offset={[0, -14]}>
              <b>{v.id}</b> · {STATE_LABEL[v.state] || v.state}<br />
              Battery {fmt(v.soc)}%{v.range_km != null ? ` · range ${fmt(v.range_km)} km vs ${fmt(v.km_left)} km left` : ''}{v.heat ? ' · heat' : ''}<br />
              {v.reason ? <span>{v.reason}</span> : <span>{base ? 'Baseline fleet (no copilot)' : v.risk}</span>}
            </Tooltip>
          </Marker>
        )
      })}
      {sel && sel.charger_lat && sel.state !== 'charging' && sel.action !== 'CHARGE_NOW' && (
        <Polyline positions={[[sel.lat, sel.lon], [sel.charger_lat, sel.charger_lon]]} pathOptions={{ color: '#64748b', weight: 2, dashArray: '4 6' }} />
      )}
    </MapContainer>
  )
}

// ------------------------------------------------------------------ app
export default function App() {
  const [snap, link] = useLiveSnapshot()
  const hist = useHistory(snap)
  const [selected, setSelected] = useState(null)
  const [showBaseline, setShowBaseline] = useState(false)
  const [filter, setFilter] = useState('all')
  const [target, setTarget] = useState('auto')
  const vehicles = snap?.vehicles || []
  const chargers = snap?.chargers || []
  const copilot = vehicles.filter(v => v.fleet === 'copilot')
  const copilotChargers = chargers.filter(c => c.fleet === 'copilot')
  const counts = useMemo(() => ({
    all: copilot.length,
    ok: copilot.filter(FILTERS.ok).length,
    risk: copilot.filter(FILTERS.risk).length,
    crit: copilot.filter(FILTERS.crit).length,
    charging: copilot.filter(FILTERS.charging).length,
  }), [vehicles])
  const heatwave = snap?.kpi?.copilot?.heatwave
  const sel = vehicles.find(v => v.id === selected)
  const chip = (key, label, color) => (
    <button className={`chip ${filter === key ? 'on' : ''}`} onClick={() => setFilter(filter === key ? 'all' : key)}>
      {color && <i className="dot" style={{ background: color }} />}{label} {counts[key]}
    </button>
  )

  return (
    <div className="app">
      <header>
        <div className="brand">
          <span className="logo">⚡</span>
          <div>
            <h1>EV Charge Copilot</h1>
            <div className="muted small">Real-time range &amp; charging orchestration · e-3W delivery fleet, Pune · streaming on Condense</div>
          </div>
        </div>
        <div className="status">
          <span className="clock">{hhmm(snap?.sim_ts)}</span>
          {heatwave && <span className="pill heat">Heatwave</span>}
          <span className={`pill ${link}`}>{link}</span>
        </div>
      </header>
      <div className="strip">
        {chip('all', 'All vehicles')}
        {chip('ok', 'On track', RISK_COLOR.OK)}
        {chip('risk', 'At risk', RISK_COLOR.AT_RISK)}
        {chip('crit', 'Critical', RISK_COLOR.CRITICAL)}
        {chip('charging', 'Charging', '#93c5fd')}
        <span className="muted">Decisions {snap?.decisions ?? 0}</span>
        <span className="muted">Bad packets caught {snap?.dead_letters ?? 0}</span>
        <label className="toggle"><input type="checkbox" checked={showBaseline} onChange={e => setShowBaseline(e.target.checked)} /> Show baseline fleet</label>
      </div>
      <main>
        <div className="left">
          <FleetMap vehicles={vehicles} chargers={chargers} showBaseline={showBaseline} selected={selected}
            onPick={setSelected} hist={hist} filter={filter} target={target} onPickCharger={setTarget} />
          <Trends hist={hist} chargers={copilotChargers} onPickCharger={setTarget} />
        </div>
        <div className="right">
          <ImpactPanel kpi={snap?.kpi} finalKpi={snap?.final_kpi} />
          <DriverCard v={sel} track={hist.veh[selected]} onClose={() => setSelected(null)} />
          <ChaosPanel chargers={copilotChargers} heatwave={heatwave} target={target} setTarget={setTarget} />
          <Feed alerts={snap?.alerts} onPick={setSelected} />
        </div>
      </main>
      <footer className="muted small">All vehicle, charger and tariff data is synthetic. Pipeline: simulator → validator → battery state → range check → charge planner → alert router → gateway, all on Condense.</footer>
    </div>
  )
}
