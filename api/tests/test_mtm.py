###################################################################################################
# MTM Link: a company's own credentials on its MTM state line, and the trips MTM posts arriving
# as bookings - assigned, updated, cancelled, taken away - with resent and older posts ignored.
###################################################################################################
import base64
import copy
import hashlib
import hmac
import json

import pytest
from sqlalchemy import text

# MTM's own example post (RSD API Workflow), with the member's details made up.
EXAMPLE = {
    "eventTypeId": 10, "organizationCode": None, "providerTripId": "Z0VUU1M8M0A",
    "eventData": {
        "additionalPassengerCount": 0, "ageOnDayOfTrip": 22, "appointmentTime": "2030-07-13T10:00:00",
        "driverPickNotes": "77107500 Z0VUU1M8M0A", "driverDropNotes": "", "dropAddress1": "3300 SW Williston Rd",
        "dropAddress2": "", "dropCity": "Gainesville", "dropState": "FL", "dropZip": "32608",
        "isWheelChair": False, "isWillCall": False, "levelOfService": "Curb to Curb",
        "medicalNumber": "123456789", "memberFirstName": "Harry", "memberLastName": "Testmember",
        "memberPhoneNumber": "3525550100", "mfTripId": 77107500, "modeOfTransportation": "Cab",
        "pickAddress1": "2901 Beachwood Blvd", "pickAddress2": "", "pickCity": "Jacksonville",
        "pickState": "FL", "pickZip": "32246", "pickLatitude": 30.292934, "pickLongitude": -81.514221,
        "dropLatitude": 29.6063706, "dropLongitude": -82.3700225, "providerTripId": "Z0VUU1M8M0A",
        "requestedPickTime": None, "requiresAttendant": False, "timeZone": "Eastern Daylight Time",
        "tripCost": 94.72, "tripMiles": 84.72, "tripStatusId": 1, "tripType": "T", "vehicleType": "Cab",
        "dateOfBirth": "2000-01-01T00:00:00", "tripDate": "2030-07-13T00:00:00",
        "lastEdited": "2030-07-01T09:00:00",
    },
}


def login(client, email, password):
    tok = client.post("/api/auth/login", json={"email": email, "password": password}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(scope="module")
def m(client, db):
    from app.cli import create_account
    create_account("Mtm Link Transport", "owner@mtmlink.test", "Owner M", "FL", "America/New_York",
                   "correct horse battery")
    h = login(client, "owner@mtmlink.test", "correct horse battery")
    with db.connect() as conn:
        payer = conn.execute(text("SELECT recordid FROM payers WHERE code = 'MTM' AND accountid IS NULL")).scalar()
    line = client.post("/api/company/operating-profile/contracts", headers=h, json={"payerid": payer, "state": "FL"})
    assert line.status_code == 200, line.text
    lines = client.get("/api/company/payers", headers=h).json()["lines"]
    contractid = next(x["recordid"] for x in lines if x["payerid"] == payer)
    acct = client.get("/api/auth/me", headers=h).json()["accountid"]
    return {"h": h, "line": contractid, "db": db, "acct": acct}


def post(client, link, event, secret=None):
    body = json.dumps(event).encode()
    sig = base64.b64encode(hmac.new((secret or link["webhooksecret"]).encode(), body, hashlib.sha256).digest()).decode()
    path = link["webhookurl"].split("/api/", 1)[1]
    return client.post(f"/api/{path}", content=body, headers={"X-MTM-Signature": sig,
                                                              "Content-Type": "application/json"})


def trip(m):
    with m["db"].connect() as conn:
        return conn.execute(text("""
            SELECT t.recordid, t.passenger, t.brokerstate, t.billedamount, t.cancelledon, t.cancelreason,
                   l.pickupat, l.appointmentat, l.pickupplace
            FROM trips t JOIN triplegs l ON l.tripid = t.recordid
            WHERE t.brokertripno = 'Z0VUU1M8M0A' AND t.deleted IS NULL
        """)).mappings().all()


def test_mtm_link_books_updates_and_cancels(client, m, monkeypatch):
    from app import wheremap
    monkeypatch.setattr(wheremap, "place", lambda address: None)
    h = m["h"]
    path = f"/api/company/payers/lines/{m['line']}/mtm"
    blank = client.get(path, headers=h).json()
    assert blank["connected"] is False
    # A Client ID is needed.
    assert client.put(path, headers=h, json={"clientid": " "}).status_code == 400
    mine = client.put(path, headers=h, json={"clientid": "TripProofTest", "clientsecret": "s3cret",
                                             "scope": "provider"}).json()
    # The company sees only its own credentials: never the secret, never the webhook.
    assert mine["connected"] and mine["hassecret"] and "webhookurl" not in mine
    assert "s3cret" not in json.dumps(mine)
    # The webhook is the admin's.
    from app.routers import mtmlink
    with m["db"].connect() as conn:
        link = next(x for x in mtmlink.for_admin(conn, m["acct"]) if x["contractid"] == m["line"])
        stored = conn.execute(text("SELECT clientsecret, hooksecret FROM brokerlinks WHERE contractid = :c"),
                              {"c": m["line"]}).one()
    assert link["credentials"] and "/api/brokers/mtm/" in link["webhookurl"]
    assert "s3cret" not in stored[0] and link["webhooksecret"] not in stored[1]

    # A broker checking the address gets a plain yes; nothing is booked by it.
    assert client.get(f"/api/{link['webhookurl'].split('/api/', 1)[1]}").json() == {"ok": True}
    # Unsigned or wrongly signed posts are refused.
    assert post(client, link, EXAMPLE, secret="wrong").status_code == 401

    # Assigned: booked as an accepted MTM trip, at MTM's price, collected before the appointment.
    assert post(client, link, EXAMPLE).status_code == 200
    got = trip(m)
    assert len(got) == 1
    t = got[0]
    assert t["passenger"] == "HARRY TESTMEMBER" and t["brokerstate"] == "accepted"
    assert float(t["billedamount"]) == 94.72
    assert str(t["appointmentat"]) == "2030-07-13 10:00:00" and t["pickupat"] < t["appointmentat"]
    assert t["pickupplace"].startswith("2901 BEACHWOOD BLVD, JACKSONVILLE, FL 32246")
    # The member's details are sealed in the stored event.
    with m["db"].connect() as conn:
        assert "Testmember" not in conn.execute(text("SELECT payload FROM brokerevents LIMIT 1")).scalar()

    # The same post again books nothing twice.
    post(client, link, EXAMPLE)
    assert len(trip(m)) == 1

    # Updated: the new appointment time lands on the trip.
    upd = copy.deepcopy(EXAMPLE)
    upd["eventTypeId"] = 13
    upd["eventData"].update(appointmentTime="2030-07-13T11:30:00", lastEdited="2030-07-02T09:00:00")
    # Signed with the line's own Client Secret, as MTM's sandbox signs: accepted the same.
    assert post(client, link, upd, secret="s3cret").status_code == 200
    assert str(trip(m)[0]["appointmentat"]) == "2030-07-13 11:30:00"
    # An older version arriving late changes nothing.
    post(client, link, {**EXAMPLE, "eventTypeId": 13})
    assert str(trip(m)[0]["appointmentat"]) == "2030-07-13 11:30:00"

    # A post that meets the office saving the same trip is worked again, once.
    from sqlalchemy.exc import OperationalError
    from app import mtm
    real, clashes = mtm.apply, []
    def clash(conn, link, event):
        if not clashes:
            clashes.append(1)
            raise OperationalError("UPDATE trips", {}, Exception(1020, "Record has changed since last read"))
        return real(conn, link, event)
    monkeypatch.setattr(mtm, "apply", clash)
    monkeypatch.setattr("time.sleep", lambda s: None)
    again = copy.deepcopy(upd)
    again["eventData"].update(appointmentTime="2030-07-13T12:00:00", lastEdited="2030-07-02T10:00:00")
    assert post(client, link, again).status_code == 200
    assert clashes and str(trip(m)[0]["appointmentat"]) == "2030-07-13 12:00:00"
    monkeypatch.setattr(mtm, "apply", real)

    # A status other than Valid is a cancellation, by the broker.
    gone = copy.deepcopy(upd)
    gone["eventTypeId"] = 12
    gone["eventData"].update(tripStatusId=4, tripStatus="Cancelled", lastEdited="2030-07-03T09:00:00")
    post(client, link, gone)
    t = trip(m)[0]
    assert t["cancelledon"] is not None and t["cancelreason"] == "broker"

    with m["db"].connect() as conn:
        shown = next(x for x in mtmlink.for_admin(conn, m["acct"]) if x["contractid"] == m["line"])
    assert sorted(e["outcome"] for e in shown["events"]) == ["booked", "cancelled", "stale", "unsigned", "updated", "updated", "updated"]
    assert shown["lasteventon"] is not None

    # A second address the webhook also answers at, while a broker moves from an old one.
    key = shown["webhookurl"].rsplit("/", 1)[-1]
    with m["db"].begin() as conn:
        conn.execute(text("UPDATE brokerlinks SET hookalias = 'oldaddress' WHERE hookkey = :k"), {"k": key})
    assert client.get("/api/brokers/mtm/oldaddress").status_code == 200
    assert client.post("/api/brokers/mtm/oldaddress", content=b"{}").status_code == 401


def test_mtm_link_only_on_an_mtm_line(client, m):
    h = m["h"]
    own = client.post("/api/company/payers", json={"name": "NOT MTM BROKER", "category": "broker"}, headers=h).json()["recordid"]
    client.post("/api/company/operating-profile/contracts", headers=h, json={"payerid": own, "state": "FL"})
    line = next(x["recordid"] for x in client.get("/api/company/payers", headers=h).json()["lines"] if x["payerid"] == own)
    assert client.get(f"/api/company/payers/lines/{line}/mtm", headers=h).status_code == 400
    # An unknown webhook key is simply not there.
    assert client.post("/api/brokers/mtm/nosuchkey", content=b"{}").status_code == 404
    assert client.get("/api/brokers/mtm/nosuchkey").status_code == 404


def test_broker_api_tab_and_company_connections(client, m):
    from app.cli import create_admin
    create_admin("mtm-root@tripproof.test", "Mtm Root", "admin password 123", "superadmin")
    staff = login(client, "mtm-root@tripproof.test", "admin password 123")
    with m["db"].connect() as conn:
        payer = conn.execute(text("SELECT recordid FROM payers WHERE code = 'MTM' AND accountid IS NULL")).scalar()
    tab = client.get(f"/api/admin/brokers/{payer}/api", headers=staff).json()
    assert tab["built"] and tab["environment"] == "uat" and tab["idpurl"].startswith("https://idp.mtmlink-uatmain.net")
    assert any(c["customer"] == "Mtm Link Transport" for c in tab["connections"])
    # Only https, and only a broker with an API built.
    bad = client.put(f"/api/admin/brokers/{payer}/api", headers=staff,
                     json={"environment": "uat", "idpurl": "http://x", "apiurl": "https://y/", "offered": True})
    assert bad.status_code == 400
    got = client.put(f"/api/admin/brokers/{payer}/api", headers=staff,
                     json={"environment": "production", "idpurl": "https://idp.example.test/connect/token",
                           "apiurl": "https://api.example.test/", "offered": True}).json()
    assert got["environment"] == "production"
    from app import mtm
    with m["db"].connect() as conn:
        assert mtm.idp_url(conn) == "https://idp.example.test/connect/token"
    # A company cannot reach the admin's tab.
    assert client.get(f"/api/admin/brokers/{payer}/api", headers=m["h"]).status_code in (401, 403)

    # The company's own grid: its MTM line, while MTM is offered.
    rows_ = client.get("/api/company/broker-connections", headers=m["h"]).json()["connections"]
    assert any(r["contractid"] == m["line"] and r["code"] == "MTM" for r in rows_)
    assert [f["name"] for f in rows_[0]["fields"]] == ["clientid", "clientsecret", "scope"]
    client.put(f"/api/admin/brokers/{payer}/api", headers=staff,
               json={"environment": "uat", "idpurl": tab["idpurl"], "apiurl": tab["apiurl"], "offered": False})
    assert client.get("/api/company/broker-connections", headers=m["h"]).json()["connections"] == []
    client.put(f"/api/admin/brokers/{payer}/api", headers=staff,
               json={"environment": "uat", "idpurl": tab["idpurl"], "apiurl": tab["apiurl"], "offered": True})


def test_the_pull_books_what_mtm_lists_and_cancels_what_it_no_longer_does(client, m, monkeypatch):
    """The first fill and the nightly check: every trip MTM lists goes through the same steps as a
    post; one already as MTM has it is left alone; a future trip booked through the connection
    that MTM no longer lists is canceled - but only when every page was read."""
    from datetime import timedelta
    from app import mtm, wheremap
    from app.db import localnow
    monkeypatch.setattr(wheremap, "place", lambda address: None)
    monkeypatch.setattr(mtm, "token", lambda conn, link, timeout=15.0: "tok")
    path = f"/api/company/payers/lines/{m['line']}/mtm"
    client.put(path, headers=m["h"], json={"clientid": "TripProofTest", "clientsecret": "s3cret"})
    with m["db"].connect() as conn:
        linkid = conn.execute(text("SELECT recordid FROM brokerlinks WHERE contractid = :c"), {"c": m["line"]}).scalar()

    day = (localnow("America/New_York") + timedelta(days=5)).strftime("%Y-%m-%d")

    def listed(ptid, **over):
        t = copy.deepcopy(EXAMPLE["eventData"])
        t.update({"providerTripId": ptid, "tripDate": f"{day}T00:00:00", "appointmentTime": f"{day}T10:00:00",
                  "lastEdited": "2030-07-01T09:00:00", **over})
        return t

    pages = {}

    class Answer:
        status_code = 200

        def __init__(self, got):
            self.got = got

        def json(self):
            return self.got

    def search(url, params, headers, timeout):
        assert url.endswith("/provider/trip/v1/searchtrips") and headers["Authorization"] == "Bearer tok"
        # Asked a day at a time; trips with no date are listed on the usual day.
        want = params["startDate"][:10]
        assert params["endDate"][:10] == want
        return Answer([t for t in pages.get(params["pageNumber"], []) if (t.get("tripDate") or day)[:10] == want])

    monkeypatch.setattr(mtm.httpx, "get", search)

    def held(ptid):
        with m["db"].connect() as conn:
            return conn.execute(text("SELECT recordid, cancelledon, cancelreason FROM trips WHERE brokertripno = :n "
                                     "AND deleted IS NULL"), {"n": ptid}).mappings().all()

    # Two pages, the second sent again as a third: two trips booked, a turned-back one never booked,
    # and one MTM sent without any time recorded as failed while the rest go on.
    # Yesterday's trip, which MTM's search reaches, is not booked for a day already over.
    yesterday = (localnow("America/New_York") - timedelta(days=1)).strftime("%Y-%m-%d")
    pages.update({1: [listed("PULLA01"), listed("PULLX01", tripStatusId=11, tripStatus="TURN BACK"),
                      listed("PULLY01", tripDate=f"{yesterday}T00:00:00", appointmentTime=f"{yesterday}T10:00:00")],
                  2: [listed("PULLB01"), listed("PULLF01", appointmentTime=None, tripDate=None)],
                  3: [listed("PULLB01")]})
    out = mtm.pull_link(linkid)
    assert out["listed"] == 5 and out["complete"]
    assert out["counts"] == {"booked": 2, "notvalid": 1, "past": 1, "failed": 1}
    assert len(held("PULLA01")) == 1 and len(held("PULLB01")) == 1
    assert not held("PULLX01") and not held("PULLF01") and not held("PULLY01")
    with m["db"].connect() as conn:
        line = conn.execute(text("SELECT lastpullon, lastpullresult, lasteventon FROM brokerlinks WHERE recordid = :l"),
                            {"l": linkid}).mappings().one()
        failed = conn.execute(text("SELECT error FROM brokerevents WHERE linkid = :l AND providertripid = 'PULLF01'"),
                              {"l": linkid}).scalar()
    assert line["lastpullresult"] == "5 listed - 2 booked, 1 failed" and line["lastpullon"]
    assert "no appointment or pickup time" in failed

    # The same again: nothing changed, nothing recorded - but a trip still failing is, every time.
    assert mtm.pull_link(linkid)["counts"] == {"unchanged": 2, "notvalid": 1, "past": 1, "failed": 1}
    with m["db"].connect() as conn:
        before = conn.execute(text("SELECT COUNT(*) FROM brokerevents WHERE linkid = :l"), {"l": linkid}).scalar()

    # A search cut short cancels nothing, though B is not on the page it did read.
    monkeypatch.setattr(mtm, "MAX_PAGES", 1)
    out = mtm.pull_link(linkid)
    assert not out["complete"] and not held("PULLB01")[0]["cancelledon"]
    assert "search cut short" in mtm.pull_summary(out)
    monkeypatch.setattr(mtm, "MAX_PAGES", 50)

    # MTM no longer lists B: taken away, canceled by the broker. A is updated.
    pages.clear()
    pages[1] = [listed("PULLA01", appointmentTime=f"{day}T11:30:00", lastEdited="2030-07-02T09:00:00")]
    out = mtm.pull_link(linkid)
    assert out["counts"] == {"updated": 1, "notlisted": 1}
    b = held("PULLB01")[0]
    assert b["cancelledon"] is not None and b["cancelreason"] == "broker"
    assert not held("PULLA01")[0]["cancelledon"]
    with m["db"].connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM brokerevents WHERE linkid = :l"), {"l": linkid}).scalar() == before + 2

    # MTM refusing the search is recorded on the line, not lost.
    monkeypatch.setattr(mtm.httpx, "get", lambda *a, **k: type("A", (), {"status_code": 500})())
    assert "failed" in mtm.pull_link(linkid)
    with m["db"].connect() as conn:
        said = conn.execute(text("SELECT lastpullresult FROM brokerlinks WHERE recordid = :l"), {"l": linkid}).scalar()
    assert said == "Failed: MTM refused the trip search (500)."


def test_return_to_broker_turns_the_trip_back_to_mtm(client, m, monkeypatch):
    from app import mtm, wheremap
    from app.routers import mtmlink
    monkeypatch.setattr(wheremap, "place", lambda address: None)
    monkeypatch.setattr(mtm, "token", lambda conn, link, timeout=15.0: "tok")
    h = m["h"]
    client.put(f"/api/company/payers/lines/{m['line']}/mtm", headers=h, json={"clientid": "TripProofTest", "clientsecret": "s3cret"})
    with m["db"].connect() as conn:
        link = next(x for x in mtmlink.for_admin(conn, m["acct"]) if x["contractid"] == m["line"])
    ids = {}
    for ptid in ("RETURNME0A", "REFUSED00A", "CANCELME0A"):
        ev = copy.deepcopy(EXAMPLE)
        ev["providerTripId"] = ev["eventData"]["providerTripId"] = ptid
        assert post(client, link, ev).status_code == 200
        with m["db"].connect() as conn:
            ids[ptid] = conn.execute(text("SELECT recordid FROM trips WHERE brokertripno = :p"), {"p": ptid}).scalar()

    sent = []

    def turnback(url, json=None, headers=None, timeout=None):
        sent.append((url, json))
        ok = json["providerTripId"] != "REFUSED00A"
        body = [] if ok else "Trip cannot be turned back"
        return type("R", (), {"status_code": 200 if ok else 400, "json": lambda self: body})()
    monkeypatch.setattr(mtm.httpx, "post", turnback)

    # MTM takes it: sent with MTM's own reason, and the return is confirmed at once.
    got = client.post(f"/api/trips/{ids['RETURNME0A']}/return", headers=h, json={"reason": "vehicleunavailable", "note": "BROKE DOWN"})
    assert got.status_code == 200 and got.json()["state"] == "returned"
    assert sent[-1][0].endswith("/provider/trip/v1/turnback")
    assert sent[-1][1] == {"providerTripId": "RETURNME0A", "turnbackReason": "Vehicle Issue"}
    with m["db"].connect() as conn:
        x = conn.execute(text("SELECT t.brokerstate, r.sentby, r.acknowledgedon IS NOT NULL FROM trips t "
                              "JOIN triprejections r ON r.tripid = t.recordid WHERE t.recordid = :t"), {"t": ids["RETURNME0A"]}).one()
    assert tuple(x) == ("returned", "api", 1)

    # MTM refuses: nothing is saved, and the office is told why.
    no = client.post(f"/api/trips/{ids['REFUSED00A']}/return", headers=h, json={"reason": "drivershortage"})
    assert no.status_code == 502 and "Trip cannot be turned back" in no.text
    with m["db"].connect() as conn:
        assert conn.execute(text("SELECT brokerstate FROM trips WHERE recordid = :t"), {"t": ids["REFUSED00A"]}).scalar() == "accepted"
        assert not conn.execute(text("SELECT COUNT(*) FROM triprejections WHERE tripid = :t"), {"t": ids["REFUSED00A"]}).scalar()

    # The member canceled before anyone was en route: MTM is told, then it is canceled here.
    got = client.post(f"/api/trips/{ids['CANCELME0A']}/cancel", headers=h, json={"reason": "passenger"})
    assert got.status_code == 200, got.text
    assert sent[-1][0].endswith("/provider/trip/v1/membercancel") and sent[-1][1] == {"providerTripId": "CANCELME0A"}
    # A trip we cannot cover goes back to MTM, not into a cancellation MTM never hears of.
    with m["db"].begin() as conn:
        conn.execute(text("UPDATE trips SET cancelledon = NULL, cancelreason = NULL WHERE recordid = :t"), {"t": ids["CANCELME0A"]})
    assert client.post(f"/api/trips/{ids['CANCELME0A']}/cancel", headers=h, json={"reason": "cannotcover"}).status_code == 409


def test_each_step_on_an_mtm_trip_goes_to_mtm_and_waits_out_an_outage(client, m, monkeypatch):
    """The steps sent to MTM by hand in the sandbox, now sent by TripProof: driver and vehicle then
    Start Trip when the driver sets off, Pick Arrive, Pick Perform, Drop Arrive and Drop Perform with
    the member's signature, pings while under way, and a no-show the office records. MTM being
    down loses nothing; a step MTM refuses is recorded with its reason. MTM's own No-Show By Member
    is a no-show here, not a cancellation."""
    import httpx
    import uuid
    from datetime import timedelta
    from app import mtm, mtmsend, wheremap
    from app.db import utcnow
    from app.routers import mtmlink
    monkeypatch.setattr(wheremap, "place", lambda address: None)
    monkeypatch.setattr(mtm, "token", lambda conn, link, timeout=15.0: "tok")
    h = m["h"]
    client.put(f"/api/company/payers/lines/{m['line']}/mtm", headers=h, json={"clientid": "TripProofTest", "clientsecret": "s3cret"})
    with m["db"].connect() as conn:
        link = next(x for x in mtmlink.for_admin(conn, m["acct"]) if x["contractid"] == m["line"])
    ids, legs = {}, {}
    for ptid in ("DRIVEME00A", "NOSHOW000A", "MTMNOSHOWA"):
        ev = copy.deepcopy(EXAMPLE)
        ev["providerTripId"] = ev["eventData"]["providerTripId"] = ptid
        assert post(client, link, ev).status_code == 200
        with m["db"].connect() as conn:
            ids[ptid], legs[ptid] = conn.execute(text("SELECT t.recordid, l.recordid FROM trips t JOIN triplegs l "
                                                      "ON l.tripid = t.recordid WHERE t.brokertripno = :p"), {"p": ptid}).one()
    acct = m["acct"]
    vid, did = str(uuid.uuid4()), str(uuid.uuid4())
    with m["db"].begin() as conn:
        conn.execute(text("INSERT INTO vehicles (recordid, accountid, externalid, vin) VALUES (:id, :a, 'MTM VAN', '1FTBR3X89PKA20419')"),
                     {"id": vid, "a": acct})
        conn.execute(text("INSERT INTO drivers (recordid, accountid, drivernumber, firstname, lastname, status, licensenumber) "
                          "VALUES (:id, :a, 9901, 'MTM', 'DRIVER', 'pending', 'A43351250')"), {"id": did, "a": acct})
        for x in legs.values():
            conn.execute(text("UPDATE triplegs SET driverid = :d, vehicleid = :v WHERE recordid = :l"), {"d": did, "v": vid, "l": x})

    calls, down = [], {"on": True}

    def answer(code, body):
        return type("R", (), {"status_code": code, "json": lambda self: body, "text": json.dumps(body)})()

    def send(method):
        def go(url, json=None, headers=None, timeout=None):
            if down["on"]:
                raise httpx.ConnectError("down")
            calls.append((method, url.rsplit("/provider/trip/", 1)[1], json))
            if json.get("status") == mtmsend.NO_SHOW and json["tripInfo"][0]["tripId"] == "MTMNOSHOWA":
                return answer(400, [{"code": 1, "message": "Trip is not en route"}])
            return answer(200, [])
        return go
    monkeypatch.setattr(mtmsend.httpx, "put", send("PUT"))
    monkeypatch.setattr(mtmsend.httpx, "post", send("POST"))

    def sent(conn, ptid):
        return conn.execute(text("SELECT kind, status, senton IS NOT NULL, givenupon IS NOT NULL, error FROM brokersends "
                                 "WHERE providertripid = :p ORDER BY seq"), {"p": ptid}).all()

    # The driver sets off, arrives, collects, and drops off with a signature, as the app does.
    leg = legs["DRIVEME00A"]
    now = utcnow()
    with m["db"].begin() as conn:
        mtmsend.step(conn, acct, leg, "enroute", now, 27.27, -81.36)
        conn.execute(text("UPDATE triplegs SET executionstate = 'enroute' WHERE recordid = :l"), {"l": leg})
        # A position straight after Start Trip is not news: MTM is sent one at most every 30 seconds.
        mtmsend.ping(conn, acct, did, now, 27.28, -81.36, speed=35)
        mtmsend.step(conn, acct, leg, "arrived", now, 27.30, -81.36)
        mtmsend.step(conn, acct, leg, "onboard", now, 27.30, -81.36)
        mtmsend.step(conn, acct, leg, "completed", now, 28.11, -81.62, "data:image/png;base64,SIGNED")

    # MTM is down: nothing goes, nothing is lost, and the trip's steps keep their order.
    assert mtmsend.deliver() == 0
    with m["db"].connect() as conn:
        held = sent(conn, "DRIVEME00A")
    assert [(k, s) for k, s, *_ in held] == [("details", None), ("gps", 2), ("gps", 3), ("gps", 4), ("gps", 6), ("gps", 7)]
    assert not any(x[2] for x in held) and "could not be reached" in held[0][4]

    # MTM is back: everything goes on the next round, in order.
    down["on"] = False
    with m["db"].begin() as conn:
        conn.execute(text("UPDATE brokersends SET nextattempt = :t"), {"t": utcnow() - timedelta(seconds=1)})
    mtmsend.deliver()
    mine = [c for c in calls if (c[2].get("providerTripId") or c[2]["tripInfo"][0]["tripId"]) == "DRIVEME00A"]
    assert [c[1] for c in mine] == ["v1/updatetripdetails"] + ["v2.0/gps"] * 5
    assert mine[0][2]["vehicleId"] == "1FTBR3X89PKA20419" and mine[0][2]["driverId"] == "A43351250"
    assert [c[2]["status"] for c in mine[1:]] == [2, 3, 4, 6, 7]

    # Under way, half a minute on: where the vehicle is goes to MTM. A ping MTM cannot take is not retried.
    with m["db"].begin() as conn:
        conn.execute(text("UPDATE brokersends SET queuedon = :t WHERE providertripid = 'DRIVEME00A'"),
                     {"t": utcnow() - timedelta(minutes=1)})
        conn.execute(text("UPDATE triplegs SET executionstate = 'onboard' WHERE recordid = :l"), {"l": leg})
        mtmsend.ping(conn, acct, did, utcnow(), 27.9, -81.5, speed=55)
    mtmsend.deliver()
    assert calls[-1][2]["status"] == 1 and calls[-1][2]["speed"] == 55.0 and calls[-1][2]["lat"] == 27.9
    drop = mine[-1][2]
    assert drop["status"] == 7 and drop["riderSignature"] == "SIGNED" and drop["vin"] == "1FTBR3X89PKA20419"
    assert drop["driverLicenseNumber"] == "A43351250" and drop["tripInfo"][0]["tripId"] == "DRIVEME00A"

    # The office records a no-show: MTM is told (status 9).
    got = client.post(f"/api/legs/{legs['NOSHOW000A']}/outcome", headers=h, json={"outcome": "noshow"})
    assert got.status_code == 200, got.text
    mtmsend.deliver()
    assert calls[-1][2]["status"] == 9 and calls[-1][2]["tripInfo"][0]["tripId"] == "NOSHOW000A"

    # A no-show MTM refuses is recorded with MTM's reason and not repeated.
    client.post(f"/api/legs/{legs['MTMNOSHOWA']}/outcome", headers=h, json={"outcome": "noshow"})
    mtmsend.deliver()
    with m["db"].connect() as conn:
        refused = sent(conn, "MTMNOSHOWA")[-1]
    assert refused[3] and "Trip is not en route" in refused[4]
    with m["db"].connect() as conn:
        shown = next(x for x in mtmlink.for_admin(conn, m["acct"]) if x["contractid"] == m["line"])
    assert any(x["what"] == "Member No-Show" and x["givenupon"] for x in shown["sends"])

    # MTM's own No-Show By Member: a no-show on the trip, not a cancellation.
    with m["db"].begin() as conn:
        conn.execute(text("UPDATE triplegs SET outcomestate = NULL WHERE recordid = :l"), {"l": legs["MTMNOSHOWA"]})
    ev = copy.deepcopy(EXAMPLE)
    ev["eventTypeId"] = 12
    ev["providerTripId"] = ev["eventData"]["providerTripId"] = "MTMNOSHOWA"
    ev["eventData"].update(tripStatusId=7, tripStatus="NO-SHOW BY MEMBER", lastEdited="2030-07-05T09:00:00")
    assert post(client, link, ev).status_code == 200
    with m["db"].connect() as conn:
        x = conn.execute(text("SELECT t.cancelledon, l.outcomestate FROM trips t JOIN triplegs l ON l.tripid = t.recordid "
                              "WHERE t.recordid = :t"), {"t": ids["MTMNOSHOWA"]}).one()
    assert x[0] is None and x[1] == "noshow"

    # A trip that did not come through MTM Link sends nothing.
    with m["db"].begin() as conn:
        before = conn.execute(text("SELECT COUNT(*) FROM brokersends")).scalar()
        mtmsend.step(conn, acct, str(uuid.uuid4()), "enroute", utcnow())
        assert conn.execute(text("SELECT COUNT(*) FROM brokersends")).scalar() == before
