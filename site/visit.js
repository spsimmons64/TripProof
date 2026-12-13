// Counts a visit for TripProof's Website Visitors page: the page, where the visit came from (the
// link's utm_source / utm_campaign, else the site that sent it) and Sign Up presses. A random id
// kept in this browser counts a returning visitor once. Nothing that names a person is sent.
(function () {
  var URL_ = 'https://portal.tripproofonline.com/api/site/visit'
  function store(kind, key, value) {
    try { var s = window[kind]; if (value === undefined) return s.getItem(key); s.setItem(key, value) } catch (e) { return null }
  }
  var v = store('localStorage', 'tpv')
  if (!v) {
    v = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2)).slice(0, 36)
    store('localStorage', 'tpv', v)
  }
  // Where this visit began, kept for the pages after it.
  var q = new URLSearchParams(location.search)
  var ref = document.referrer || ''
  var external = ref && ref.indexOf(location.hostname) === -1
  var first = null
  try { first = JSON.parse(store('sessionStorage', 'tpsrc') || 'null') } catch (e) { first = null }
  if (q.get('utm_source') || external || !first) {
    first = { s: q.get('utm_source') || '', c: q.get('utm_campaign') || '', r: external ? ref : '' }
    store('sessionStorage', 'tpsrc', JSON.stringify(first))
  }
  function send(kind) {
    var body = JSON.stringify({ v: v, k: kind, p: location.pathname, s: first.s, c: first.c, r: first.r })
    if (navigator.sendBeacon && navigator.sendBeacon(URL_, new Blob([body], { type: 'text/plain' }))) return
    fetch(URL_, { method: 'POST', body: body, keepalive: true, mode: 'no-cors', headers: { 'Content-Type': 'text/plain' } }).catch(function () {})
  }
  send('visit')
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href*="/apply"]')
    if (a) send('signup')
  }, true)
})()
