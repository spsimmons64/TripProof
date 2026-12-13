import { useState } from 'react'
import { api } from '../lib/api.js'
import { count } from '../lib/format.js'
import { Loading, Tile, useLoad } from '../components/ui.jsx'

// Visits to the public site (tripproofonline.com): by where people came from, by campaign and by
// page, and how many pressed Sign Up.
const PERIODS = [['30', 'Last 30 Days'], ['7', 'Last 7 Days'], ['today', 'Today'], ['90', 'Last 90 Days'], ['all', 'All Time']]
const COLOUR = { facebook: '#1877f2', linkedin: '#0a66c2', email: 'var(--orange)', search: 'var(--green)',
  direct: 'var(--teal-300)', other: '#9a8f88' }

function Dot({ source }) {
  return <span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: 3, marginRight: 8, background: COLOUR[source] }} />
}

export default function Visitors() {
  const [period, setPeriod] = useState('30')
  const [d, error] = useLoad(() => api.get(`/admin/site-visitors?period=${period}`), [period])
  const said = PERIODS.find(([k]) => k === period)[1].toLowerCase()
  const top = d && [...d.sources].sort((a, b) => b.visits - a.visits)[0]
  const most = d ? Math.max(1, ...d.sources.map((s) => s.visits)) : 1

  return (
    <div className="stack">
      <div className="pagehead">
        <h1>Website Visitors</h1>
        <select value={period} onChange={(e) => setPeriod(e.target.value)} aria-label="Period">
          {PERIODS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>
      </div>
      {!d ? <Loading error={error} /> : <>
        <div className="grid cols-4">
          <Tile className="hero fill-orange" label="Visits" value={count(d.visits)} sub={said} />
          <Tile className="fill-teal" label="Unique Visitors" value={count(d.visitors)} sub="by browser" />
          <Tile className="fill-light" label="Sign Up Clicks" value={count(d.signups)}
            sub={d.visits ? `${(d.signups / d.visits * 100).toFixed(1)}% of visits` : 'N/A'} />
          <Tile label="Top Source" value={top && top.visits ? top.label : 'N/A'} sub={top && top.visits ? `${count(top.visits)} visits` : ''} />
        </div>

        <div className="grid cols-2">
          <div className="card">
            <h2>By Source</h2>
            <div className="tablewrap"><table>
              <thead><tr><th>Source</th><th className="num">Visits</th><th className="num">Visitors</th>
                <th className="num">Sign Up Clicks</th><th style={{ width: '28%' }} /></tr></thead>
              <tbody>{d.sources.map((s) => (
                <tr key={s.source}>
                  <td><Dot source={s.source} />{s.label}</td>
                  <td className="num">{count(s.visits)}</td>
                  <td className="num">{count(s.visitors)}</td>
                  <td className="num">{count(s.signups)}</td>
                  <td><div style={{ height: 10, borderRadius: 5, background: 'var(--teal-100)', overflow: 'hidden' }}>
                    <div style={{ height: '100%', width: `${s.visits / most * 100}%`, background: COLOUR[s.source] }} />
                  </div></td>
                </tr>
              ))}</tbody>
            </table></div>
          </div>

          <div className="card">
            <h2>By Campaign</h2>
            {d.campaigns.length === 0 ? <div className="muted">No tagged campaign links visited {said}.</div> : (
              <div className="tablewrap"><table>
                <thead><tr><th>Campaign</th><th>Source</th><th className="num">Visits</th><th className="num">Sign Up Clicks</th></tr></thead>
                <tbody>{d.campaigns.map((c) => (
                  <tr key={`${c.campaign}${c.source}`}>
                    <td>{c.campaign}</td><td><Dot source={c.source} />{c.label}</td>
                    <td className="num">{count(c.visits)}</td><td className="num">{count(c.signups)}</td>
                  </tr>
                ))}</tbody>
              </table></div>
            )}
          </div>
        </div>

        <div className="card">
          <h2>Pages</h2>
          {d.pages.length === 0 ? <div className="muted">No visits {said}.</div> : (
            <div className="tablewrap"><table>
              <thead><tr><th>Page</th><th className="num">Visits</th><th className="num">Visitors</th></tr></thead>
              <tbody>{d.pages.map((p) => (
                <tr key={p.page}><td>{p.page}</td><td className="num">{count(p.visits)}</td><td className="num">{count(p.visitors)}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      </>}
    </div>
  )
}
