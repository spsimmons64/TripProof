###################################################################################################
# Company > Bases, and the bases each staff login dispatches.
###################################################################################################
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.engine import Connection

from app import bases as basesmod
from app.activity import log
from app.db import get_conn, newid, row, rows, run, saved, utcnow
from app.security import account_admin, client_ip, current_user

router = APIRouter(prefix="/api", tags=["bases"])

US_STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
             "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()


@router.get("/company/bases")
def list_bases(user: dict = Depends(current_user), conn: Connection = Depends(get_conn)):
    """Every base with what is on it. Anyone in the company may read it: the dispatch board's base
    switcher is built from it."""
    acct = user["accountid"]
    out = basesmod.listed(conn, acct)
    main = next(b["recordid"] for b in out if b["ismain"])
    counts = {
        "dispatchers": {r["baseid"]: r["n"] for r in rows(conn, """
            SELECT ub.baseid, COUNT(*) AS n FROM userbases ub JOIN users u ON u.recordid = ub.userid
            WHERE ub.accountid = :a AND u.deleted IS NULL GROUP BY ub.baseid""", a=acct)},
        "drivers": {r["b"]: r["n"] for r in rows(conn, """
            SELECT COALESCE(baseid, :m) AS b, COUNT(*) AS n FROM drivers
            WHERE accountid = :a AND deleted IS NULL AND stub = 0 AND status = 'hired' GROUP BY b""", a=acct, m=main)},
        "vehicles": {r["b"]: r["n"] for r in rows(conn, """
            SELECT COALESCE(baseid, :m) AS b, COUNT(*) AS n FROM vehicles
            WHERE accountid = :a AND deleted IS NULL AND stub = 0 GROUP BY b""", a=acct, m=main)},
    }
    for b in out:
        for k, by in counts.items():
            b[k] = by.get(b["recordid"], 0)
    saved(conn)
    return {"bases": out, "mine": basesmod.of_user(conn, user)}


class BaseIn(BaseModel):
    name: str
    address1: str
    address2: str | None = None
    city: str
    state: str
    zip: str
    ismain: bool = False
    states: list[str] = []


def _clean(body: BaseIn) -> dict:
    up = lambda v: (v or "").strip().upper() or None  # noqa: E731
    v = {"name": up(body.name), "address1": up(body.address1), "address2": up(body.address2), "city": up(body.city),
         "state": up(body.state), "zip": (body.zip or "").strip() or None}
    missing = [label for k, label in (("name", "Base Name"), ("address1", "Address"), ("city", "City"),
                                       ("state", "State"), ("zip", "Zip")) if not v[k]]
    if missing:
        raise HTTPException(400, f"Enter the {', '.join(missing)}.")
    if v["state"] not in US_STATES:
        raise HTTPException(400, "Choose the base's state.")
    v["states"] = sorted({s.strip().upper() for s in body.states if s.strip()})
    wrong = [s for s in v["states"] if s not in US_STATES]
    if wrong:
        raise HTTPException(400, f"{', '.join(wrong)} is not a state.")
    return v


def _write(conn: Connection, user: dict, baseid: str, v: dict, ismain: bool) -> None:
    acct = user["accountid"]
    taken = rows(conn, """SELECT s.state, b.name FROM basestates s JOIN bases b ON b.recordid = s.baseid
                          WHERE s.accountid = :a AND s.baseid <> :b""", a=acct, b=baseid)
    clash = [f"{t['state']} is covered by {t['name']}" for t in taken if t["state"] in v["states"]]
    if clash:
        raise HTTPException(409, "; ".join(clash) + ".")
    if row(conn, "SELECT 1 AS x FROM bases WHERE accountid = :a AND name = :n AND recordid <> :b",
           a=acct, n=v["name"], b=baseid):
        raise HTTPException(409, f"There is already a base named {v['name']}.")
    from app import wheremap
    where = wheremap.place(", ".join(x for x in (v["address1"], v["city"], f"{v['state']} {v['zip']}") if x))
    run(conn, """
        UPDATE bases SET name = :n, address1 = :a1, address2 = :a2, city = :c, state = :s, zip = :z,
                         latitude = :lat, longitude = :lng, updated = :now, updatedby = :by
        WHERE recordid = :b AND accountid = :a
    """, n=v["name"], a1=v["address1"], a2=v["address2"], c=v["city"], s=v["state"], z=v["zip"],
        lat=where and where[0], lng=where and where[1], now=utcnow(), by=user["recordid"], b=baseid, a=acct)
    run(conn, "DELETE FROM basestates WHERE baseid = :b AND accountid = :a", b=baseid, a=acct)
    for s in v["states"]:
        run(conn, "INSERT INTO basestates (accountid, state, baseid) VALUES (:a, :s, :b)", a=acct, s=s, b=baseid)
    if ismain:
        run(conn, "UPDATE bases SET ismain = (recordid = :b) WHERE accountid = :a", b=baseid, a=acct)


@router.post("/company/bases")
def add_base(body: BaseIn, request: Request, user: dict = Depends(account_admin), conn: Connection = Depends(get_conn)):
    acct = user["accountid"]
    basesmod.ensure_main(conn, acct)
    v = _clean(body)
    bid = newid()
    run(conn, "INSERT INTO bases (recordid, accountid, name, ismain, added, addedby) VALUES (:b, :a, :n, 0, :now, :by)",
        b=bid, a=acct, n=v["name"], now=utcnow(), by=user["recordid"])
    _write(conn, user, bid, v, body.ismain)
    log(conn, user, "base-added", "base", bid, {"name": v["name"], "states": v["states"]}, ip=client_ip(request))
    saved(conn)
    return {"recordid": bid}


@router.put("/company/bases/{baseid}")
def save_base(baseid: str, body: BaseIn, request: Request, user: dict = Depends(account_admin),
              conn: Connection = Depends(get_conn)):
    acct = user["accountid"]
    held = row(conn, "SELECT recordid, ismain FROM bases WHERE recordid = :b AND accountid = :a", b=baseid, a=acct)
    if not held:
        raise HTTPException(404, "No such base")
    if held["ismain"] and not body.ismain:
        raise HTTPException(400, "One base is always the main base. Make another base the main base instead.")
    v = _clean(body)
    _write(conn, user, baseid, v, body.ismain)
    log(conn, user, "base-saved", "base", baseid, {"name": v["name"], "states": v["states"]}, ip=client_ip(request))
    saved(conn)
    return {"recordid": baseid}


class UserBasesIn(BaseModel):
    baseids: list[str]


@router.put("/account/users/{userid}/bases")
def set_user_bases(userid: str, body: UserBasesIn, request: Request, user: dict = Depends(account_admin),
                   conn: Connection = Depends(get_conn)):
    """The bases a staff login dispatches. None ticked: every base."""
    acct = user["accountid"]
    if not row(conn, "SELECT 1 AS x FROM users WHERE recordid = :u AND accountid = :a", u=userid, a=acct):
        raise HTTPException(404, "No such user")
    known = {b["recordid"] for b in rows(conn, "SELECT recordid FROM bases WHERE accountid = :a", a=acct)}
    want = [b for b in dict.fromkeys(body.baseids) if b in known]
    run(conn, "DELETE FROM userbases WHERE userid = :u AND accountid = :a", u=userid, a=acct)
    for b in want:
        run(conn, "INSERT INTO userbases (userid, baseid, accountid) VALUES (:u, :b, :a)", u=userid, b=b, a=acct)
    log(conn, user, "user-bases-saved", "user", userid, {"bases": want}, ip=client_ip(request))
    saved(conn)
    return {"baseids": want}
