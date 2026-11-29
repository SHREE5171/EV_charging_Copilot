import React, { useEffect, useMemo, useRef, useState } from 'react'
import { MapContainer, TileLayer, CircleMarker, Polyline, Tooltip, useMap } from 'react-leaflet'
import EVAL from './impact.json'

const GATEWAY = (import.meta.env.VITE_GATEWAY_URL || 'http://localhost:8000').replace(/\/$/, '')
const TOKEN = import.meta.env.VITE_SCENARIO_TOKEN || ''
const CENTER = [18.53, 73.86]

const RISK_COLOR = { OK: '#1f9d55', AT_RISK: '#e3a008', CRITICAL: '#e02424' }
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

function FitOnce() {
  const map = useMap()
  useEffect(() => { map.setView(CENTER, 12) }, [map])
  return null
}

// ------------------------------------------------------------------ components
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

function ImpactPanel({ kpi, finalKpi }) {
  const hasFinal = Boolean(finalKpi?.copilot && finalKpi?.baseline)
  const [view, setView] = useState('eval')
  useEffect(() => { if (hasFinal) setView('final') }, [hasFinal])
  let c = {}, b = {}, note = ''
  if (view === 'today') { c = kpi?.copilot || {}; b = kpi?.baseline || {}; note = `Running totals; baseline pays for its overnight charging at end of day. Stops done ${c.stops_done ?? 0}/${c.stops_total ?? 0}.` }
  if (view === 'final') { c = finalKpi?.copilot || {}; b = finalKpi?.baseline || {}; note = 'Last completed simulated day, identical routes and seeds.' }
  if (view === 'eval') {
    const e = EVAL.stress
    const pick = (f) => Object.fromEntries(Object.entries(e).map(([k, v]) => [k, v[f]]))
    c = pick('copilot'); b = pick('baseline')
    note = `Mean of ${EVAL.days} simulated stress days (heatwave, 2 charger faults, extra orders). Normal days: on-time ${EVAL.normal.on_time_pct.copilot}% vs ${EVAL.normal.on_time_pct.baseline}%.`
  }
  return (
    <section className="panel">
      <h2>Impact <span className="muted">copilot vs baseline, same routes</span></h2>
      <div className="tabs">
        <button className={view === 'today' ? 'on' : ''} onClick={() => setView('today')}>Today so far</button>
        <button className={view === 'final' ? 'on' : ''} disabled={!hasFinal} onClick={() => setView('final')}>Last full day</button>
        <button className={view === 'eval' ? 'on' : ''} onClick={() => setView('eval')}>{EVAL.days}-day evaluation</button>
      </div>
      <div className="kpis">
        <KpiCard label="On-time deliveries" copilot={c.on_time_pct} baseline={b.on_time_pct} unit="%" better="higher" digits={1} />
        <KpiCard label="Avg wait per charge" copilot={c.avg_queue_min} baseline={b.avg_queue_min} unit=" min" digits={1} />
        <KpiCard label="Strandings" copilot={c.strandings} baseline={b.strandings} digits={view === 'eval' ? 1 : 0} />
        <KpiCard label="Energy cost / day" copilot={c.energy_cost_inr} baseline={b.energy_cost_inr} unit=" ₹" />
      </div>
      <div className="muted small">{note} Simulated data.</div>
    </section>
  )
}

function ChaosPanel({ chargers, heatwave }) {
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [target, setTarget] = useState('auto')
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

function DriverCard({ v }) {
  if (!v) return (
    <section className="panel driver"><h2>Driver view</h2><div className="muted small">Click a vehicle on the map or in the feed.</div></section>
  )
  let headline = 'Continue your route.'
  if (v.action === 'CHARGE_NOW' && v.charger_id) headline = `Go to ${v.charger_id} now. Your slot is held.`
  if (v.state === 'charging') headline = `Charging at ${v.charger_id || 'charger'}. Unplug when the app says.`
  if (v.state === 'queued') headline = 'In the queue. Stay put, you are next soon.'
  if (v.action === 'CHARGE_AFTER_ROUTE') headline = 'Finish your stops, then charge at the hub after 22:00.'
  if (v.state === 'stranded') headline = 'Stranded. Roadside help dispatched.'
  return (
    <section className="panel driver">
      <h2>Driver view <span className="muted">{v.id}</span></h2>
      <div className={`driver-headline ${v.risk}`}>{headline}</div>
      <div className="driver-grid">
        <div><span className="muted">Battery</span><b>{fmt(v.soc)}%</b></div>
        <div><span className="muted">Range</span><b>{fmt(v.range_km)} km</b></div>
        <div><span className="muted">Route left</span><b>{fmt(v.km_left)} km</b></div>
        <div><span className="muted">Pack temp</span><b className={v.heat ? 'bad' : ''}>{fmt(v.temp, 1)} °C</b></div>
        <div><span className="muted">Wh/km (learned)</span><b>{fmt(v.wh_per_km, 1)}</b></div>
        <div><span className="muted">Status</span><b>{STATE_LABEL[v.state] || v.state}</b></div>
      </div>
      <div className="small muted why">Why: {v.reason || '—'}</div>
    </section>
  )
}

function FleetMap({ vehicles, chargers, showBaseline, selected, onPick }) {
  const shown = vehicles.filter(v => showBaseline || v.fleet === 'copilot')
  return (
    <MapContainer center={CENTER} zoom={12} className="map" preferCanvas>
      <FitOnce />
      <TileLayer attribution='&copy; OpenStreetMap contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
      {shown.filter(v => v.fleet === 'copilot' && v.action === 'CHARGE_NOW' && v.charger_lat && v.state !== 'charging').map(v => (
        <Polyline key={`l-${v.id}`} positions={[[v.lat, v.lon], [v.charger_lat, v.charger_lon]]}
          pathOptions={{ color: RISK_COLOR[v.risk] || '#555', weight: 2, dashArray: '6 6' }} />
      ))}
      {chargers.filter(c => c.fleet === 'copilot').map(c => (
        <CircleMarker key={c.charger_id} center={[c.lat, c.lon]} radius={c.public ? 9 : 11}
          pathOptions={{ color: c.status === 'faulted' ? '#e02424' : '#1e40af', weight: 3,
            fillColor: c.status === 'faulted' ? '#fde8e8' : c.status === 'occupied' ? '#93c5fd' : '#ffffff', fillOpacity: 1 }}>
          <Tooltip>
            <b>{c.charger_id}</b> · {c.site}<br />
            {c.status}{c.queue_len ? ` · queue ${c.queue_len}` : ''} · {c.power_kw} kW
            {c.site_cap_kw ? ` (site cap ${c.site_cap_kw} kW, now ${c.effective_kw} kW)` : ''}<br />
            ₹{c.tariff_inr_per_kwh}/kWh
          </Tooltip>
        </CircleMarker>
      ))}
      {shown.map(v => {
        const color = v.state === 'stranded' ? '#111827' : v.state === 'done' ? '#9ca3af' : RISK_COLOR[v.risk] || '#555'
        const base = v.fleet === 'baseline'
        return (
          <CircleMarker key={v.id} center={[v.lat, v.lon]} radius={selected === v.id ? 9 : base ? 4 : 6}
            eventHandlers={{ click: () => onPick(v.id) }}
            pathOptions={{ color: base ? '#6b7280' : '#ffffff', weight: base ? 1 : 2, fillColor: base ? '#d1d5db' : color, fillOpacity: base ? 0.7 : 1 }}>
            <Tooltip>
              <b>{v.id}</b> · {STATE_LABEL[v.state] || v.state}<br />SoC {fmt(v.soc)}% · {v.risk}{v.heat ? ' · heat' : ''}
            </Tooltip>
          </CircleMarker>
        )
      })}
    </MapContainer>
  )
}

// ------------------------------------------------------------------ app
export default function App() {
  const [snap, link] = useLiveSnapshot()
  const [selected, setSelected] = useState(null)
  const [showBaseline, setShowBaseline] = useState(false)
  const vehicles = snap?.vehicles || []
  const chargers = snap?.chargers || []
  const copilot = vehicles.filter(v => v.fleet === 'copilot')
  const counts = useMemo(() => ({
    ok: copilot.filter(v => v.risk === 'OK').length,
    risk: copilot.filter(v => v.risk === 'AT_RISK').length,
    crit: copilot.filter(v => v.risk === 'CRITICAL' && v.state !== 'charging').length,
    charging: copilot.filter(v => v.state === 'charging').length,
  }), [vehicles])
  const heatwave = snap?.kpi?.copilot?.heatwave
  const sel = vehicles.find(v => v.id === selected)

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
        <span><i className="dot" style={{ background: RISK_COLOR.OK }} />On track {counts.ok}</span>
        <span><i className="dot" style={{ background: RISK_COLOR.AT_RISK }} />At risk {counts.risk}</span>
        <span><i className="dot" style={{ background: RISK_COLOR.CRITICAL }} />Critical {counts.crit}</span>
        <span><i className="dot" style={{ background: '#93c5fd' }} />Charging {counts.charging}</span>
        <span className="muted">Decisions {snap?.decisions ?? 0}</span>
        <span className="muted">Bad packets caught {snap?.dead_letters ?? 0}</span>
        <label className="toggle"><input type="checkbox" checked={showBaseline} onChange={e => setShowBaseline(e.target.checked)} /> Show baseline fleet</label>
      </div>
      <main>
        <div className="left">
          <FleetMap vehicles={vehicles} chargers={chargers} showBaseline={showBaseline} selected={selected} onPick={setSelected} />
        </div>
        <div className="right">
          <ImpactPanel kpi={snap?.kpi} finalKpi={snap?.final_kpi} />
          <ChaosPanel chargers={chargers.filter(c => c.fleet === 'copilot')} heatwave={heatwave} />
          <DriverCard v={sel} />
          <Feed alerts={snap?.alerts} onPick={setSelected} />
        </div>
      </main>
      <footer className="muted small">All vehicle, charger and tariff data is synthetic. Pipeline: simulator → validator → battery state → range check → charge planner → alert router → gateway, all on Condense.</footer>
    </div>
  )
}
