###################################################################################################
# MTM Link, outbound - what TripProof tells MTM about a trip MTM gave it.
#
#   Driver presses        MTM is sent
#   On The Way            the driver's licence number and the vehicle's VIN (updatetripdetails),
#                         then GPS status 2, Start Trip
#   At The Pickup         3, Pick Arrive
#   Passenger Aboard      4, Pick Perform
#   Completed             6, Drop Arrive, then 7, Drop Perform with the member's signature
#   (position reports)    1, Ping, while a trip is under way
#   Office: No-Show       9, Member No-Show
#
# Queued in brokersends with the change that caused it and sent once that change is committed, in
# order per trip. A step MTM could not be reached for, or answered with a server error, is tried
# again (the API's own loop, every minute) until it goes, for two days; a step MTM refused outright
# is recorded with MTM's reason and not repeated. A ping is never retried: a stale position is not
# news. Every send and every refusal is on the admin's MTM Link card.
###################################################################################################
import logging
import threading
import time as clock
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import crypto, dispatch, mtm
from app.config import settings
from app.db import newid, row, rows, run, utcnow

logger = logging.getLogger("tripproof.mtmsend")

PING, START, PICK_ARRIVE, PICK_PERFORM, DROP_ARRIVE, DROP_PERFORM, NO_SHOW = 1, 2, 3, 4, 6, 7, 9
STATUS_SAID = {PING: "Ping", START: "Start Trip", PICK_ARRIVE: "Pick Arrive", PICK_PERFORM: "Pick Perform",
               DROP_ARRIVE: "Drop Arrive", DROP_PERFORM: "Drop Perform", NO_SHOW: "Member No-Show"}
STEPS = {"enroute": (START,), "arrived": (PICK_ARRIVE,), "onboard": (PICK_PERFORM,),
         "completed": (DROP_ARRIVE, DROP_PERFORM)}
UNDER_WAY = ("enroute", "arrived", "onboard")
PING_EVERY = 30                     # seconds: MTM is not sent a position more often than this per trip
GIVE_UP_AFTER = timedelta(days=2)
TICK = 60
LOCK = "tripproof-mtm-sends"


def _iso(instant: datetime) -> str:
    return instant.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _utc(conn: Connection, accountid: str, wallclock: datetime | None) -> datetime | None:
    """A business time (the company's wall clock) as a UTC instant."""
    if not wallclock:
        return None
    return wallclock.replace(tzinfo=ZoneInfo(dispatch.zone(conn, accountid))) \
        .astimezone(timezone.utc).replace(tzinfo=None)


def _leg(conn: Connection, accountid: str, legid: str) -> dict | None:
    """The leg, if its trip came through an MTM link: MTM's trip number, the driver's licence and
    the vehicle's VIN, as MTM identifies them."""
    leg = row(conn, """
        SELECT l.recordid AS legid, l.tripid, l.driverid, l.pickupat, l.executionstate, t.brokertripno,
               v.vin,
               COALESCE((SELECT dl.number FROM driverlicenses dl WHERE dl.driverid = l.driverid
                         ORDER BY dl.active DESC, dl.expires DESC LIMIT 1), d.licensenumber) AS licence
        FROM triplegs l JOIN trips t ON t.recordid = l.tripid
        LEFT JOIN vehicles v ON v.recordid = l.vehicleid
        LEFT JOIN drivers d ON d.recordid = l.driverid
        WHERE l.recordid = :l AND l.accountid = :a
    """, l=legid, a=accountid)
    if not leg or not leg["brokertripno"]:
        return None
    link = mtm.link_of_trip(conn, accountid, leg["tripid"])
    if not link:
        return None
    return {**leg, "link": link}


def _queue(conn: Connection, accountid: str, leg: dict, kind: str, status: int | None, body: dict) -> None:
    sid = newid()
    version, payload = crypto.seal_json(body, mtm._aad("mtmsend", sid))
    now = utcnow()
    run(conn, """
        INSERT INTO brokersends (recordid, accountid, linkid, tripid, providertripid, kind, status,
                                 payload, payloadversion, queuedon, nextattempt)
        VALUES (:id, :a, :l, :t, :p, :k, :s, :b, :v, :now, :now)
    """, id=sid, a=accountid, l=leg["link"]["recordid"], t=leg["tripid"], p=leg["brokertripno"], k=kind,
        s=status, b=payload, v=version, now=now)
    if settings.broker_jobs:
        pending = conn.info.setdefault("after_commit", [])
        if kick not in pending:
            pending.append(kick)


def _gps(conn: Connection, accountid: str, leg: dict, status: int, at: datetime, lat, lon,
         speed=None, bearing=None, accuracy=None, signature: str | None = None) -> None:
    pickup = _utc(conn, accountid, leg["pickupat"])
    eta = pickup if pickup and pickup > at and status in (START, PING) else at
    body = {"accuracy": float(accuracy or 0), "bearing": float(bearing or 0), "dateTimeCollected": _iso(at),
            "driverLicenseNumber": leg["licence"] or "", "lat": float(lat or 0), "lon": float(lon or 0),
            "rsdId": 0, "speed": float(speed or 0), "status": status, "vin": leg["vin"] or "",
            "tripInfo": [{"tripId": leg["brokertripno"], "etaUTC": _iso(eta)}]}
    if signature:
        body["riderSignature"] = signature.split(",", 1)[1] if signature.startswith("data:") else signature
    _queue(conn, accountid, leg, "gps", status, body)


def _where(conn: Connection, accountid: str, legid: str, driverid: str | None) -> tuple:
    """The last place the trip was reported from, for a step pressed with no position."""
    got = row(conn, """SELECT latitude, longitude FROM tripevents WHERE legid = :l AND latitude IS NOT NULL
                       ORDER BY happenedon DESC LIMIT 1""", l=legid)
    if not got and driverid:
        got = row(conn, """SELECT latitude, longitude FROM driverlocations WHERE accountid = :a AND driverid = :d
                           ORDER BY recordedon DESC LIMIT 1""", a=accountid, d=driverid)
    return (got["latitude"], got["longitude"]) if got else (None, None)


def step(conn: Connection, accountid: str, legid: str, state: str, at: datetime,
         lat=None, lon=None, signature: str | None = None) -> None:
    """A driver moved a leg along. Nothing when the trip did not come through MTM Link."""
    statuses = STEPS.get(state)
    leg = statuses and _leg(conn, accountid, legid)
    if not leg:
        return
    if lat is None or lon is None:
        lat, lon = _where(conn, accountid, legid, leg["driverid"])
    if state == "enroute":
        pickup = _utc(conn, accountid, leg["pickupat"]) or at
        _queue(conn, accountid, leg, "details", None, {
            "providerTripId": leg["brokertripno"], "vehicleId": leg["vin"] or "", "driverId": leg["licence"] or "",
            "scheduledPickupTimeUtc": _iso(pickup), "etaUtc": _iso(pickup if pickup > at else at)})
    for status in statuses:
        _gps(conn, accountid, leg, status, at, lat, lon,
             signature=signature if status == DROP_PERFORM else None)


def no_show(conn: Connection, accountid: str, legid: str) -> None:
    """The office recorded the member as a no-show."""
    leg = _leg(conn, accountid, legid)
    if not leg:
        return
    lat, lon = _where(conn, accountid, legid, leg["driverid"])
    _gps(conn, accountid, leg, NO_SHOW, utcnow(), lat, lon)


def ping(conn: Connection, accountid: str, driverid: str, at: datetime, lat, lon,
         speed=None, bearing=None, accuracy=None) -> None:
    """A position from a driver: sent for each MTM trip the driver has under way."""
    for x in rows(conn, """
        SELECT l.recordid FROM triplegs l JOIN trips t ON t.recordid = l.tripid AND t.deleted IS NULL
        WHERE l.accountid = :a AND l.driverid = :d AND l.executionstate IN ('enroute', 'arrived', 'onboard')
          AND t.brokertripno IS NOT NULL AND t.cancelledon IS NULL
    """, a=accountid, d=driverid):
        leg = _leg(conn, accountid, x["recordid"])
        if not leg:
            continue
        if row(conn, """SELECT 1 AS x FROM brokersends WHERE tripid = :t AND kind = 'gps' AND queuedon > :since
                        LIMIT 1""", t=leg["tripid"], since=utcnow() - timedelta(seconds=PING_EVERY)):
            continue
        _gps(conn, accountid, leg, PING, at, lat, lon, speed, bearing, accuracy)


# ---------------------------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------------------------

def _said(r: httpx.Response) -> str:
    try:
        got = r.json()
    except ValueError:
        return r.text[:300] or str(r.status_code)
    if isinstance(got, list):
        return "; ".join(str(x.get("message") or x) if isinstance(x, dict) else str(x) for x in got)[:300]
    if isinstance(got, dict):
        return str(got.get("message") or got.get("title") or got)[:300]
    return str(got)[:300]


def deliver(limit: int = 500) -> int:
    """Send what is due, oldest first, one trip's steps in order. Returns how many went. One sender
    at a time, across every API process, so nothing is sent twice."""
    from app.db import engine
    sent = 0
    with engine.connect() as conn:
        if not conn.execute(text("SELECT GET_LOCK(:k, 0)"), {"k": LOCK}).scalar():
            conn.rollback()
            return 0
        try:
            due = rows(conn, """SELECT * FROM brokersends WHERE senton IS NULL AND givenupon IS NULL
                                AND nextattempt <= :now ORDER BY seq LIMIT :n""", now=utcnow(), n=limit)
            conn.commit()
            held, tokens, base = set(), {}, None
            for s in due:
                if s["tripid"] in held:
                    continue
                now = utcnow()
                try:
                    if s["linkid"] not in tokens:
                        link = row(conn, "SELECT * FROM brokerlinks WHERE recordid = :l", l=s["linkid"])
                        tokens[s["linkid"]] = mtm.token(conn, link) if link and link["active"] else None
                    tok = tokens[s["linkid"]]
                    if not tok:
                        _done(conn, s, None, "The MTM link is no longer active", now, give_up=True)
                        continue
                    base = base or mtm.api_url(conn).rstrip("/")
                    body = crypto.open_json(s["payloadversion"], s["payload"], mtm._aad("mtmsend", s["recordid"]))
                    head = {"Authorization": f"Bearer {tok}"}
                    if s["kind"] == "details":
                        r = httpx.put(base + "/provider/trip/v1/updatetripdetails", json=body, headers=head, timeout=20)
                    else:
                        r = httpx.post(base + "/provider/trip/v2.0/gps", json=body, headers=head, timeout=20)
                except Exception as e:                                          # noqa: BLE001
                    # MTM not reachable, or its sign-in refused: tried again later.
                    said = getattr(e, "detail", None) or type(e).__name__
                    _done(conn, s, None, f"MTM could not be reached: {said}", now)
                    held.add(s["tripid"])
                    continue
                if r.status_code in (200, 201, 204):
                    _done(conn, s, now, None, now)
                    sent += 1
                elif r.status_code >= 500 or r.status_code in (401, 408, 429):
                    _done(conn, s, None, f"{r.status_code}: {_said(r)}", now)
                    held.add(s["tripid"])
                else:
                    _done(conn, s, None, f"MTM refused it ({r.status_code}: {_said(r)})", now, give_up=True)
        finally:
            conn.execute(text("SELECT RELEASE_LOCK(:k)"), {"k": LOCK})
            conn.commit()
    return sent


def _done(conn: Connection, s: dict, senton, error, now, give_up: bool = False) -> None:
    tries = s["tries"] + 1
    if senton is None and not give_up and (s["status"] == PING or now - s["queuedon"] > GIVE_UP_AFTER):
        give_up = True
    wait = timedelta(minutes=min(60, 2 ** min(tries, 6)))
    run(conn, """UPDATE brokersends SET tries = :n, senton = :s, error = :e, nextattempt = :next,
                 givenupon = :g WHERE recordid = :id""",
        n=tries, s=senton, e=(error or None) and error[:512], next=now + wait, g=now if give_up else None,
        id=s["recordid"])
    conn.commit()


def kick() -> None:
    """Send now, off the request: the driver's screen does not wait on MTM."""
    threading.Thread(target=_quietly, args=(deliver,), name="mtm-send", daemon=True).start()


def _quietly(fn) -> None:
    try:
        fn()
    except Exception:                                                           # noqa: BLE001
        logger.exception("MTM send")


def recent(conn: Connection, linkid: str, n: int = 15) -> list[dict]:
    """The last sends on a line, without their contents."""
    return [{**x, "what": "Driver And Vehicle" if x["kind"] == "details" else STATUS_SAID.get(x["status"], str(x["status"]))}
            for x in rows(conn, """
        SELECT queuedon, senton, givenupon, providertripid, kind, status, tries, error FROM brokersends
        WHERE linkid = :l AND NOT (status <=> 1 AND senton IS NOT NULL)
        ORDER BY seq DESC LIMIT :n
    """, l=linkid, n=n)]


# ---------------------------------------------------------------------------------------------
# The loop: what is due is sent every minute; every MTM line is pulled every hour, so a trip whose
# post never arrived (MTM or the network down) is in TripProof within the hour.
# ---------------------------------------------------------------------------------------------
PULL_EVERY = timedelta(hours=1)


def pull_due() -> None:
    from app.db import tx
    with tx() as conn:
        due = rows(conn, """
            SELECT l.recordid FROM brokerlinks l JOIN companycontracts c ON c.recordid = l.contractid
            WHERE l.active = 1 AND l.clientid IS NOT NULL AND l.clientsecret IS NOT NULL AND c.status = 'active'
              AND (l.lastpullon IS NULL OR l.lastpullon < :since)
        """, since=utcnow() - PULL_EVERY)
    for x in due:
        mtm.pull_link(x["recordid"])


def _loop() -> None:
    while True:
        _quietly(deliver)
        _quietly(pull_due)
        clock.sleep(TICK)


def start() -> None:
    if settings.broker_jobs:
        threading.Thread(target=_loop, name="mtm-link", daemon=True).start()
