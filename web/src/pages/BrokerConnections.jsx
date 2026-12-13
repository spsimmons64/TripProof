import { useState } from 'react'
import { Loader2 } from 'lucide-react'
import { api } from '../lib/api.js'
import { tzDateTime } from '../lib/format.js'
import { Loading, useLoad } from '../components/ui.jsx'
import { Modal } from '../admin/common.jsx'
import DataGrid, { useGridParams } from '../components/DataGrid.jsx'

// The company's own credentials for each broker that sends it trips directly, one row per state
// line: the broker issues them per state. Where the broker's API is, and the webhook it posts to,
// are TripProof's (admin Brokers > API).
export default function BrokerConnections() {
  const [data, error, reload] = useLoad(() => api.get('/company/broker-connections'), [])
  const [opened, setOpened] = useState(null)
  const g = useGridParams({ defaultSort: 'broker', defaultDir: 'asc' })

  if (!data) return <Loading error={error} page />
  const flip = g.dir === 'desc' ? -1 : 1
  const all = [...data.connections].sort((a, b) => {
    const x = a[g.sort] ?? '', y = b[g.sort] ?? ''
    if (x === y) return `${a.broker}${a.state}`.localeCompare(`${b.broker}${b.state}`)
    return (x > y ? 1 : -1) * flip
  })
  const page = all.slice((g.page - 1) * g.pagesize, g.page * g.pagesize)
  const status = (x) => (!x.ready ? 'Not Connected' : !x.active ? 'Inactive'
    : x.testresult && x.testresult !== 'Connected' ? 'Failed' : 'Connected')

  return (
    <div className="fill">
      <div className="pagehead">
        <div>
          <h1>Broker Connections</h1>
        </div>
      </div>
      <DataGrid
        columns={[
          { id: 'broker', label: 'Broker' },
          { id: 'state', label: 'State', width: 90 },
          { id: 'clientid', label: 'Client ID', width: '20%' },
          { id: 'testedon', label: 'Last Test', width: '20%' },
          { id: 'lasteventon', label: 'Last Trip Received', width: 180 },
          { id: 'ready', label: 'Status', width: 140 },
        ]}
        rows={page}
        rowKey={(x) => x.contractid}
        sort={g.sort} dir={g.dir} onSort={g.onSort}
        pager={g.pager(all.length, 'connection')}
        onRowClick={(x) => setOpened(x)}
        empty="No broker state lines with an API."
        cells={(x) => [
          <b>{x.broker}</b>,
          x.state || '-',
          x.clientid || 'Not Entered',
          x.testedon ? `${tzDateTime(x.testedon)} - ${x.testresult}` : 'N/A',
          x.lasteventon ? tzDateTime(x.lasteventon) : 'N/A',
          <span className={status(x) === 'Connected' ? 'st-active' : status(x) === 'Inactive' ? 'st-inactive' : 'st-expired'}>
            {status(x)}
          </span>,
        ]} />
      {opened && (
        <ConnectionDialog held={opened} onClose={() => setOpened(null)}
          onSaved={() => { setOpened(null); reload() }} onTested={reload} />
      )}
    </div>
  )
}

function ConnectionDialog({ held, onClose, onSaved, onTested }) {
  // Secrets start blank even where one is on file, and blank means "leave it alone".
  const [f, setF] = useState({
    ...Object.fromEntries(held.fields.map((x) => [x.name, x.secret ? '' : (held[x.name] || '')])),
    active: held.active,
  })
  const [busy, setBusy] = useState(null)
  const [err, setErr] = useState(null)
  const [ok, setOk] = useState(null)
  const path = `/company/payers/lines/${held.contractid}/mtm`
  const missing = held.fields.some((x) => !x.optional && !(f[x.name] || '').trim()
    && !(x.secret && held.hassecret))
  const body = () => ({ ...f, clientsecret: f.clientsecret || null })
  const act = async (key, fn) => {
    setBusy(key); setErr(null); setOk(null)
    try { await fn() } catch (e) { setErr(e.message) } finally { setBusy(null) }
  }

  return (
    <Modal title={`${held.broker} - ${held.state}`} onClose={onClose} width={720}
      footer={<>
        <button type="button" disabled={busy !== null || missing}
          onClick={() => act('test', async () => {
            await api.put(path, body())
            await api.post(`${path}/test`, {})
            setOk('Connected')
            onTested()
          })}>
          {busy === 'test' ? <Loader2 size={15} className="spin" /> : 'Test Connection'}
        </button>
        {held.ready && held.active && (
          <button type="button" disabled={busy !== null}
            onClick={() => act('pull', async () => {
              const got = await api.post(`${path}/pull`, {})
              setOk(`Pulled: ${got.result}`)
              onTested()
            })}>
            {busy === 'pull' ? <Loader2 size={15} className="spin" /> : 'Pull Trips'}
          </button>
        )}
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="button" className="primary" disabled={busy !== null || missing}
          onClick={() => act('save', async () => { await api.put(path, body()); onSaved() })}>
          {busy === 'save' ? <Loader2 size={15} className="spin" /> : 'Save'}
        </button>
      </>}>
      <div className="stack">
        {err && <div className="notice bad">{err}</div>}
        {ok && <div className="notice good">{ok}</div>}
        <div className="profileform">
          {held.fields.map((x) => (
            <label key={x.name} className={`field ${x.name === 'scope' ? 'span-4' : 'span-3'}`}>
              {x.label}{x.optional ? '' : ' *'}
              {/* Compared character for character at the broker, so typed as given. */}
              <input value={f[x.name]} type={x.secret ? 'password' : 'text'} autoComplete="off" spellCheck="false"
                placeholder={x.secret && held.hassecret ? '••••••••' : ''}
                onChange={(e) => setF({ ...f, [x.name]: e.target.value })} />
            </label>
          ))}
          <label className="field span-2">Status
            <select value={f.active ? 'active' : 'inactive'}
              onChange={(e) => setF({ ...f, active: e.target.value === 'active' })}>
              <option value="active">Active</option>
              <option value="inactive">Inactive</option>
            </select>
          </label>
        </div>
      </div>
    </Modal>
  )
}
