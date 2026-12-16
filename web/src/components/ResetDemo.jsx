import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { Loader2, RotateCcw } from 'lucide-react'
import { api } from '../lib/api.js'
import { Modal } from '../admin/common.jsx'

// The demo company only: put it back as it was built, with today's trips for today. One question,
// Yes / No, copied from the MVR order. The rebuild runs on the server; this waits for it, then
// reloads so every screen shows the fresh demo.
export default function ResetDemo() {
  const [asking, setAsking] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)

  useEffect(() => {
    if (!busy) return undefined
    const t = setInterval(async () => {
      try {
        const s = await api.get('/demo/status')
        if (s.state === 'ready') window.location.assign('/')
        else if (s.state === 'failed') { setBusy(false); setErr(s.error || 'The demo could not be rebuilt.') }
      } catch { /* the server is busy rebuilding; ask again */ }
    }, 3000)
    return () => clearInterval(t)
  }, [busy])

  const reset = async () => {
    setBusy(true); setErr(null)
    try { await api.post('/demo/reset', {}) } catch (e) { setBusy(false); setErr(e.message) }
  }

  return (
    <>
      <button type="button" onClick={() => setAsking(true)}><RotateCcw size={14} /> <span className="label">Reset Demo</span></button>
      {asking && createPortal(
        <Modal title="Reset The Demo" onClose={() => !busy && setAsking(false)} width={520}
          footer={<>
            <button type="button" className="primary" disabled={busy} onClick={reset}>
              {busy ? <Loader2 size={15} className="spin" /> : 'Yes'}
            </button>
            <button type="button" disabled={busy} onClick={() => setAsking(false)}>No</button>
          </>}>
          <div className="stack">
            {err && <div className="notice bad">{err}</div>}
            <div className="askorder"><span className="askmark">?</span><p>Do you want to reset the demo?</p></div>
          </div>
        </Modal>, document.body)}
    </>
  )
}
