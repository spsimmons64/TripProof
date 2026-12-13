"""The Shifts page: the day's driver-vehicle pairings, entered by hand or generated.

Every pairing that is saved passes app/shifts.fit - the compliance gate - and app/shifts.clash - one
shift per driver, one vehicle per shift at a time - here, on the server, whatever the screen offered.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.engine import Connection

from app import dispatch, sms
from app import shifts as plan
from app import tripcheck
from app.activity import log
from app.db import engine, get_conn, localnow, newid, row, rows, run, saved, utcnow
from app.security import client_ip, current_user, editor

router = APIRouter(prefix="/api", tags=["shifts"])


def _clock(t) -> str:
    return plan.as_time(t).strftime("%H:%M")


@router.get("/shifts")
def the_day(day: date, base: str | None = None, user: dict = Depends(current_user),
            conn: Connection = Depends(get_conn)):
    """One day: its shifts, every trip leg each driver already has, the company's hours that day,
    and the drivers and vehicles that could be put on a shift - of the base asked for, or every
    base the login dispatches."""
    acct = user["accountid"]
    from app import bases as basesmod
    showing = basesmod.chosen(conn, user, base)
    dclause, dparams = basesmod.unit_filter(showing, "d")
    vclause, vparams = basesmod.unit_filter(showing, "v")
    held = rows(conn, f"""
        SELECT s.recordid, s.driverid, s.vehicleid, s.startsat, s.endsat, s.oncall, s.source, s.reasons,
               TRIM(CONCAT(d.firstname, ' ', d.lastname)) AS drivername, d.phone, v.externalid AS vehiclename,
               TRIM(CONCAT(COALESCE(v.make, ''), ' ', COALESCE(v.model, ''))) AS vehicledescr
        FROM dayshifts s JOIN drivers d ON d.recordid = s.driverid
        JOIN vehicles v ON v.recordid = s.vehicleid
        WHERE s.accountid = :a AND s.workday = :w AND {dclause}
        ORDER BY d.lastname, d.firstname, v.externalid
    """, a=acct, w=day, **dparams)
    for s in held:
        s["startsat"], s["endsat"] = _clock(s["startsat"]), _clock(s["endsat"])
        s["reasons"] = json.loads(s["reasons"]) if s["reasons"] else []
    legs = rows(conn, f"""
        SELECT l.recordid AS legid, l.driverid, l.pickupat, l.dropoffat, l.executionstate,
               l.outcomestate, t.externalid, t.passenger, v.externalid AS vehiclename
        FROM triplegs l JOIN trips t ON t.recordid = l.tripid AND t.deleted IS NULL
        JOIN drivers d ON d.recordid = l.driverid
        LEFT JOIN vehicles v ON v.recordid = l.vehicleid
        WHERE l.accountid = :a AND l.driverid IS NOT NULL AND DATE(l.pickupat) = :w AND {dclause}
        ORDER BY l.pickupat
    """, a=acct, w=day, **dparams)
    drivers = rows(conn, f"""
        SELECT d.recordid AS driverid, TRIM(CONCAT(d.firstname, ' ', d.lastname)) AS name, d.phone
        FROM drivers d WHERE d.accountid = :a AND d.deleted IS NULL AND d.stub = 0 AND d.status = 'hired' AND {dclause}
        ORDER BY d.lastname, d.firstname
    """, a=acct, **dparams)
    vehicles = rows(conn, f"""
        SELECT v.recordid AS vehicleid, v.externalid AS name FROM vehicles v
        WHERE v.accountid = :a AND v.deleted IS NULL AND v.stub = 0 AND {vclause} ORDER BY v.externalid
    """, a=acct, **vparams)
    mine = {d["driverid"] for d in drivers} | {s["driverid"] for s in held}
    # When each driver's phone last said where they were (UTC), for the GPS line under their name.
    gps = {d: str(w["when"]) for d, w in dispatch._last_seen(conn, acct).items()}
    # Who is out some of this day - sick, sent home, at an appointment until three - and when: their
    # column is shaded for each time. Wall clock, as the trips are. A driver can be out twice.
    out: dict[str, list] = {}
    for r in rows(conn, """
        SELECT recordid, driverid, fromat, untilat, reason FROM driverunavailable
        WHERE accountid = :a AND fromat < :end AND untilat > :start ORDER BY fromat
    """, a=acct, start=datetime.combine(day, time.min), end=datetime.combine(day + timedelta(days=1), time.min)):
        out.setdefault(r["driverid"], []).append({k: r[k] for k in ("recordid", "fromat", "untilat", "reason")})
    # Who is on call, apart from the vehicle assignments: from closing until when (Dispatch, On Call List).
    oncall = [{"recordid": o["recordid"], "driverid": o["driverid"], "vehicleid": o["vehicleid"],
               "drivername": o["drivername"], "vehiclename": o["vehiclename"], "phone": o["phone"],
               "startsat": f"{o['startsat']:%H:%M}", "endsat": f"{o['endsat']:%H:%M}",
               "until": f"{plan.as_time(o['untilat']):%H:%M}" if o["untilat"] is not None else None}
              for o in plan.on_call(conn, acct, day) if showing is None or o["driverid"] in mine]
    return {"day": day, "shifts": held, "legs": legs, "drivers": drivers, "vehicles": vehicles,
            "hours": company_hours(conn, acct, day), "gps": gps, "out": out, "oncall": oncall}


class OnCallOne(BaseModel):
    driverid: str
    vehicleid: str
    until: str | None = None          # none: the rest of the day


class OnCallIn(BaseModel):
    day: date
    items: list[OnCallOne] = []


@router.put("/oncall")
def set_on_call(body: OnCallIn, request: Request, user: dict = Depends(editor),
                conn: Connection = Depends(get_conn)):
    """The day's on-call list, as ticked: each driver on call from closing until the time given, or
    for the rest of the day, in the vehicle they would take - which they have to be allowed to."""
    acct = user["accountid"]
    if len({o.driverid for o in body.items}) != len(body.items):
        raise HTTPException(400, "Each driver once")
    if len({o.vehicleid for o in body.items}) != len(body.items):
        raise HTTPException(409, "Two drivers on call in one vehicle: the second to go would have nothing to drive.")
    h = company_hours(conn, acct, body.day)
    starts = datetime.combine(body.day, plan.as_time(h["close"]) if h and not h.get("closed") else time.min)
    for o in body.items:
        # The will-calls reach them by text: a driver who cannot be texted cannot be on call.
        d = row(conn, "SELECT phone, TRIM(CONCAT(firstname, ' ', lastname)) AS n FROM drivers "
                      "WHERE recordid = :d AND accountid = :a", d=o.driverid, a=acct)
        if not d:
            raise HTTPException(404, "No such driver")
        # A driver who may not drive any trip is not on call for any: the office would believe the
        # will-calls covered, and the driver's app would refuse every one of them.
        stop = _stopped(conn, acct, o.driverid)
        if stop:
            raise HTTPException(409, f"{d['n'].title()} is not eligible to drive today.")
        if not sms.number(d["phone"]):
            raise HTTPException(409, f"{d['n'].title()} has no mobile number on file, so cannot be texted the "
                                     f"will-calls. Add it to their driver record first.")
        if o.until:
            try:
                plan.as_time(o.until)
            except (ValueError, IndexError):
                raise HTTPException(400, "Give the until time as hours and minutes") from None
        got = plan.fit(conn, acct, o.driverid, o.vehicleid, starts)
        if not got["ok"]:
            who = row(conn, "SELECT TRIM(CONCAT(firstname, ' ', lastname)) AS n FROM drivers WHERE recordid = :d "
                            "AND accountid = :a", d=o.driverid, a=acct)
            unit = row(conn, "SELECT externalid FROM vehicles WHERE recordid = :v AND accountid = :a",
                       v=o.vehicleid, a=acct)
            raise HTTPException(409, f"{(who or {}).get('n', 'This driver').title()} may not take "
                                     f"{(unit or {}).get('externalid', 'this vehicle')}: {got['refused'][0]}")
    was = {o["driverid"]: o for o in plan.on_call(conn, acct, body.day)}
    run(conn, "DELETE FROM oncall WHERE accountid = :a AND workday = :w", a=acct, w=body.day)
    for o in body.items:
        run(conn, """
            INSERT INTO oncall (recordid, accountid, workday, driverid, vehicleid, untilat, added, addedby)
            VALUES (:id, :a, :w, :d, :v, :u, :now, :by)
        """, id=newid(), a=acct, w=body.day, d=o.driverid, v=o.vehicleid,
            u=plan.as_time(o.until) if o.until else None, now=utcnow(), by=user["recordid"])
    # Told when they are put on call, or taken off it - not left to find out at closing.
    after = {o["driverid"]: o for o in plan.on_call(conn, acct, body.day)}
    for did, o in after.items():
        before = was.get(did)
        if not before or (before["vehicleid"], before["untilat"]) != (o["vehicleid"], o["untilat"]):
            start, end = plan.span(body.day, o["startsat"], o["endsat"])
            sms.tell(conn, acct, did, "oncallset",
                     f"You are on call {body.day:%a %m/%d} from {start:%-I:%M %p} "
                     + (f"until {end:%-I:%M %p}" if o["untilat"] is not None else "for the rest of the day")
                     + f" in {o['vehiclename']}.")
    for did in set(was) - set(after):
        sms.tell(conn, acct, did, "oncalloff", f"You are no longer on call {body.day:%a %m/%d}.")
    log(conn, user, "oncall-list", "account", acct,
        {"day": str(body.day), "items": [o.model_dump() for o in body.items]}, ip=client_ip(request))
    saved(conn)
    return {"ok": True}


def company_hours(conn: Connection, acct: str, day: date) -> dict | None:
    """The company's hours that weekday (Company page, Hours Of Operation): {"open", "close"},
    {"closed": True}, or None when they have not been set."""
    raw = (row(conn, "SELECT hours FROM accounts WHERE recordid = :a", a=acct) or {}).get("hours")
    try:
        hours = (json.loads(raw) if raw else {}).get(str(day.weekday()), "unset")
    except ValueError:
        hours = "unset"
    return None if hours == "unset" else hours or {"closed": True}


class DayIn(BaseModel):
    day: date


@router.post("/shifts/eligible")
def eligible(body: DayIn, user: dict = Depends(current_user), conn: Connection = Depends(get_conn)):
    """The hired drivers with at least one vehicle they may lawfully take that day - the only ones
    auto generation offers. Asked for when it opens, not with the day: every driver against every
    vehicle is the slow part."""
    acct = user["accountid"]
    hours = company_hours(conn, acct, body.day)
    opens = plan.as_time(hours["open"]) if hours and hours.get("open") else plan.DEFAULT_START
    noon = datetime.combine(body.day, plan.DEFAULT_START)
    # What stops a vehicle stops it for everybody, so each vehicle is judged once on its own, and
    # the drivers only against the vehicles left.
    usable = [v["recordid"] for v in rows(conn, """
        SELECT recordid FROM vehicles WHERE accountid = :a AND deleted IS NULL AND stub = 0
    """, a=acct) if not any(b.get("enforceable")
                            for b in tripcheck.vehicle_blockers(conn, acct, v["recordid"], None, noon))]
    hired = [d["recordid"] for d in rows(conn, """
        SELECT recordid FROM drivers WHERE accountid = :a AND deleted IS NULL AND stub = 0 AND status = 'hired'
    """, a=acct)]

    def cleared(driverid: str) -> bool:
        at = datetime.combine(body.day, opens)
        with engine.connect() as own:   # one connection per worker
            return any(plan.fit(own, acct, driverid, v, at, vehicle=False)["ok"] for v in usable)

    with ThreadPoolExecutor(max_workers=4) as pool:
        out = [d for d, ok in zip(hired, pool.map(cleared, hired)) if ok]
    return {"drivers": out}


class FitIn(BaseModel):
    day: date
    driverid: str
    startsat: str | None = None


@router.post("/shifts/fit")
def which_vehicles(body: FitIn, user: dict = Depends(current_user), conn: Connection = Depends(get_conn)):
    """Every vehicle, and whether this driver may take it that day - with the reasons where not."""
    acct = user["accountid"]
    at = datetime.combine(body.day, plan.as_time(body.startsat or plan.DEFAULT_START))
    out = []
    for v in rows(conn, """
        SELECT recordid AS vehicleid, externalid,
               TRIM(CONCAT(COALESCE(make, ''), ' ', COALESCE(model, ''))) AS descr
        FROM vehicles WHERE accountid = :a AND deleted IS NULL AND stub = 0 ORDER BY externalid
    """, a=acct):
        got = plan.fit(conn, acct, body.driverid, v["vehicleid"], at)
        out.append({"vehicleid": v["vehicleid"],
                    "name": f'{v["externalid"]} · {v["descr"]}'.strip(" ·"),
                    "available": got["ok"], "blocked": got["refused"], "drafts": got["said"],
                    "because": ["Cleared for this driver"] if got["ok"] else [], "warnings": []})
    out.sort(key=lambda x: (not x["available"], x["name"]))
    return {"vehicles": out}


class ShiftIn(BaseModel):
    day: date
    driverid: str
    vehicleid: str
    startsat: str
    endsat: str
    source: str = "manual"
    reasons: list[str] | None = None
    # Switching vehicles mid-shift: the driver's shift running at this one's start ends there.
    switch: bool = False


def _checked(conn: Connection, acct: str, body: ShiftIn, leaving: str | None = None) -> None:
    """The gate every saved shift passes: the pairing is lawful, and nothing collides."""
    try:
        plan.as_time(body.startsat), plan.as_time(body.endsat)
    except (ValueError, IndexError):
        raise HTTPException(400, "Give the start and end times") from None
    if plan.as_time(body.startsat) == plan.as_time(body.endsat):
        raise HTTPException(400, "The shift has to end at a different time from when it starts")
    # Within the company's hours that day, where they have been set. After closing is the on-call
    # list's (Dispatch, On Call List).
    hours = company_hours(conn, acct, body.day)
    if hours and hours.get("closed"):
        raise HTTPException(409, f"The company is closed on {body.day:%A}s (Company, Transportation Hours).")
    if hours:
        opens, closes = plan.span(body.day, hours["open"], hours["close"])
        starts, ends = plan.span(body.day, body.startsat, body.endsat)
        if starts < opens or ends > closes:
            raise HTTPException(409, f"{body.day:%A} hours are {opens:%-I:%M %p} to {closes:%-I:%M %p}. "
                                     f"The assignment has to fall within them.")
    at = datetime.combine(body.day, plan.as_time(body.startsat))
    got = plan.fit(conn, acct, body.driverid, body.vehicleid, at)
    if not got["ok"]:
        who = row(conn, "SELECT TRIM(CONCAT(firstname, ' ', lastname)) AS n FROM drivers WHERE recordid = :d",
                  d=body.driverid)
        unit = row(conn, "SELECT externalid FROM vehicles WHERE recordid = :v AND accountid = :a",
                   v=body.vehicleid, a=acct)
        raise HTTPException(409, f"{(who or {}).get('n', 'This driver').title()} may not take "
                                 f"{(unit or {}).get('externalid', 'this vehicle')}: {got['refused'][0]}")
    said = plan.clash(conn, acct, body.day, body.driverid, body.vehicleid, body.startsat,
                      body.endsat, leaving)
    if said:
        raise HTTPException(409, said)


def _switch(conn: Connection, acct: str, body: ShiftIn) -> None:
    """The driver changes vehicles at this shift's start: their shift running at that moment ends
    there, freeing its vehicle for the rest of the day."""
    begin = datetime.combine(body.day, plan.as_time(body.startsat))
    for s in rows(conn, """
        SELECT recordid, startsat, endsat FROM dayshifts
        WHERE accountid = :a AND workday = :w AND driverid = :d
    """, a=acct, w=body.day, d=body.driverid):
        a, b = plan.span(body.day, s["startsat"], s["endsat"])
        if a < begin < b:
            run(conn, "UPDATE dayshifts SET endsat = :e, updated = :now WHERE recordid = :s",
                e=plan.as_time(body.startsat), now=utcnow(), s=s["recordid"])


@router.post("/shifts")
def add_shift(body: ShiftIn, request: Request, user: dict = Depends(editor),
              conn: Connection = Depends(get_conn)):
    acct = user["accountid"]
    if body.switch:
        _switch(conn, acct, body)
    _checked(conn, acct, body)
    sid = newid()
    run(conn, """
        INSERT INTO dayshifts (recordid, accountid, workday, driverid, vehicleid, startsat, endsat,
                               source, reasons, added, addedby)
        VALUES (:id, :a, :w, :d, :v, :s, :e, :src, :r, :now, :by)
    """, id=sid, a=acct, w=body.day, d=body.driverid, v=body.vehicleid,
        s=plan.as_time(body.startsat), e=plan.as_time(body.endsat),
        src="auto" if body.source == "auto" else "manual",
        r=json.dumps(body.reasons) if body.reasons else None, now=utcnow(), by=user["recordid"])
    log(conn, user, "shift-added", "driver", body.driverid,
        {"day": str(body.day), "vehicleid": body.vehicleid, "startsat": body.startsat,
         "endsat": body.endsat, "source": body.source}, ip=client_ip(request))
    saved(conn)
    return {"recordid": sid}


@router.put("/shifts/{shiftid}")
def change_shift(shiftid: str, body: ShiftIn, request: Request, user: dict = Depends(editor),
                 conn: Connection = Depends(get_conn)):
    acct = user["accountid"]
    if not row(conn, "SELECT 1 AS x FROM dayshifts WHERE recordid = :s AND accountid = :a", s=shiftid, a=acct):
        raise HTTPException(404, "No such shift")
    _checked(conn, acct, body, leaving=shiftid)
    run(conn, """
        UPDATE dayshifts SET workday = :w, driverid = :d, vehicleid = :v, startsat = :s, endsat = :e,
                             source = 'manual', reasons = NULL, updated = :now
        WHERE recordid = :id AND accountid = :a
    """, w=body.day, d=body.driverid, v=body.vehicleid, s=plan.as_time(body.startsat),
        e=plan.as_time(body.endsat), now=utcnow(), id=shiftid, a=acct)
    log(conn, user, "shift-changed", "driver", body.driverid,
        {"day": str(body.day), "vehicleid": body.vehicleid, "startsat": body.startsat,
         "endsat": body.endsat}, ip=client_ip(request))
    saved(conn)
    return {"ok": True}


@router.delete("/shifts/{shiftid}")
def remove_shift(shiftid: str, request: Request, user: dict = Depends(editor),
                 conn: Connection = Depends(get_conn)):
    acct = user["accountid"]
    held = row(conn, "SELECT driverid, workday FROM dayshifts WHERE recordid = :s AND accountid = :a",
               s=shiftid, a=acct)
    if not held:
        raise HTTPException(404, "No such shift")
    run(conn, "DELETE FROM dayshifts WHERE recordid = :s AND accountid = :a", s=shiftid, a=acct)
    log(conn, user, "shift-removed", "driver", held["driverid"], {"day": str(held["workday"])},
        ip=client_ip(request))
    saved(conn)
    return {"ok": True}


class WantedIn(BaseModel):
    driverid: str
    startsat: str | None = None
    endsat: str | None = None


class GenerateIn(BaseModel):
    day: date
    drivers: list[WantedIn]


@router.post("/shifts/generate")
def propose(body: GenerateIn, user: dict = Depends(editor), conn: Connection = Depends(get_conn)):
    """A vehicle for each of the day's drivers, with the reasons. Nothing is saved."""
    if not body.drivers:
        raise HTTPException(400, "Choose the drivers working that day")
    return {"proposal": plan.generate(conn, user["accountid"], body.day,
                                      [d.model_dump() for d in body.drivers])}


class PlanIn(BaseModel):
    day: date
    shifts: list[ShiftIn]


@router.post("/shifts/plan")
def save_plan(body: PlanIn, request: Request, user: dict = Depends(editor),
              conn: Connection = Depends(get_conn)):
    """Save a generated day. Each driver in it has their shift for the day replaced; every pairing
    passes the same gate as one entered by hand, and if one fails nothing is saved."""
    acct = user["accountid"]
    for s in body.shifts:
        run(conn, "DELETE FROM dayshifts WHERE accountid = :a AND workday = :w AND driverid = :d",
            a=acct, w=body.day, d=s.driverid)
    for s in body.shifts:
        s.day = body.day
        _checked(conn, acct, s)
        run(conn, """
            INSERT INTO dayshifts (recordid, accountid, workday, driverid, vehicleid, startsat, endsat,
                                   source, reasons, added, addedby)
            VALUES (:id, :a, :w, :d, :v, :s, :e, 'auto', :r, :now, :by)
        """, id=newid(), a=acct, w=body.day, d=s.driverid, v=s.vehicleid,
            s=plan.as_time(s.startsat), e=plan.as_time(s.endsat),
            r=json.dumps(s.reasons) if s.reasons else None, now=utcnow(), by=user["recordid"])
    log(conn, user, "shifts-generated", None, None,
        {"day": str(body.day), "shifts": len(body.shifts)}, ip=client_ip(request))
    saved(conn)
    return {"ok": True, "saved": len(body.shifts)}


# ------------------------------------------------------------------------------------------------
# Who is driving today
#
# Every vehicle in service is there every day unless it is out or not compliant; what changes is who
# drives. That is decided the morning of: Auto Assign asks "Who's driving today?" - every hired
# driver, ticked unless out - and each driver ticked is put in a vehicle they may take (their usual
# one first). Only ever on the day itself.
# ------------------------------------------------------------------------------------------------
class CrewIn(BaseModel):
    day: date
    driverids: list[str] = []
    base: str | None = None     # the base being dispatched: only its drivers are ticked or unticked


# What refuses every trip, in any vehicle, for any payer: not something a vehicle or a contract adds.
STOPS_EVERY_TRIP = ("MVR_DISQUALIFIED", "DA_PROHIBITION", "HIRED")


def _stopped(conn: Connection, acct: str, driverid: str) -> str | None:
    """Why this driver may not drive at all today, by the trip check itself - or None. A driver who
    may not drive any trip is not offered as driving."""
    from app import tripcheck
    said = tripcheck.check(conn, acct, driverid, None, at=utcnow(), record=False)
    hit = next((b for b in said["blockers"] if b["code"] in STOPS_EVERY_TRIP and b.get("enforceable")), None)
    # Whether, never why: the reason is confidential and is on the driver's own file.
    return dispatch.NOT_ELIGIBLE if hit else None


@router.get("/dispatch/crew")
def crew(day: date, base: str | None = None, user: dict = Depends(current_user),
         conn: Connection = Depends(get_conn)):
    """Every hired driver of the base being dispatched, and whether they are driving today: as
    ticked already this morning, or - nothing ticked yet - everybody not out."""
    acct = user["accountid"]
    from app import bases as basesmod
    dclause, dparams = basesmod.unit_filter(basesmod.chosen(conn, user, base), "d")
    hours = company_hours(conn, acct, day) or {}
    at = datetime.combine(day, plan.as_time(hours.get("open") or "08:00"))
    away = dispatch._unavailable(conn, acct, at)["drivers"]
    held = {s["driverid"]: s for s in rows(conn, """
        SELECT s.driverid, v.externalid AS vehiclename FROM dayshifts s JOIN vehicles v ON v.recordid = s.vehicleid
        WHERE s.accountid = :a AND s.workday = :w AND s.driverid IS NOT NULL
    """, a=acct, w=day)}
    drivers = rows(conn, f"""
        SELECT d.recordid AS driverid, TRIM(CONCAT(d.firstname, ' ', d.lastname)) AS name FROM drivers d
        WHERE d.accountid = :a AND d.deleted IS NULL AND d.stub = 0 AND d.status = 'hired' AND {dclause}
        ORDER BY d.lastname, d.firstname
    """, a=acct, **dparams)
    for d in drivers:
        d["out"] = away.get(d["driverid"])
        d["stopped"] = _stopped(conn, acct, d["driverid"])
        d["vehiclename"] = (held.get(d["driverid"]) or {}).get("vehiclename")
        d["on"] = not d["stopped"] and (d["driverid"] in held if held else not d["out"])
    return {"day": day, "drivers": drivers, "ticked": bool(held)}


@router.post("/dispatch/crew")
def set_crew(body: CrewIn, request: Request, user: dict = Depends(editor), conn: Connection = Depends(get_conn)):
    """Today's drivers, as ticked: each one not yet in a vehicle is given one they may take, over the
    company's hours; one unticked comes out of theirs - unless they still have trips today, which are
    taken off them first (Driver Out). Says who could not be given a vehicle, and why."""
    acct = user["accountid"]
    if body.day != localnow(dispatch.zone(conn, acct)).date():
        raise HTTPException(409, "Who is driving is decided on the day itself.")
    keep = set(body.driverids)
    for d in keep:
        why = _stopped(conn, acct, d)
        if why:
            who = row(conn, "SELECT TRIM(CONCAT(firstname, ' ', lastname)) AS n FROM drivers WHERE recordid = :d AND accountid = :a", d=d, a=acct)
            raise HTTPException(409, f"{((who or {}).get('n') or 'That driver').title()} is not eligible to drive today.")
    # Only the drivers of the bases being dispatched: a VA dispatcher's list says nothing about who
    # is driving in Florida.
    from app import bases as basesmod
    dclause, dparams = basesmod.unit_filter(basesmod.chosen(conn, user, body.base), "d")
    held = rows(conn, f"""SELECT s.recordid, s.driverid FROM dayshifts s JOIN drivers d ON d.recordid = s.driverid
                          WHERE s.accountid = :a AND s.workday = :w AND s.driverid IS NOT NULL AND {dclause}""",
                a=acct, w=body.day, **dparams)
    for s in held:
        if s["driverid"] in keep:
            continue
        busy = row(conn, """
            SELECT TRIM(CONCAT(d.firstname, ' ', d.lastname)) AS n, COUNT(*) AS k FROM triplegs l
            JOIN drivers d ON d.recordid = l.driverid JOIN trips t ON t.recordid = l.tripid
            WHERE l.accountid = :a AND l.driverid = :d AND t.tripdate = :w AND l.outcomestate IS NULL
              AND l.executionstate <> 'completed' GROUP BY d.recordid
        """, a=acct, d=s["driverid"], w=body.day)
        if busy:
            raise HTTPException(409, f"{busy['n'].title()} still has {busy['k']} trip{'s' if busy['k'] != 1 else ''} "
                                     f"today. Use Driver Out to take them off first.")
        run(conn, "DELETE FROM dayshifts WHERE recordid = :r", r=s["recordid"])
    have = {s["driverid"] for s in held}
    hours = company_hours(conn, acct, body.day) or {}
    opens, closes = (hours.get("open") or "08:00")[:5], (hours.get("close") or "17:00")[:5]
    wanted = [{"driverid": d, "startsat": opens, "endsat": closes} for d in body.driverids if d not in have]
    novehicle = []
    for p in plan.generate(conn, acct, body.day, wanted) if wanted else []:
        if not p["vehicleid"]:
            novehicle.append(f"{p['drivername'].title()}: {(p['blocked'] or ['No vehicle they may take'])[0]}")
            continue
        run(conn, """
            INSERT INTO dayshifts (recordid, accountid, workday, driverid, vehicleid, startsat, endsat,
                                   source, reasons, added, addedby)
            VALUES (:id, :a, :w, :d, :v, :s, :e, 'auto', :r, :now, :by)
        """, id=newid(), a=acct, w=body.day, d=p["driverid"], v=p["vehicleid"], s=plan.as_time(p["startsat"]),
            e=plan.as_time(p["endsat"]), r=json.dumps(p["reasons"]), now=utcnow(), by=user["recordid"])
    log(conn, user, "crew", "account", acct, {"day": str(body.day), "drivers": body.driverids}, ip=client_ip(request))
    saved(conn)
    return {"ok": True, "novehicle": novehicle}
