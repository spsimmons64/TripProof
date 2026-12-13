###################################################################################################
# MTM Link: a company's own MTM credentials on each MTM state line, and the webhook MTM posts to.
###################################################################################################
import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.engine import Connection

from app import mtm, mtmsend
from app.activity import log
from app.db import get_conn, row, rows, run, saved, utcnow
from app.security import account_admin, client_ip, platform_admin, platform_viewer

router = APIRouter(prefix="/api", tags=["mtm"])


def _line(conn: Connection, acct: str, contractid: str) -> dict:
    """The company's state line, and that it is an MTM one."""
    held = row(conn, """
        SELECT c.recordid, c.state, p.code FROM companycontracts c JOIN payers p ON p.recordid = c.payerid
        WHERE c.recordid = :c AND c.accountid = :a
    """, c=contractid, a=acct)
    if not held:
        raise HTTPException(404, "No such state line")
    if held["code"] != "MTM":
        raise HTTPException(400, "MTM Link is only for an MTM state line.")
    return held


def _link(conn: Connection, acct: str, contractid: str) -> dict | None:
    return row(conn, "SELECT * FROM brokerlinks WHERE contractid = :c AND accountid = :a", c=contractid, a=acct)


def _shown(link: dict | None) -> dict:
    """What the company sees: its own credentials. The webhook and its history are the admin's."""
    if not link:
        return {"connected": False, "clientid": "", "scope": "", "hassecret": False, "active": True}
    return {"connected": True, "clientid": link["clientid"] or "", "scope": link["scope"] or "",
            "hassecret": bool(link["clientsecret"]), "active": bool(link["active"])}


@router.get("/company/payers/lines/{contractid}/mtm")
def get_mtm_link(contractid: str, user: dict = Depends(account_admin), conn: Connection = Depends(get_conn)):
    _line(conn, user["accountid"], contractid)
    return _shown(_link(conn, user["accountid"], contractid))


class LinkIn(BaseModel):
    clientid: str
    clientsecret: str | None = None    # blank keeps the one on file
    scope: str | None = None
    active: bool = True


@router.put("/company/payers/lines/{contractid}/mtm")
def save_mtm_link(contractid: str, body: LinkIn, request: Request, user: dict = Depends(account_admin),
                  conn: Connection = Depends(get_conn)):
    acct = user["accountid"]
    _line(conn, acct, contractid)
    if not body.clientid.strip():
        raise HTTPException(400, "Enter the Client ID MTM issued for this state.")
    held = _link(conn, acct, contractid)
    now = utcnow()
    lid = held["recordid"] if held else mtm.create_link(conn, acct, contractid, user["recordid"])
    run(conn, """
        UPDATE brokerlinks SET clientid = :cid, scope = :sc, active = :act, updated = :now, updatedby = :by
        WHERE recordid = :id
    """, cid=body.clientid.strip()[:128], sc=(body.scope or "").strip()[:255] or None,
        act=int(body.active), now=now, by=user["recordid"], id=lid)
    if (body.clientsecret or "").strip():
        sv, ss = mtm.seal(body.clientsecret.strip(), "mtmclient", lid)
        run(conn, "UPDATE brokerlinks SET clientsecret = :s, secretversion = :v, testedon = NULL, testresult = NULL "
                  "WHERE recordid = :id", s=ss, v=sv, id=lid)
    log(conn, user, "mtm-link-saved", "contract", contractid, {"active": body.active}, ip=client_ip(request))
    saved(conn)
    return _shown(_link(conn, acct, contractid))


@router.post("/company/payers/lines/{contractid}/mtm/test")
def test_mtm_link(contractid: str, request: Request, tasks: BackgroundTasks, user: dict = Depends(account_admin),
                  conn: Connection = Depends(get_conn)):
    """Ask MTM's identity server for a token with the credentials on file. Once it answers, the
    trips MTM already has for the company are pulled, after the answer has gone."""
    acct = user["accountid"]
    _line(conn, acct, contractid)
    link = _link(conn, acct, contractid)
    if not link:
        raise HTTPException(400, "Save the MTM credentials first.")
    try:
        mtm.token(conn, link)
        result, ok = "Connected", True
    except HTTPException as e:
        result, ok = str(e.detail), False
    run(conn, "UPDATE brokerlinks SET testedon = :now, testresult = :r WHERE recordid = :id",
        now=utcnow(), r=result[:255], id=link["recordid"])
    log(conn, user, "mtm-link-tested", "contract", contractid, {"ok": ok}, ip=client_ip(request))
    saved(conn)
    if not ok:
        raise HTTPException(502, result)
    if link["active"]:
        tasks.add_task(mtm.pull_link, link["recordid"])
    return _shown(_link(conn, acct, contractid))


@router.post("/company/payers/lines/{contractid}/mtm/pull")
def pull_mtm_trips(contractid: str, request: Request, user: dict = Depends(account_admin),
                   conn: Connection = Depends(get_conn)):
    """Read every trip MTM has for the company now, for when posts have not been arriving: MTM or
    the network was down. Trips missing here are booked, changed ones updated, ones MTM no longer
    lists canceled. Also done every hour on its own."""
    acct = user["accountid"]
    _line(conn, acct, contractid)
    link = _link(conn, acct, contractid)
    if not link or not link["clientid"] or not link["clientsecret"]:
        raise HTTPException(400, "Save the MTM credentials first.")
    if not link["active"]:
        raise HTTPException(400, "The connection is inactive.")
    log(conn, user, "mtm-trips-pulled", "contract", contractid, ip=client_ip(request))
    saved(conn)
    out = mtm.pull_link(link["recordid"]) or {}
    if "failed" in out:
        raise HTTPException(502, f"MTM: {out['failed']}")
    return {"result": mtm.pull_summary(out)}


@router.get("/brokers/mtm/{hookkey}")
def mtm_webhook_check(hookkey: str, conn: Connection = Depends(get_conn)):
    """A broker checking the address before linking it gets a plain yes. Nothing is read or
    changed; trips still arrive only as signed posts."""
    link = row(conn, "SELECT active FROM brokerlinks WHERE hookkey = :k OR hookalias = :k", k=hookkey)
    if not link or not link["active"]:
        raise HTTPException(404, "Not found")
    return {"ok": True}


@router.post("/brokers/mtm/{hookkey}")
async def mtm_webhook(hookkey: str, request: Request, tasks: BackgroundTasks, conn: Connection = Depends(get_conn)):
    """Where MTM posts. Stored and answered at once; worked after the answer has gone."""
    link = row(conn, "SELECT * FROM brokerlinks WHERE hookkey = :k OR hookalias = :k", k=hookkey)
    if not link or not link["active"]:
        raise HTTPException(404, "Not found")
    body = await request.body()
    if not mtm.signed(link, body, request.headers.get("X-MTM-Signature")):
        # Kept, sealed and never worked, so a broker signing with the wrong secret can be found
        # out and its trips worked once the secret is put right.
        mtm.refused(conn, link, body, request.headers)
        saved(conn)
        raise HTTPException(401, "Signature required")
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Not JSON") from None
    if not isinstance(event, dict):
        raise HTTPException(400, "Not an event")
    eid = mtm.receive(conn, link, body, event)
    saved(conn)
    tasks.add_task(mtm.work, eid)
    return {"ok": True}


# ---------------------------------------------------------------------------------------------
# The admin side: the webhook MTM is given for each MTM state line, and how it is doing.
# ---------------------------------------------------------------------------------------------

def for_admin(conn: Connection, accountid: str) -> list[dict]:
    out = []
    for line in rows(conn, """
        SELECT c.recordid AS contractid, c.state, c.status, l.recordid, l.hookkey, l.hooksecret, l.hookversion,
               l.clientid, l.clientsecret IS NOT NULL AS hassecret, l.active, l.testedon, l.testresult,
               l.lasteventon, l.lastpullon, l.lastpullresult
        FROM companycontracts c JOIN payers p ON p.recordid = c.payerid
        LEFT JOIN brokerlinks l ON l.contractid = c.recordid
        WHERE c.accountid = :a AND p.code = 'MTM' ORDER BY c.state
    """, a=accountid):
        shown = {"contractid": line["contractid"], "state": line["state"], "linestatus": line["status"],
                 "connected": bool(line["recordid"])}
        if line["recordid"]:
            shown.update(webhookurl=mtm.webhook_url(line), webhooksecret=mtm.hook_secret(line),
                         credentials=bool(line["clientid"] and line["hassecret"]), active=bool(line["active"]),
                         testedon=line["testedon"], testresult=line["testresult"], lasteventon=line["lasteventon"],
                         lastpullon=line["lastpullon"], lastpullresult=line["lastpullresult"],
                         events=mtm.recent(conn, line["recordid"]),
                         sends=mtmsend.recent(conn, line["recordid"]))
        out.append(shown)
    return out


@router.post("/admin/accounts/{accountid}/mtm/{contractid}")
def create_webhook(accountid: str, contractid: str, request: Request, user: dict = Depends(platform_admin),
                   conn: Connection = Depends(get_conn)):
    _line(conn, accountid, contractid)
    if not _link(conn, accountid, contractid):
        mtm.create_link(conn, accountid, contractid, user["recordid"])
        log(conn, user, "mtm-webhook-created", "contract", contractid, accountid=accountid, ip=client_ip(request))
    saved(conn)
    return for_admin(conn, accountid)


# ---------------------------------------------------------------------------------------------
# Company > Broker Connections: one row per state line with a broker whose API is offered.
# ---------------------------------------------------------------------------------------------

@router.get("/company/broker-connections")
def broker_connections(user: dict = Depends(account_admin), conn: Connection = Depends(get_conn)):
    from app import brokerapi
    codes = brokerapi.offered_codes(conn)
    if not codes:
        return {"connections": []}
    out = rows(conn, f"""
        SELECT c.recordid AS contractid, c.state, c.status AS linestatus, p.code, p.name AS broker,
               l.recordid IS NOT NULL AS connected, l.clientid, l.clientsecret IS NOT NULL AS hassecret,
               l.scope, l.active, l.testedon, l.testresult, l.lasteventon
        FROM companycontracts c JOIN payers p ON p.recordid = c.payerid
        LEFT JOIN brokerlinks l ON l.contractid = c.recordid
        WHERE c.accountid = :a AND p.code IN ({", ".join(f":c{i}" for i in range(len(codes)))})
        ORDER BY p.name, c.state
    """, a=user["accountid"], **{f"c{i}": c for i, c in enumerate(codes)})
    for x in out:
        x["fields"] = brokerapi.adapter(x["code"])["fields"]
        x["connected"] = bool(x["connected"])
        x["ready"] = bool(x["clientid"] and x["hassecret"])
        x["active"] = bool(x["active"]) if x["connected"] else True
    return {"connections": out}


# ---------------------------------------------------------------------------------------------
# Admin > Brokers > a broker's API tab.
# ---------------------------------------------------------------------------------------------

def _broker(conn: Connection, payerid: str) -> dict:
    p = row(conn, "SELECT recordid, code, name FROM payers WHERE recordid = :p AND accountid IS NULL", p=payerid)
    if not p:
        raise HTTPException(404, "No such broker")
    return p


@router.get("/admin/brokers/{payerid}/api")
def broker_api(payerid: str, user: dict = Depends(platform_viewer), conn: Connection = Depends(get_conn)):
    from app import brokerapi
    p = _broker(conn, payerid)
    a = brokerapi.adapter(p["code"])
    if not a:
        return {"built": False}
    got = brokerapi.settings_for(conn, p["code"])
    links = []
    for acct in rows(conn, """
        SELECT DISTINCT c.accountid, ac.name FROM companycontracts c JOIN accounts ac ON ac.recordid = c.accountid
        WHERE c.payerid = :p AND ac.deleted IS NULL ORDER BY ac.name
    """, p=payerid):
        for x in for_admin(conn, acct["accountid"]):
            x.pop("events", None)
            links.append({**x, "accountid": acct["accountid"], "customer": acct["name"]})
    return {"built": True, "name": a["name"], "fields": a["fields"], "webhook": a["webhook"],
            "environments": brokerapi.ENVIRONMENTS, **got, "connections": links}


class BrokerApiIn(BaseModel):
    environment: str
    idpurl: str
    apiurl: str
    offered: bool


@router.put("/admin/brokers/{payerid}/api")
def save_broker_api(payerid: str, body: BrokerApiIn, request: Request, user: dict = Depends(platform_admin),
                    conn: Connection = Depends(get_conn)):
    from app import brokerapi
    p = _broker(conn, payerid)
    if not brokerapi.adapter(p["code"]):
        raise HTTPException(400, f"No API is built for {p['name']}.")
    if body.environment not in brokerapi.ENVIRONMENTS:
        raise HTTPException(400, "Choose the environment.")
    for name, url in (("IDP URL", body.idpurl), ("API URL", body.apiurl)):
        if not url.strip().lower().startswith("https://"):
            raise HTTPException(400, f"The {name} must start with https://")
    brokerapi.save(conn, payerid, body.environment, body.idpurl.strip(), body.apiurl.strip(), body.offered,
                   user["recordid"])
    log(conn, user, "broker-api-saved", "payer", payerid,
        {"environment": body.environment, "offered": body.offered}, ip=client_ip(request))
    saved(conn)
    return broker_api(payerid, user, conn)
