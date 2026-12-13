###################################################################################################
# MTM Link - MTM's trips arriving on their own.
#
# MTM posts every event for a provider to a webhook address that provider gave them: a trip
# assigned (10), taken away (11), its status changed (12 - anything but 1, Valid, is a
# cancellation) and its details changed (13). Every post but 11 carries the whole trip.
#
# Each company enters its own credentials on its MTM state line (Payers), because MTM issues one
# set per provider per state. The webhook address carries the line's own key; a post is believed
# only with a matching X-MTM-Signature, the base64 HMAC of the body under the line's secret.
#
# MTM gives up on a post after five seconds and sends it again, so a post is sealed and stored and
# answered first, and worked afterwards. Resent and out-of-order posts are expected: a trip is
# found by MTM's trip ID, and a post older (lastEdited) than the version held changes nothing.
###################################################################################################
import base64
import hashlib
import hmac
import logging
import json
import secrets
from datetime import datetime, timedelta

import httpx
from fastapi import HTTPException
from sqlalchemy.engine import Connection

from app import crypto, dispatch, sms
from app.activity import log
from app.config import settings
from app.db import newid, row, rows, run, utcnow

logger = logging.getLogger("tripproof.mtm")

# Where MTM is: one pair for every company, set on MTM's API tab (admin Brokers).
def idp_url(conn: Connection) -> str:
    from app import brokerapi
    return brokerapi.settings_for(conn, "MTM")["idpurl"]


def api_url(conn: Connection) -> str:
    from app import brokerapi
    return brokerapi.settings_for(conn, "MTM")["apiurl"]

ASSIGNED, UNASSIGNED, STATUS, UPDATED = 10, 11, 12, 13
# Not one of MTM's: a trip found by TripProof's own pull rather than posted.
PULLED = 0
EVENTS = {ASSIGNED: "Trip assigned", UNASSIGNED: "Trip removed", STATUS: "Status changed",
          UPDATED: "Trip updated", PULLED: "Pulled from MTM"}
VALID = 1
# A member who did not come out: a no-show on the trip, not a cancellation. MTM sends it back when
# the office records one (mtmsend.no_show), and when MTM records one itself.
NO_SHOW_BY_MEMBER = 7

# Who an MTM change is recorded as.
ACTOR_NAME = "MTM LINK"


def actor(accountid: str) -> dict:
    return {"accountid": accountid, "recordid": None, "name": ACTOR_NAME}


def _aad(kind: str, recordid: str) -> str:
    return f"{kind}:{recordid}"


def create_link(conn: Connection, accountid: str, contractid: str, by: str | None) -> str:
    """The webhook for one MTM state line: its address key and signing secret, made once."""
    lid = newid()
    key, secret = new_link_secrets()
    hv, hs = seal(secret, "mtmhook", lid)
    run(conn, """
        INSERT INTO brokerlinks (recordid, accountid, contractid, idpurl, apiurl, hookkey, hooksecret,
                                 hookversion, added, addedby)
        VALUES (:id, :a, :c, :idp, :api, :k, :hs, :hv, :now, :by)
    """, id=lid, a=accountid, c=contractid, idp=idp_url(conn), api=api_url(conn), k=key, hs=hs, hv=hv,
        now=utcnow(), by=by)
    return lid


def webhook_url(link: dict) -> str:
    return f"{settings.public_url.rstrip('/')}/api/brokers/mtm/{link['hookkey']}"


def new_link_secrets() -> tuple[str, str]:
    """The webhook key (in the address) and the signing secret given to MTM."""
    return secrets.token_urlsafe(24), secrets.token_urlsafe(32)


def seal(value: str, kind: str, recordid: str) -> tuple[int, str]:
    return crypto.seal_json(value, _aad(kind, recordid))


def unseal(version: int | None, payload: str | None, kind: str, recordid: str):
    if not payload or version is None:
        return None
    return crypto.open_json(version, payload, _aad(kind, recordid))


def hook_secret(link: dict) -> str:
    return unseal(link["hookversion"], link["hooksecret"], "mtmhook", link["recordid"])


def client_secret(link: dict) -> str | None:
    return unseal(link["secretversion"], link["clientsecret"], "mtmclient", link["recordid"])


def signed(link: dict, body: bytes, signature: str | None) -> bool:
    """Whether the post carries this line's signature. MTM signs with SHA256 or SHA512, keyed by
    the webhook secret we gave it or, as its sandbox did from 12/03/2026, by the line's own
    Client Secret. Both are secrets only MTM and the company hold."""
    if not signature:
        return False
    given = signature.strip()
    keys = [k for k in (hook_secret(link), client_secret(link)) if k]
    for key in keys:
        for algo in (hashlib.sha256, hashlib.sha512):
            want = base64.b64encode(hmac.new(key.encode(), body, algo).digest()).decode()
            if hmac.compare_digest(want, given):
                return True
    return False


def token(conn: Connection, link: dict, timeout: float = 15.0) -> str:
    """An access token from MTM's identity server for this line's credentials."""
    secret = client_secret(link)
    if not link.get("clientid") or not secret:
        raise HTTPException(400, "Enter the Client ID and Client Secret MTM issued for this state.")
    # MTM's reference: the scope "should always be api.api1". A line with its own keeps it.
    form = {"grant_type": "client_credentials", "client_id": link["clientid"], "client_secret": secret,
            "scope": link.get("scope") or "api.api1"}
    try:
        r = httpx.post(idp_url(conn), data=form, timeout=timeout)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"MTM could not be reached: {type(e).__name__}") from None
    if r.status_code != 200:
        said = ""
        try:
            said = r.json().get("error_description") or r.json().get("error") or ""
        except ValueError:
            pass
        raise HTTPException(502, f"MTM refused the credentials ({r.status_code}{': ' + said if said else ''}).")
    got = r.json().get("access_token")
    if not got:
        raise HTTPException(502, "MTM answered without an access token.")
    return got


# ---------------------------------------------------------------------------------------------
# A trip as MTM sends it, read into what TripProof keeps.
# ---------------------------------------------------------------------------------------------

def _when(value) -> datetime | None:
    """MTM's local wall-clock times ("2022-07-13T10:00:00", sometimes with fractions or a Z)."""
    if not value:
        return None
    text = str(value).replace("Z", "")
    try:
        return datetime.fromisoformat(text.split(".")[0])
    except ValueError:
        return None


def _place(t: dict, side: str) -> str:
    street = " ".join(x for x in (t.get(f"{side}Address1"), t.get(f"{side}Address2")) if x)
    tail = " ".join(x for x in (t.get(f"{side}State"), t.get(f"{side}Zip")) if x)
    return ", ".join(x for x in (street, t.get(f"{side}City"), tail) if x).upper()[:255]


def service_level(t: dict) -> str:
    said = " ".join(str(t.get(k) or "") for k in ("levelOfService", "vehicleType", "modeOfTransportation",
                                                    "passengerTypeDescription")).lower()
    bari = "bari" in said
    if "stretcher" in said:
        return "baristretcher" if bari else "stretcher"
    if t.get("isWheelChair") or "wheelchair" in said:
        return "bariwheelchair" if bari else "wheelchair"
    return "ambulatory"


def _note(t: dict) -> str | None:
    parts = []
    if t.get("isWillCall"):
        parts.append("WILL CALL")
    if t.get("requiresAttendant"):
        parts.append("ATTENDANT REQUIRED")
    if t.get("additionalPassengerCount"):
        parts.append(f"ADDITIONAL PASSENGERS: {t['additionalPassengerCount']}")
    if t.get("numberOfCarSeatsRequired"):
        parts.append(f"CAR SEATS: {t['numberOfCarSeatsRequired']}")
    if t.get("serviceAnimals"):
        parts.append(f"SERVICE ANIMALS: {t['serviceAnimals']}")
    for k in ("levelOfService", "specialNeeds", "driverPickNotes", "driverDropNotes"):
        if (t.get(k) or "").strip():
            parts.append(" ".join(str(t[k]).split()))
    return " - ".join(parts).upper()[:512] or None


def _pickup(t: dict, here: tuple | None, there: tuple | None) -> datetime | None:
    """When to collect them. A return gives the time; a trip to an appointment is collected the
    drive and ten minutes before it, to the five minutes below - as Book A Trip works it out."""
    asked = _when(t.get("requestedPickTime"))
    if asked:
        return asked
    appt = _when(t.get("appointmentTime"))
    if not appt:
        return _when(t.get("scheduledPickWindowBegin"))
    minutes = dispatch.leg_minutes({"pickupat": appt, "pickuplat": here and here[0], "pickuplng": here and here[1],
                                    "dropofflat": there and there[0], "dropofflng": there and there[1]})
    at = appt - timedelta(minutes=minutes + 10)
    return at.replace(minute=at.minute - at.minute % 5, second=0, microsecond=0)


def _point(t: dict, side: str) -> tuple | None:
    lat, lng = t.get(f"{side}Latitude"), t.get(f"{side}Longitude")
    return (lat, lng) if lat and lng else None


def _held(conn: Connection, acct: str, providertripid: str) -> dict | None:
    return row(conn, """
        SELECT t.recordid, t.externalid, t.cancelledon, t.cancelreason, t.brokeredited
        FROM trips t JOIN payers p ON p.recordid = t.brokerid
        WHERE t.accountid = :a AND t.brokertripno = :n AND p.code = 'MTM' AND t.deleted IS NULL
        ORDER BY t.added DESC LIMIT 1
    """, a=acct, n=providertripid[:40].upper())


def _mtm_payer(conn: Connection) -> str:
    return row(conn, "SELECT recordid FROM payers WHERE code = 'MTM' AND accountid IS NULL")["recordid"]


def _book(conn: Connection, link: dict, providertripid: str, t: dict) -> str:
    from app.routers import trips as tripsmod
    acct = link["accountid"]
    here, there = _point(t, "pick"), _point(t, "drop")
    pickupat = _pickup(t, here, there)
    if not pickupat:
        raise ValueError("MTM sent no appointment or pickup time")
    tripdate = (_when(t.get("tripDate")) or pickupat).date()
    who = " ".join(x for x in (t.get("memberFirstName"), t.get("memberLastName")) if x).upper()[:160]
    booking = tripsmod.Booking(
        passenger=who or "MTM MEMBER", passengerphone=(t.get("memberPhoneNumber") or "")[:32] or None,
        tripdate=tripdate, servicelevel=service_level(t), payer="broker", brokerid=_mtm_payer(conn),
        brokertripno=providertripid, note=_note(t),
        legs=[tripsmod.Leg(pickupat=pickupat, appointmentat=_when(t.get("appointmentTime")),
                           pickupplace=_place(t, "pick"), dropoffplace=_place(t, "drop"))])
    got = tripsmod.book(conn, actor(acct), booking, assigned=True)
    tripid = got["recordid"]
    # MTM's own price and its own map points: what they will pay, and where they say it is.
    run(conn, """
        UPDATE trips SET brokerstate = 'accepted', brokeredited = :ed,
                         billedamount = COALESCE(:cost, billedamount)
        WHERE recordid = :t AND accountid = :a
    """, ed=_when(t.get("lastEdited")), cost=t.get("tripCost"), t=tripid, a=acct)
    if here or there:
        run(conn, """
            UPDATE triplegs SET pickuplat = COALESCE(:plat, pickuplat), pickuplng = COALESCE(:plng, pickuplng),
                                dropofflat = COALESCE(:dlat, dropofflat), dropofflng = COALESCE(:dlng, dropofflng)
            WHERE tripid = :t AND accountid = :a
        """, plat=here and here[0], plng=here and here[1], dlat=there and there[0], dlng=there and there[1],
            t=tripid, a=acct)
    log(conn, actor(acct), "trip-booked", "trip", tripid, {"broker": "MTM", "providertripid": providertripid})
    return tripid


def _update(conn: Connection, link: dict, held: dict, t: dict) -> str:
    """The trip as MTM now has it. A driver already on it is told it changed."""
    acct = link["accountid"]
    here, there = _point(t, "pick"), _point(t, "drop")
    pickupat = _pickup(t, here, there)
    who = " ".join(x for x in (t.get("memberFirstName"), t.get("memberLastName")) if x).upper()[:160]
    run(conn, """
        UPDATE trips SET passenger = COALESCE(NULLIF(:p, ''), passenger), passengerphone = :ph,
                         servicelevel = :svc, note = :n, billedamount = COALESCE(:cost, billedamount),
                         brokeredited = :ed, updated = :now
        WHERE recordid = :t AND accountid = :a
    """, p=who, ph=(t.get("memberPhoneNumber") or "")[:32] or None, svc=service_level(t), n=_note(t),
        cost=t.get("tripCost"), ed=_when(t.get("lastEdited")), now=utcnow(), t=held["recordid"], a=acct)
    leg = row(conn, "SELECT recordid, driverid, pickupat, pickupplace, dropoffplace FROM triplegs "
                    "WHERE tripid = :t AND accountid = :a ORDER BY legnumber LIMIT 1", t=held["recordid"], a=acct)
    if not leg:
        return "updated"
    pp, dp = _place(t, "pick"), _place(t, "drop")
    run(conn, """
        UPDATE triplegs SET pickupat = COALESCE(:pa, pickupat), appointmentat = :appt, servicelevel = :svc,
                            pickupplace = :pp, dropoffplace = :dp,
                            pickuplat = COALESCE(:plat, pickuplat), pickuplng = COALESCE(:plng, pickuplng),
                            dropofflat = COALESCE(:dlat, dropofflat), dropofflng = COALESCE(:dlng, dropofflng)
        WHERE recordid = :l AND accountid = :a
    """, pa=pickupat, appt=_when(t.get("appointmentTime")), svc=service_level(t), pp=pp, dp=dp,
        plat=here and here[0], plng=here and here[1], dlat=there and there[0], dlng=there and there[1],
        l=leg["recordid"], a=acct)
    moved = (pickupat and pickupat != leg["pickupat"]) or pp != leg["pickupplace"] or dp != leg["dropoffplace"]
    if moved and leg["driverid"]:
        sms.tell(conn, acct, leg["driverid"], "changed",
                 f"Trip {held['externalid']}, pickup {sms.when(pickupat or leg['pickupat'])}, has changed. Open the app.",
                 held["recordid"], leg["recordid"])
    log(conn, actor(acct), "trip-edited", "trip", held["recordid"], {"broker": "MTM"})
    return "updated"


def _cancel(conn: Connection, link: dict, held: dict, note: str) -> str:
    from app.routers import trips as tripsmod
    if held["cancelledon"]:
        return "alreadycancelled"
    tripsmod.cancel(conn, actor(link["accountid"]), held["recordid"], "broker", note)
    log(conn, actor(link["accountid"]), "trip-cancelled", "trip", held["recordid"],
        {"reason": "broker", "note": note})
    return "cancelled"


def _no_show(conn: Connection, link: dict, held: dict) -> str:
    """MTM says the member did not show: every leg not yet driven is a no-show, to be read before
    billing, as when the office records one."""
    legs = rows(conn, """SELECT recordid FROM triplegs WHERE tripid = :t AND executionstate <> 'completed'
                         AND (outcomestate IS NULL OR outcomestate = '')""", t=held["recordid"])
    if not legs:
        return "alreadynoshow"
    for leg in legs:
        run(conn, "UPDATE triplegs SET outcomestate = 'noshow' WHERE recordid = :l", l=leg["recordid"])
        log(conn, actor(link["accountid"]), "trip-outcome", "trip", held["recordid"],
            {"legid": leg["recordid"], "outcome": "noshow", "note": "MTM: NO-SHOW BY MEMBER"})
    run(conn, "UPDATE trips SET verifystate = 'awaitingreview', updated = :now WHERE recordid = :t "
              "AND verifystate = 'notready'", now=utcnow(), t=held["recordid"])
    return "noshow"


def apply(conn: Connection, link: dict, event: dict) -> tuple[str, str | None]:
    """One event, worked. Returns (outcome, tripid)."""
    kind = event.get("eventTypeId")
    ptid = (event.get("providerTripId") or (event.get("eventData") or {}).get("providerTripId") or "").strip()
    if not ptid:
        return "notripid", None
    t = event.get("eventData") or {}
    held = _held(conn, link["accountid"], ptid)
    if held and t and held["brokeredited"] and _when(t.get("lastEdited")) \
            and _when(t["lastEdited"]) < held["brokeredited"]:
        return "stale", held["recordid"]
    if kind == UNASSIGNED:
        if not held:
            return "unknowntrip", None
        return _cancel(conn, link, held, "MTM MOVED THE TRIP TO ANOTHER PROVIDER"), held["recordid"]
    if kind not in (ASSIGNED, STATUS, UPDATED, PULLED):
        return "unknownevent", held and held["recordid"]
    if t.get("tripStatusId") == NO_SHOW_BY_MEMBER and held and not held["cancelledon"]:
        return _no_show(conn, link, held), held["recordid"]
    if t.get("tripStatusId") not in (None, VALID):
        if not held:
            return "cancelledunbooked", None
        said = (t.get("tripStatus") or "").upper()
        return _cancel(conn, link, held, f"MTM CANCELED THE TRIP{': ' + said if said else ''}"), held["recordid"]
    if held and not held["cancelledon"]:
        return _update(conn, link, held, t), held["recordid"]
    if held and held["cancelledon"] and held["cancelreason"] != "broker":
        # Cancelled here by the office: MTM still having it is for the office to settle with MTM.
        return "cancelledhere", held["recordid"]
    return "booked", _book(conn, link, ptid, t)


def receive(conn: Connection, link: dict, body: bytes, event: dict, posted: bool = True) -> str:
    """Store the post, sealed, before anything else. Returns the event's record id. `posted` is
    False for a trip found by the pull, which is not a post from MTM."""
    eid = newid()
    version, payload = crypto.seal_json(event, _aad("mtmevent", eid))
    run(conn, """
        INSERT INTO brokerevents (recordid, accountid, linkid, eventtypeid, providertripid, payload,
                                  payloadversion, received)
        VALUES (:id, :a, :l, :k, :p, :pl, :v, :now)
    """, id=eid, a=link["accountid"], l=link["recordid"], k=event.get("eventTypeId"),
        p=(event.get("providerTripId") or "")[:40] or None, pl=payload, v=version, now=utcnow())
    if posted:
        run(conn, "UPDATE brokerlinks SET lasteventon = :now WHERE recordid = :l", now=utcnow(), l=link["recordid"])
    return eid


# Return To Broker's reasons, as the names MTM's /turnbackreasons gives for them.
TURNBACK_REASONS = {
    "drivershortage": "Full or over capacity", "vehicleunavailable": "Vehicle Issue",
    "outsidearea": "Trip not in service area", "outsidehours": "One or many legs is outside of business hours",
    "wronglevel": "Transportation mode not provided or available", "capacity": "Full or over capacity",
    "other": "Other",
}


def link_of_trip(conn: Connection, accountid: str, tripid: str) -> dict | None:
    """The active MTM link a trip came in through, if it did."""
    return row(conn, """
        SELECT l.* FROM brokerlinks l
        WHERE l.accountid = :a AND l.active = 1
          AND EXISTS (SELECT 1 FROM brokerevents e WHERE e.linkid = l.recordid AND e.tripid = :t)
        LIMIT 1
    """, a=accountid, t=tripid)


def turn_back(conn: Connection, accountid: str, tripid: str, providertripid: str | None, reason: str,
              timeout: float = 20.0) -> bool:
    """Hand a trip that came through MTM Link back to MTM. False when it did not come through a link
    (it goes back the old way, by phone or portal); raises when MTM would not take it, so the return
    is not saved as sent."""
    return _tell(conn, accountid, tripid, providertripid, "turnback",
                 {"providerTripId": providertripid, "turnbackReason": TURNBACK_REASONS.get(reason, "Other")},
                 "take trip {} back", "returned", timeout)


def member_cancel(conn: Connection, accountid: str, tripid: str, providertripid: str | None,
                  timeout: float = 20.0) -> bool:
    """Tell MTM the member canceled a trip that came through MTM Link, before anyone was en route.
    False when it did not come through a link; raises when MTM would not take it."""
    return _tell(conn, accountid, tripid, providertripid, "membercancel", {"providerTripId": providertripid},
                 "cancel trip {}", "canceled", timeout)


def _tell(conn: Connection, accountid: str, tripid: str, providertripid: str | None, endpoint: str, body: dict,
          what: str, done: str, timeout: float) -> bool:
    link = link_of_trip(conn, accountid, tripid)
    if not link or not providertripid:
        return False
    tok = token(conn, link)
    try:
        r = httpx.post(api_url(conn).rstrip("/") + f"/provider/trip/v1/{endpoint}", json=body,
                       headers={"Authorization": f"Bearer {tok}"}, timeout=timeout)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"MTM could not be reached: {type(e).__name__}. The trip was not {done}.") from None
    if r.status_code != 200:
        said = ""
        try:
            got = r.json()
            # MTM answers with a list of {code, message}, or with the message as a bare string.
            said = got if isinstance(got, str) else \
                got[0].get("message") if isinstance(got, list) and got and isinstance(got[0], dict) else ""
            said = str(said or "")[:300]
        except ValueError:
            pass
        raise HTTPException(502, f"MTM would not {what.format(providertripid)} ({r.status_code}"
                                 f"{': ' + said if said else ''}). The trip was not {done}.")
    return True


REFUSED_MAX = 512 * 1024


def refused(conn: Connection, link: dict, body: bytes, headers) -> str:
    """A post whose signature did not match: kept sealed with its headers, marked and not worked."""
    try:
        event = json.loads(body) if len(body) <= REFUSED_MAX else {}
    except ValueError:
        event = {}
    if not isinstance(event, dict):
        event = {}
    data = event.get("eventData") if isinstance(event.get("eventData"), dict) else {}
    tripno = str(event.get("providerTripId") or data.get("providerTripId") or "")[:40] or None
    kind = event.get("eventTypeId") if isinstance(event.get("eventTypeId"), int) else None
    eid = newid()
    kept = {"body": base64.b64encode(body[:REFUSED_MAX]).decode(),
            "headers": {k: v for k, v in headers.items() if k.lower() not in ("authorization", "cookie")}}
    version, payload = crypto.seal_json(kept, _aad("mtmevent", eid))
    now = utcnow()
    run(conn, """
        INSERT INTO brokerevents (recordid, accountid, linkid, eventtypeid, providertripid, payload,
                                  payloadversion, received, processedon, outcome, error)
        VALUES (:id, :a, :l, :k, :p, :pl, :v, :now, :now, 'unsigned', :err)
    """, id=eid, a=link["accountid"], l=link["recordid"], k=kind, p=tripno, pl=payload, v=version, now=now,
        err="Signature did not match" if headers.get("X-MTM-Signature") else "No signature")
    return eid


# A trip the office changed while MTM's post about it was being worked ("Record has changed since
# last read", or a deadlock): worked again once, when it sees what the office saved.
RETRY_CODES = (1020, 1213)


def work(eventid: str, tries: int = 2) -> None:
    """Work one stored event in its own transaction, recording what came of it."""
    from sqlalchemy.exc import OperationalError
    from app.db import engine, saved
    try:
        # Committed through saved(), so a text to a driver goes out only once the change is written.
        with engine.connect() as conn:
            try:
                ev = row(conn, "SELECT * FROM brokerevents WHERE recordid = :e AND processedon IS NULL "
                               "FOR UPDATE", e=eventid)
                if not ev:
                    conn.rollback()
                    return
                link = row(conn, "SELECT * FROM brokerlinks WHERE recordid = :l", l=ev["linkid"])
                event = crypto.open_json(ev["payloadversion"], ev["payload"], _aad("mtmevent", eventid))
                outcome, tripid = apply(conn, link, event)
                run(conn, "UPDATE brokerevents SET processedon = :now, outcome = :o, tripid = :t WHERE recordid = :e",
                    now=utcnow(), o=outcome, t=tripid, e=eventid)
                saved(conn)
            except BaseException:
                conn.rollback()
                conn.info.pop("after_commit", None)
                raise
    except OperationalError as e:
        if tries > 1 and getattr(e.orig, "args", [None])[0] in RETRY_CODES:
            import time
            time.sleep(0.5)
            return work(eventid, tries - 1)
        _failed(eventid, e)
    except Exception as e:  # noqa: BLE001 - recorded on the event, never lost
        _failed(eventid, e)


def _failed(eventid: str, e: Exception) -> None:
    from app.db import tx
    said = e.detail if isinstance(e, HTTPException) else f"{type(e).__name__}: {e}"
    logger.warning("MTM event %s failed: %s", eventid, type(e).__name__)
    with tx() as conn:
        run(conn, "UPDATE brokerevents SET processedon = :now, outcome = 'failed', error = :err "
                  "WHERE recordid = :e", now=utcnow(), err=str(said)[:512], e=eventid)


def recent(conn: Connection, linkid: str, n: int = 10) -> list[dict]:
    """The last posts on a line, without their contents."""
    out = rows(conn, """
        SELECT eventtypeid, providertripid, received, outcome, error FROM brokerevents
        WHERE linkid = :l ORDER BY received DESC LIMIT :n
    """, l=linkid, n=n)
    for e in out:
        e["event"] = EVENTS.get(e["eventtypeid"], f"Event {e['eventtypeid']}")
    return out


# ---------------------------------------------------------------------------------------------
# The pull: every trip MTM lists for the provider, read through the same steps as a post.
#
# Run the first time a connection tests Connected - MTM assigns up to three weeks ahead, and the
# webhook only tells of what happens after it is linked - and every night after, so a post that
# never arrived is caught by morning. MTM's search reaches one day back and thirty ahead.
#
# A future trip booked through the connection that MTM no longer lists has been taken away, and is
# cancelled as a "removed" post would cancel it. Only when every page was read: a search cut short
# says nothing about the trips it did not reach.
# ---------------------------------------------------------------------------------------------

PULL_DAYS = 29
MAX_PAGES = 400                     # per day: MTM answers one trip a page


def search(conn: Connection, link: dict, start, end, timeout: float = 30.0) -> tuple[list[dict], bool]:
    """MTM's trips for this line from `start` to `end` (dates, MTM's local time), and whether every
    page was read. Asked one day at a time: MTM refuses a range much over two weeks."""
    tok = token(conn, link)
    url = api_url(conn).rstrip("/") + "/provider/trip/v1/searchtrips"
    found, seen, whole = [], set(), True
    day = start
    while day <= end:
        for page in range(1, MAX_PAGES + 1):
            try:
                r = httpx.get(url, params={"startDate": f"{day:%Y-%m-%d}T00:00:00Z",
                                           "endDate": f"{day:%Y-%m-%d}T23:59:59Z", "pageNumber": page},
                              headers={"Authorization": f"Bearer {tok}"}, timeout=timeout)
            except httpx.HTTPError as e:
                raise HTTPException(502, f"MTM could not be reached: {type(e).__name__}") from None
            if r.status_code != 200:
                raise HTTPException(502, f"MTM refused the trip search ({r.status_code}).")
            got = r.json()
            if not isinstance(got, list):
                raise HTTPException(502, "MTM's trip search answered with something other than a list of trips.")
            # A page with nothing new is the end, whether MTM sends an empty page or the last one again.
            fresh = [t for t in got if str(t.get("providerTripId") or "").strip()
                     and str(t["providerTripId"]).strip() not in seen]
            if not fresh:
                break
            seen.update(str(t["providerTripId"]).strip() for t in fresh)
            found.extend(fresh)
        else:
            whole = False
        day += timedelta(days=1)
    return found, whole


def _record(conn: Connection, link: dict, event: dict, act) -> str:
    """Store what the pull found as an event and work it, so it is on the card like a post. A trip
    that cannot be booked is recorded as failed and the pull goes on to the next."""
    eid = receive(conn, link, b"", event, posted=False)
    texts = list(conn.info.get("after_commit", []))
    step = conn.begin_nested()
    try:
        outcome, tripid = act()
        step.commit()
        error = None
    except Exception as e:  # noqa: BLE001 - recorded on the event
        step.rollback()
        # Nobody is told about a change that was not kept.
        conn.info["after_commit"] = texts
        outcome, tripid = "failed", None
        error = str(e.detail if isinstance(e, HTTPException) else f"{type(e).__name__}: {e}")[:512]
    run(conn, "UPDATE brokerevents SET processedon = :now, outcome = :o, tripid = :t, error = :err WHERE recordid = :e",
        now=utcnow(), o=outcome, t=tripid, err=error, e=eid)
    return outcome


def pull(conn: Connection, link: dict) -> dict:
    """Read every trip MTM lists for this line and bring TripProof into line with it."""
    from app.db import localnow
    tz = (row(conn, "SELECT timezone FROM accounts WHERE recordid = :a", a=link["accountid"]) or {}).get("timezone")
    today = localnow(tz or "America/New_York").date()
    start, end = today - timedelta(days=1), today + timedelta(days=PULL_DAYS)
    found, complete = search(conn, link, start, end)
    counts: dict[str, int] = {}
    listed = set()
    for t in found:
        ptid = str(t["providerTripId"]).strip()
        listed.add(ptid[:40].upper())
        held = _held(conn, link["accountid"], ptid)
        if held and not held["cancelledon"] and held["brokeredited"] \
                and _when(t.get("lastEdited")) == held["brokeredited"]:
            outcome = "unchanged"                      # as we have it: nothing to record
        elif not held and t.get("tripStatusId") not in (None, VALID):
            outcome = "notvalid"                       # cancelled or turned back before we ever had it
        elif not held and (when := _when(t.get("tripDate")) or _when(t.get("appointmentTime"))) \
                and when.date() < today:
            outcome = "past"                           # a day already over: nobody can drive it now
        else:
            event = {"eventTypeId": PULLED, "providerTripId": ptid, "eventData": t}
            outcome = _record(conn, link, event, lambda e=event: apply(conn, link, e))
        counts[outcome] = counts.get(outcome, 0) + 1
    if complete:
        for gone in rows(conn, """
            SELECT t.recordid, t.externalid, t.cancelledon, t.cancelreason, t.brokeredited, t.brokertripno
            FROM trips t
            WHERE t.accountid = :a AND t.brokertripno IS NOT NULL AND t.cancelledon IS NULL AND t.deleted IS NULL
              AND t.tripdate > :today AND t.tripdate <= :end
              AND EXISTS (SELECT 1 FROM brokerevents e WHERE e.linkid = :l AND e.tripid = t.recordid)
        """, a=link["accountid"], today=today, end=end, l=link["recordid"]):
            if gone["brokertripno"] in listed:
                continue
            event = {"eventTypeId": PULLED, "providerTripId": gone["brokertripno"]}
            outcome = _record(conn, link, event, lambda g=gone: (
                "notlisted" if _cancel(conn, link, g, "MTM NO LONGER LISTS THE TRIP") == "cancelled" else "alreadycancelled",
                g["recordid"]))
            counts[outcome] = counts.get(outcome, 0) + 1
    return {"listed": len(found), "complete": complete, "counts": counts}


PULL_WORDS = [("booked", "booked"), ("updated", "updated"), ("cancelled", "canceled"),
              ("notlisted", "canceled as no longer listed"), ("failed", "failed"),
              ("unchanged", "unchanged")]


def pull_summary(out: dict) -> str:
    c = out["counts"]
    said = ", ".join(f"{c[k]} {w}" for k, w in PULL_WORDS if c.get(k))
    head = f"{out['listed']} listed" + ("" if out["complete"] else " (search cut short)")
    return f"{head}{' - ' + said if said else ''}"


def pull_link(linkid: str) -> dict | None:
    """One line's pull in its own transaction, recorded on the line whatever came of it."""
    from app.db import engine, saved, tx
    try:
        with engine.connect() as conn:
            try:
                link = row(conn, "SELECT * FROM brokerlinks WHERE recordid = :l", l=linkid)
                if not link or not link["active"] or not link["clientid"] or not link["clientsecret"]:
                    conn.rollback()
                    return None
                out = pull(conn, link)
                run(conn, "UPDATE brokerlinks SET lastpullon = :now, lastpullresult = :r WHERE recordid = :l",
                    now=utcnow(), r=pull_summary(out)[:255], l=linkid)
                # Committed through saved(), so a driver is told of a change only once it is written.
                saved(conn)
                return out
            except BaseException:
                conn.rollback()
                conn.info.pop("after_commit", None)
                raise
    except Exception as e:  # noqa: BLE001 - recorded on the line, never lost
        said = e.detail if isinstance(e, HTTPException) else f"{type(e).__name__}: {e}"
        logger.warning("MTM pull for %s failed: %s", linkid, type(e).__name__)
        with tx() as conn:
            run(conn, "UPDATE brokerlinks SET lastpullon = :now, lastpullresult = :r WHERE recordid = :l",
                now=utcnow(), r=f"Failed: {said}"[:255], l=linkid)
        return {"failed": str(said)}


def pull_all() -> list[tuple[str, dict | None]]:
    """Every active, credentialed MTM line on an active state line. Run nightly."""
    from app.db import tx
    with tx() as conn:
        lines = rows(conn, """
            SELECT l.recordid, a.name, c.state FROM brokerlinks l
            JOIN companycontracts c ON c.recordid = l.contractid
            JOIN accounts a ON a.recordid = l.accountid
            WHERE l.active = 1 AND l.clientid IS NOT NULL AND l.clientsecret IS NOT NULL AND c.status = 'active'
            ORDER BY a.name, c.state
        """)
    return [(f"{x['name']} {x['state']}", pull_link(x["recordid"])) for x in lines]
