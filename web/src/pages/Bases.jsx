import { useState } from 'react'
import { Loader2, Plus } from 'lucide-react'
import { api } from '../lib/api.js'
import { Loading, useLoad } from '../components/ui.jsx'
import { Modal } from '../admin/common.jsx'
import DataGrid, { useGridParams } from '../components/DataGrid.jsx'
import { US_STATES } from '../admin/CustomerProfile.jsx'
import { ZipInput } from '../components/MaskedInput.jsx'

// The bases the company dispatches from: the main one and its sub-bases. A trip is the base's that
// covers the state it is picked up in; one picked up anywhere no base covers is the main base's.
const BLANK = { name: '', address1: '', address2: '', city: '', state: '', zip: '', ismain: false, states: [] }

export default function Bases() {
  const [data, error, reload] = useLoad(() => api.get('/company/bases'), [])
  const [editing, setEditing] = useState(null)
  const g = useGridParams({ defaultSort: 'name', defaultDir: 'asc' })

  if (!data) return <Loading error={error} page />
  const flip = g.dir === 'desc' ? -1 : 1
  const all = [...data.bases].sort((a, b) => {
    if (a.ismain !== b.ismain) return a.ismain ? -1 : 1
    const x = a[g.sort] ?? '', y = b[g.sort] ?? ''
    if (x === y) return a.name.localeCompare(b.name)
    return (x > y ? 1 : -1) * flip
  })
  const page = all.slice((g.page - 1) * g.pagesize, g.page * g.pagesize)
  const address = (b) => [b.address1, b.address2, b.city, [b.state, b.zip].filter(Boolean).join(' ')]
    .filter(Boolean).join(', ')

  return (
    <div className="fill">
      <div className="pagehead">
        <div>
          <h1>Bases</h1>
        </div>
        <button type="button" className="primary" onClick={() => setEditing({ ...BLANK })}>
          <Plus size={14} /> Add A Base
        </button>
      </div>
      <DataGrid
        columns={[
          { id: 'name', label: 'Base', width: '18%' },
          { id: 'address1', label: 'Address' },
          { id: 'states', label: 'States Covered', width: '20%', sortable: false },
          { id: 'dispatchers', label: 'Dispatchers', width: 140, numeric: true },
          { id: 'drivers', label: 'Drivers', width: 110, numeric: true },
          { id: 'vehicles', label: 'Vehicles', width: 110, numeric: true },
        ]}
        rows={page}
        rowKey={(x) => x.recordid}
        sort={g.sort} dir={g.dir} onSort={g.onSort}
        pager={g.pager(all.length, 'base')}
        onRowClick={(x) => setEditing(x)}
        empty="No bases."
        cells={(x) => [
          <b>{x.name}{x.ismain ? ' (Main)' : ''}</b>,
          address(x) || '-',
          x.states.length ? x.states.join(', ') : '-',
          x.dispatchers, x.drivers, x.vehicles,
        ]} />
      {editing && (
        <BaseDialog held={editing} bases={data.bases} onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); reload() }} />
      )}
    </div>
  )
}

function BaseDialog({ held, bases, onClose, onSaved }) {
  const made = Boolean(held.recordid)
  const [f, setF] = useState({ ...BLANK, ...held, address2: held.address2 || '', states: held.states || [] })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const up = (k) => (e) => setF({ ...f, [k]: e.target.value.toUpperCase() })
  // A state another base covers is that base's; it is freed by taking it off there first.
  const taken = Object.fromEntries(bases.filter((b) => b.recordid !== held.recordid)
    .flatMap((b) => b.states.map((s) => [s, b.name])))
  const flip = (s) => setF({ ...f, states: f.states.includes(s) ? f.states.filter((x) => x !== s) : [...f.states, s] })
  const missing = ['name', 'address1', 'city', 'state', 'zip'].some((k) => !(f[k] || '').trim())

  const save = async () => {
    setBusy(true); setErr(null)
    const body = { name: f.name, address1: f.address1, address2: f.address2 || null, city: f.city, state: f.state,
                   zip: f.zip, ismain: f.ismain, states: f.states }
    try {
      if (made) await api.put(`/company/bases/${held.recordid}`, body)
      else await api.post('/company/bases', body)
      onSaved()
    } catch (e) { setErr(e.message); setBusy(false) }
  }

  return (
    <Modal title={made ? 'Base' : 'Add A Base'} onClose={onClose} width={720} footer={<>
      <button type="button" onClick={onClose}>Cancel</button>
      <button type="button" className="primary" disabled={busy || missing} onClick={save}>
        {busy ? <Loader2 size={15} className="spin" /> : 'Save'}
      </button>
    </>}>
      <div className="stack">
        {err && <div className="notice bad">{err}</div>}
        <div className="profileform">
          <label className="field span-4">Base Name *
            <input value={f.name} className="upper" onChange={up('name')} autoFocus />
          </label>
          <label className="field check span-2">
            <input type="checkbox" checked={f.ismain} disabled={made && held.ismain}
              onChange={(e) => setF({ ...f, ismain: e.target.checked })} />
            <span>Main Base</span>
          </label>
          <label className="field span-4">Address *
            <input value={f.address1} className="upper" onChange={up('address1')} />
          </label>
          <label className="field span-2">Suite / Unit
            <input value={f.address2} className="upper" onChange={up('address2')} />
          </label>
          <label className="field span-3">City *
            <input value={f.city} className="upper" onChange={up('city')} />
          </label>
          <label className="field span-1">State *
            <select value={f.state} onChange={(e) => setF({ ...f, state: e.target.value })}>
              <option value="" />
              {US_STATES.map((s) => <option key={s}>{s}</option>)}
            </select>
          </label>
          <label className="field span-2">ZIP *
            <ZipInput value={f.zip} onChange={(e) => setF({ ...f, zip: e?.target ? e.target.value : e })} />
          </label>
        </div>
        <section>
          <h3 className="formsection">States Covered</h3>
          <div className="statepick">
            {US_STATES.map((s) => (
              <button key={s} type="button" className={`chip${f.states.includes(s) ? ' on' : ''}`}
                disabled={Boolean(taken[s])} title={taken[s] ? `Covered by ${taken[s]}` : undefined}
                onClick={() => flip(s)}>{s}</button>
            ))}
          </div>
        </section>
      </div>
    </Modal>
  )
}
