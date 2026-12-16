###################################################################################################
# The demo company: Gulf Coast Care Rides, a made-up Tampa NEMT operator, built through the app's
# own endpoints so every screen shows what a real company's would. Reset Demo (in the demo's own
# top bar) wipes it and builds it again, with today's trips on today.
#
#   python -m app.demo create --email owner@example.com --password "..."   once, on a server
#   python -m app.demo rebuild <accountid>                                  what Reset Demo runs
#
# Nothing leaves the demo: accounts.demo stops its texts and screening orders, and every person
# and payer in it has an example.com address, which mail is never sent to. Every name, phone
# number, licence, VIN and member is made up; the hospitals are real places to drive to.
###################################################################################################
import os

if __name__ == "__main__":
    # The rebuild talks to the app in-process: none of its loops, and nothing sent from here.
    os.environ.update(SMTP_HOST="", TWILIO_ACCOUNT_SID="", BANDWIDTH_CLIENT_ID="", FCM_CREDENTIALS="",
                      BROKER_JOBS="false", ONCALL_TEXTS="false", PAY_SIMULATOR="false")

import argparse
import base64
import io
import logging
import math
import random
import shutil
import sys
import traceback
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, text

from app.config import settings
from app.db import engine, newid, row, rows, run, tx, utcnow

log = logging.getLogger("tripproof.demo")

NAME = "Gulf Coast Care Rides"
ZONE = "America/New_York"
SEED = 20261215

COMPANY = {"name": NAME, "address1": "3401 W Kennedy Blvd", "city": "Tampa", "county": "Hillsborough",
           "state": "FL", "zip": "33609", "phone": "8135550140", "email": "office@gulfcoastcare.example.com",
           "supportemail": "dispatch@gulfcoastcare.example.com", "billingemail": "billing@gulfcoastcare.example.com",
           "ein": "59-0000140", "npi": "1999000140", "medicaidid": "9990140",
           "hours": {"0": {"open": "06:00", "close": "18:00"}, "1": {"open": "06:00", "close": "18:00"},
                     "2": {"open": "06:00", "close": "18:00"}, "3": {"open": "06:00", "close": "18:00"},
                     "4": {"open": "06:00", "close": "18:00"}, "5": {"open": "07:00", "close": "15:00"}, "6": None}}

# first, last, dob, hired, phone suffix, the van they usually drive, gaps
DRIVERS = [
    ("LUIS", "ORTEGA", "1984-03-11", 900, "0101", "V-101", {}),
    ("TANYA", "BROOKS", "1990-07-22", 640, "0102", "V-102", {"CPR": 12}),          # CPR runs out in 12 days
    ("MARCUS", "HALE", "1979-11-02", 1200, "0103", "V-103", {}),
    ("PRIYA", "NAIR", "1993-01-30", 300, "0104", "V-104", {}),
    ("DEVON", "CARTER", "1988-05-14", 480, "0105", "V-105", {}),
    ("ROSA", "MENDEZ", "1986-09-08", 760, "0106", "V-106", {"FIRST_AID": 20}),     # first aid runs out in 20 days
    ("JAMAL", "WRIGHT", "1995-12-19", 150, "0107", None, {}),
]
DISPATCH_LOGIN = "demo.dispatch@example.com"
DRIVER_LOGIN = "demo.driver@example.com"
# The logins Google Play and Apple review the driver app with. Their password is set once on the
# server and carried across every reset; it is never written here.
STORE_LOGINS = {"MARCUS HALE": "googleplay@tripproofonline.test", "PRIYA NAIR": "appleplay@tripproofonline.test"}
APPLICANT = ("KEVIN", "LAMBERT", "1997-04-03", "0108")

# unit, year, make, model, seats, lift, VIN
VEHICLES = [
    ("V-101", 2023, "FORD", "TRANSIT 350", 12, True, "1FBAX2C80PKA10101"),
    ("V-102", 2022, "FORD", "TRANSIT 350", 12, True, "1FBAX2C82NKA10102"),
    ("V-103", 2021, "DODGE", "GRAND CARAVAN", 6, False, "2C4RDGBG1MR510103"),
    ("V-104", 2023, "TOYOTA", "SIENNA", 7, False, "5TDKRKEC4PS510104"),
    ("V-105", 2022, "CHRYSLER", "VOYAGER", 7, False, "2C4RC1CG6NR510105"),
    ("V-106", 2020, "FORD", "TRANSIT 150", 10, True, "1FTBR1Y86LKA10106"),
]

# Where passengers are taken: real Tampa Bay hospitals and clinics.
PLACES = [
    ("TAMPA GENERAL HOSPITAL", "1 Tampa General Cir", "Tampa", "33606", "8138447000", True),
    ("ST. JOSEPH'S HOSPITAL", "3001 W Dr Martin Luther King Jr Blvd", "Tampa", "33607", "8138704000", True),
    ("MOFFITT CANCER CENTER", "12902 USF Magnolia Dr", "Tampa", "33612", "8137451000", True),
    ("JAMES A. HALEY VA HOSPITAL", "13000 Bruce B Downs Blvd", "Tampa", "33612", "8139722000", False),
    ("ADVENTHEALTH TAMPA", "3100 E Fletcher Ave", "Tampa", "33613", "8139713000", False),
    ("HCA FLORIDA MEMORIAL HOSPITAL", "2901 W Swann Ave", "Tampa", "33609", "8138734000", False),
    ("HCA FLORIDA BRANDON HOSPITAL", "119 Oakfield Dr", "Brandon", "33511", "8136815551", False),
    ("ST. JOSEPH'S HOSPITAL-NORTH", "4211 Van Dyke Rd", "Lutz", "33558", "8134432000", False),
]

# Passengers: made-up people at made-up house numbers on real Tampa streets.
PASSENGERS = [
    ("ALEX RIVERA", "1956-02-14", "4512 N Armenia Ave", "Tampa", "33603", "MTM"),
    ("BETH CARTER", "1949-08-30", "2210 W Columbus Dr", "Tampa", "33607", "MTM"),
    ("CHEN WU", "1961-05-05", "8810 N 56th St", "Tampa", "33617", "MODIVCARE"),
    ("DANA ELLIS", "1972-11-19", "1407 E Fowler Ave", "Tampa", "33612", "MTM"),
    ("EVAN MOSS", "1958-03-03", "6302 N Florida Ave", "Tampa", "33604", "MODIVCARE"),
    ("FAYE GRANT", "1944-12-24", "3815 W Bay to Bay Blvd", "Tampa", "33629", "PRIVATE"),
    ("GLORIA HUNT", "1953-07-07", "10910 N Nebraska Ave", "Tampa", "33612", "MTM"),
    ("HAROLD JENKINS", "1947-01-21", "5420 E Busch Blvd", "Tampa", "33617", "MODIVCARE"),
    ("IRENE CASTILLO", "1966-09-12", "2802 W Hillsborough Ave", "Tampa", "33614", "MTM"),
    ("JOSEPH PRICE", "1951-04-28", "7404 N Dale Mabry Hwy", "Tampa", "33614", "MODIVCARE"),
    ("KAREN OSBORNE", "1969-10-02", "1104 S MacDill Ave", "Tampa", "33629", "PRIVATE"),
    ("LEON FRANKLIN", "1959-06-16", "3602 E Hillsborough Ave", "Tampa", "33610", "MTM"),
    ("MARIA DELGADO", "1974-02-09", "9601 N 30th St", "Tampa", "33612", "MTM"),
    ("NORMAN BELL", "1945-08-01", "402 E Bloomingdale Ave", "Brandon", "33511", "MODIVCARE"),
    ("OLIVIA REED", "1963-03-25", "16102 N Dale Mabry Hwy", "Tampa", "33618", "MTM"),
    ("PAUL WHITAKER", "1955-11-11", "2503 W Waters Ave", "Tampa", "33614", "PRIVATE"),
]
WHEELCHAIR = {"BETH CARTER", "HAROLD JENKINS", "NORMAN BELL", "FAYE GRANT"}


def pdf(title: str) -> bytes:
    """A one-page PDF saying what it stands for: distinct bytes for every document."""
    words = f"{NAME} - DEMO DOCUMENT - {title}".replace("(", "[").replace(")", "]")
    stream = f"BT /F1 14 Tf 60 740 Td ({words}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + o + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for o in offsets:
        out.write(f"{o:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def signature(name: str) -> str:
    """A passenger's signature as the driver app captures it: a PNG data URL of a scrawl."""
    from PIL import Image, ImageDraw
    rnd = random.Random(name)
    im = Image.new("RGB", (360, 120), "white")
    d = ImageDraw.Draw(im)
    x, y, pts = 20, 70, []
    for _ in range(14):
        x += rnd.randint(12, 26)
        y = max(25, min(100, y + rnd.randint(-28, 28)))
        pts.append((x, y))
    d.line([(20, 70)] + pts, fill="black", width=3, joint="curve")
    d.line([(pts[2][0], 95), (pts[-1][0], 90)], fill="black", width=2)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------------------------------------
# Wiping: everything the demo company holds, except the company and its logins.
# ---------------------------------------------------------------------------------------------

def wipe(accountid: str) -> None:
    with engine.connect() as conn:
        held = row(conn, "SELECT demo FROM accounts WHERE recordid = :a", a=accountid)
        if not held or not held["demo"]:
            raise SystemExit("Not the demo company: nothing wiped.")
        tables = [r["t"] for r in rows(conn, """
            SELECT c.table_name AS t FROM information_schema.columns c
            JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
            WHERE c.table_schema = DATABASE() AND c.column_name = 'accountid' AND t.table_type = 'BASE TABLE'
              AND c.table_name NOT IN ('accounts', 'users')
              -- Append-only by trigger (the activity log): kept, as it would be anywhere.
              AND c.table_name NOT IN (SELECT event_object_table FROM information_schema.triggers
                                       WHERE trigger_schema = DATABASE() AND event_manipulation = 'DELETE')""")]
        run(conn, "SET FOREIGN_KEY_CHECKS = 0")
        # Rows that belong to the company's rows but carry no account of their own.
        run(conn, "DELETE FROM annualreviewmvrs WHERE reviewid IN (SELECT recordid FROM annualreviews WHERE accountid = :a)", a=accountid)
        run(conn, "DELETE FROM auditpackettrips WHERE packetid IN (SELECT recordid FROM auditpackets WHERE accountid = :a)", a=accountid)
        run(conn, """DELETE FROM signatureidentities WHERE recordid IN (
                         SELECT identityid FROM signatureidentitysigners WHERE accountid = :a)
                       AND recordid NOT IN (SELECT identityid FROM signatureidentitysigners WHERE accountid <> :a)""", a=accountid)
        for t in tables:
            run(conn, f"DELETE FROM `{t}` WHERE accountid = :a", a=accountid)
        run(conn, "SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
    shutil.rmtree(Path(settings.storage_path) / accountid, ignore_errors=True)


# ---------------------------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------------------------

class Builder:
    def __init__(self, accountid: str):
        self.kept: dict = {}             # store-review login passwords, carried across a reset
        from fastapi.testclient import TestClient
        from app.main import app
        from app.security import issue_token
        self.acct = accountid
        self.c = TestClient(app, raise_server_exceptions=True)
        with engine.connect() as conn:
            owner = row(conn, "SELECT recordid FROM users WHERE accountid = :a AND role = 'owner' AND deleted IS NULL "
                              "ORDER BY added LIMIT 1", a=accountid)
        self.owner = owner["recordid"]
        self.h = {"Authorization": f"Bearer {issue_token(self.owner)}"}
        self.rnd = random.Random(SEED)
        self.today = datetime.now(ZoneInfo(ZONE)).date()
        self.drivers, self.vehicles, self.places, self.passengers = {}, {}, {}, {}
        self.dtokens = {}
        self.types = None

    # -- calls ------------------------------------------------------------------------------
    def call(self, method: str, path: str, ok=(200, 201, 204), **kw):
        r = self.c.request(method, "/api" + path, headers=kw.pop("headers", self.h), **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else None

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, json=body if body is not None else {}, **kw)

    def put(self, path, body, **kw):
        return self.call("PUT", path, json=body, **kw)

    def upload(self, path, data: dict, title: str, ok=(200, 201)):
        files = {"file": (f"{title.replace(' ', '_').lower()}.pdf", pdf(title), "application/pdf")}
        return self.call("POST", path, data={k: str(v) for k, v in data.items() if v is not None}, files=files, ok=ok)

    def ago(self, days: int) -> str:
        return str(self.today - timedelta(days=days))

    def ahead(self, days: int) -> str:
        return str(self.today + timedelta(days=days))

    def typeid(self, code: str) -> str:
        if self.types is None:
            with engine.connect() as conn:
                self.types = {r["code"]: r["recordid"] for r in rows(conn, "SELECT code, recordid FROM credentialtypes "
                                                                          "WHERE accountid IS NULL OR accountid = :a", a=self.acct)}
        return self.types[code]

    def credential(self, code, subjectid, issued, expires=None, title=None, **extra):
        data = {"credentialtypeid": self.typeid(code), "subjectid": subjectid, "issuedon": issued,
                "expireson": expires, **extra}
        return self.upload("/credentials", data, title or code.replace("_", " "))

    # -- the company -------------------------------------------------------------------------
    def company(self):
        self.put("/company", COMPANY)
        self.put("/company/operating-profile", {"operatingstates": ["FL"], "employmentmodel": "employee",
                                                "fdot1490": "notcovered", "compliancecontact": "DEMO OWNER"})
        for q in self.get("/company/questions")["questions"]:
            code = q["code"]
            answer = code in ("MEDICAID_TRIPS", "HIPAA_COVERED", "BILLS_DIRECT", "FL_AHCA_ENROLLED", "SAM_SCREENING",
                              "BUSINESS_ASSOCIATES", "FL_LOCAL_LICENSE")
            self.call("PUT", f"/company/questions/{code}", json={"answer": answer}, ok=(200, 400, 404, 409))
        for code in ("FL_1490", "US_PTASP"):
            self.call("PUT", f"/company/operating-profile/transit/{code}", json={"determination": "notcovered"}, ok=(200, 404))
        main = next(b for b in self.get("/company/bases")["bases"] if b["ismain"])
        self.put(f"/company/bases/{main['recordid']}", {"name": "TAMPA", "address1": COMPANY["address1"], "city": "Tampa", "state": "FL",
                                     "zip": "33609", "ismain": True, "states": ["FL"]})

    def payers(self):
        listed = self.get("/company/payers")
        shared = {p.get("code"): p["recordid"] for p in listed["payers"] if p.get("code")}
        self.mtm, self.modivcare = shared["MTM"], shared["MODIVCARE"]
        start = self.ago(180)

        def schedule(name, kind, base, mile, wc_base, wc_mile, noshow=None):
            rates = [{"ratetype": "base", "unit": "leg", "amount": base, "servicelevel": "ambulatory", "proceduracode": "A0120"},
                     {"ratetype": "mileage", "unit": "mile", "amount": mile, "servicelevel": "ambulatory", "rounding": "tenth"},
                     {"ratetype": "base", "unit": "leg", "amount": wc_base, "servicelevel": "wheelchair", "proceduracode": "A0130"},
                     {"ratetype": "mileage", "unit": "mile", "amount": wc_mile, "servicelevel": "wheelchair", "rounding": "tenth"},
                     {"ratetype": "waiting", "unit": "block15", "amount": 8, "includedunits": 2}]
            if noshow:
                rates.append({"ratetype": "noshow", "unit": "trip", "amount": noshow})
            return self.post("/company/rates", {"name": name, "payertype": kind, "effectivefrom": start, "rates": rates})["recordid"]

        mtm_s = schedule("MTM FLORIDA 2026", "broker", 22.50, 1.85, 38.00, 2.40, 12.00)
        mc_s = schedule("MODIVCARE FLORIDA 2026", "broker", 21.00, 1.75, 36.50, 2.25, 10.00)
        pp_s = schedule("PRIVATE PAY 2026", "private", 45.00, 2.75, 65.00, 3.25, 25.00)
        for payer, s in ((self.mtm, mtm_s), (self.modivcare, mc_s)):
            self.post("/company/operating-profile/contracts", {"payerid": payer, "state": "FL", "program": "medicaid",
                                                               "scheduleid": s, "services": ["ambulatory", "wheelchair"],
                                                               "effectivefrom": start, "reviewed": True})
        self.post("/company/operating-profile/contracts", {"payerid": None, "state": "FL", "program": "privatepay",
                                                           "scheduleid": pp_s, "services": ["ambulatory", "wheelchair"],
                                                           "effectivefrom": start, "reviewed": True})
        self.put("/company/payers/privatepay/schedule", {"scheduleid": pp_s})

    def where(self):
        for name, street, city, z, phone, critical in PLACES:
            r = self.post("/places", {"name": name, "address": street, "city": city, "state": "FL", "zip": z,
                                      "phone": phone, "critical": critical})
            self.places[name] = r
        for i, (name, dob, street, city, z, payer) in enumerate(PASSENGERS):
            body = {"name": name, "dob": dob, "address": street, "city": city, "state": "FL", "zip": z,
                    "phone": f"81355501{20 + i:02d}"}
            if payer == "PRIVATE":
                body["email"] = name.lower().replace(" ", ".") + "@example.com"
            self.passengers[name] = {**self.post("/passengers", body), "payer": payer}
        with engine.connect() as conn:
            for kind, held in (("places", self.places), ("passengers", self.passengers)):
                for v in held.values():
                    got = row(conn, f"SELECT lat, lng FROM {kind} WHERE recordid = :r", r=v["recordid"])
                    v["lat"], v["lng"] = (float(got["lat"]), float(got["lng"])) if got and got["lat"] else (27.95, -82.46)

    # -- the fleet ---------------------------------------------------------------------------
    def fleet(self):
        for unit, year, make, model, seats, lift, vin in VEHICLES:
            vid = self.post("/vehicles", {"externalid": unit, "vin": vin, "plate": f"GCR{unit[-3:]}", "make": make,
                                          "model": model, "modelyear": year, "seats": seats, "lift": lift,
                                          "odometer": 18000 + int(unit[-3:]) * 3100, "odometerasof": self.ago(3)})["recordid"]
            self.vehicles[unit] = vid
            self.credential("VEHICLE_REGISTRATION", vid, self.ago(200), self.ahead(165), number=f"GCR{unit[-3:]}")
            self.credential("VEHICLE_INSURANCE", vid, self.ago(150), self.ahead(215), number=f"POL-77{unit[-3:]}")
            self.credential("VEHICLE_INSPECTION", vid, self.ago(40), self.ahead(325))
            if lift:
                self.credential("LIFT_CERTIFICATION", vid, self.ago(90), self.ahead(275))
            self.call("POST", f"/vehicles/{vid}/maintenance", data={"performedon": self.ago(25), "kind": "scheduled",
                                                                   "summary": "OIL CHANGE AND TIRE ROTATION",
                                                                   "odometer": 17000 + int(unit[-3:]) * 3100})
        for code in ("AUTO_LIABILITY_COI", "GENERAL_LIABILITY_COI", "WORKERS_COMP_COI", "ABUSE_MOLESTATION_COVERAGE",
                     "MEDICAID_ENROLLMENT", "NPI_REGISTRATION", "SAM_REGISTRATION", "BUSINESS_LICENSE", "HIPAA_RISK_ANALYSIS"):
            try:
                self.credential(code, self.acct, self.ago(120), self.ahead(245))
            except (RuntimeError, KeyError) as e:
                log.warning("company %s: %s", code, e)

    # -- the people --------------------------------------------------------------------------
    def driver(self, first, last, dob, hiredays, phone, gaps):
        email = f"{first.lower()}.{last.lower()}@example.com"
        did = self.post("/drivers", {"firstname": first, "lastname": last, "dob": dob, "email": email,
                                     "phone": f"813555{phone}", "address1": f"{1000 + int(phone)} W Linebaugh Ave",
                                     "city": "Tampa", "state": "FL", "zip": "33612",
                                     "licensenumber": f"{last[0]}{dob[2:4]}0{phone}5512{dob[5:7]}", "licensestate": "FL",
                                     "licensesince": str(date.fromisoformat(dob) + timedelta(days=365 * 18)),
                                     "emergencyname": "DEMO CONTACT", "emergencyphone": "8135550199",
                                     "hiredon": self.ago(hiredays), "operation": "noncmv",
                                     "englishproficient": True})["recordid"]
        lic = self.post(f"/drivers/{did}/licenses", {"number": f"{last[0]}{dob[2:4]}0{phone}5512{dob[5:7]}", "state": "FL",
                                                     "classification": "E", "issued": self.ago(700),
                                                     "expires": self.ahead(1100), "active": True})["recordid"]
        for source in ("OIG_LEIE", "SAM_EXCLUSIONS"):
            self.call("POST", f"/drivers/{did}/exclusion-checks",
                      data={"source": source, "checkedon": self.ago(10), "namessearched": f"{first} {last}",
                            "result": "clear"})
        return did, lic, email

    def card(self, title: str) -> bytes:
        """A licence photo: a plain card saying what it is."""
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (640, 400), (226, 236, 240))
        d = ImageDraw.Draw(im)
        d.rectangle((12, 12, 627, 387), outline=(40, 90, 110), width=4)
        d.text((40, 40), "FLORIDA - DEMO LICENCE", fill=(20, 40, 60))
        d.text((40, 90), title, fill=(20, 40, 60))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()

    def documented(self, did: str, lic: str, name: str, hired: int, gaps: dict):
        """Everything a hired driver's file holds: the licence copy, the forms signed at hire, today's
        exclusion screening, the background screening and the training certificates."""
        files = {side: (f"{side}.png", self.card(f"{name} - {side.upper()}"), "image/png") for side in ("front", "back")}
        self.call("POST", f"/drivers/{did}/licenses/{lic}/copy", files=files)
        for code in ("I9", "W4", "PHI_CONFIDENTIALITY"):
            self.call("POST", f"/drivers/{did}/requirements/{code}/document", data={"effectiveon": self.ago(hired)},
                      files={"file": (f"{code.lower()}.pdf", pdf(f"{code} - {name}"), "application/pdf")}, ok=(200, 404, 409))
        for source in ("OIG_LEIE", "SAM_EXCLUSIONS"):
            self.call("POST", f"/drivers/{did}/exclusion-checks",
                      data={"source": source, "checkedon": str(self.today), "namessearched": name, "result": "clear"})
        start = min(hired, 700)
        for code, issued, lasts in (("FL_LEVEL1", start + 5, 1825), ("HIPAA_TRAINING", 60, 365),
                                    ("WHEELCHAIR_SECUREMENT", min(start, 300), 730), ("BLOODBORNE_PATHOGENS", 90, 365),
                                    ("PASSENGER_ASSISTANCE", min(start, 300), 730), ("DEFENSIVE_DRIVING", min(start, 400), 1095),
                                    ("CPR", 200, 730), ("FIRST_AID", 200, 730)):
            ends = self.ahead(gaps[code]) if code in gaps else self.ahead(lasts - issued)
            issued_on = str(date.fromisoformat(ends) - timedelta(days=lasts)) if code in gaps else self.ago(issued)
            more = ({"testedon": issued_on, "testedby": "GULF COAST TRAINING CENTER"} if code == "WHEELCHAIR_SECUREMENT"
                    else {"result": "eligible", "provenance": "ahca"} if code == "FL_LEVEL1" else {})
            self.credential(code, did, issued_on, ends, title=f"{code.replace('_', ' ')} - {name}",
                            issuer="GULF COAST TRAINING CENTER", **more)

    def people(self):
        for first, last, dob, hired, phone, van, gaps in DRIVERS:
            did, lic, email = self.driver(first, last, dob, hired, phone, gaps)
            self.post(f"/drivers/{did}/hire", {"confirm": True}, ok=(200, 409))
            self.drivers[f"{first} {last}"] = {"id": did, "license": lic, "email": email, "van": van, "gaps": gaps}
            self.documented(did, lic, f"{first} {last}", hired, gaps)
        # The first driver signs in to the driver app with the owner's password, at a login of its own.
        with tx() as conn:
            pw = row(conn, "SELECT passwordhash FROM users WHERE recordid = :u", u=self.owner)["passwordhash"]
            first_driver = self.drivers[f"{DRIVERS[0][0]} {DRIVERS[0][1]}"]
            run(conn, "UPDATE drivers SET email = :e, passwordhash = :p, appaccess = 1 WHERE recordid = :d",
                e=DRIVER_LOGIN, p=pw, d=first_driver["id"])
            for name, email in STORE_LOGINS.items():
                run(conn, "UPDATE drivers SET email = :e, passwordhash = :p, appaccess = 1 WHERE recordid = :d",
                    e=email, p=self.kept.get(email), d=self.drivers[name]["id"])
        first, last, dob, phone = APPLICANT
        did, _, _ = self.driver(first, last, dob, 0, phone, {})
        self.applicant = did

    def report(self):
        """What each driver and vehicle still owes, after everything filed: printed, for building."""
        for name, d in self.drivers.items():
            got = self.get(f"/drivers/{d['id']}/requirements")
            bad = [(i["code"], i["status"], i.get("evidencesource")) for i in got["items"]
                   if i["status"] not in ("satisfied", "expiring", "notapplicable", "exempt")]
            print("DRIVER", name, "gate:", got.get("gate"), "blocked:", got["blocked"])
            for b in bad:
                print("   ", *b)
        for unit, vid in self.vehicles.items():
            got = self.get(f"/vehicles/{vid}/requirements")
            bad = [(i["code"], i["status"], i.get("evidencesource")) for i in got["items"]
                   if i["status"] not in ("satisfied", "expiring", "notapplicable", "exempt")]
            print("VEHICLE", unit, bad)
        got = self.get("/company/requirements")
        print("COMPANY outstanding:", got.get("outstanding"))

    # -- the trips ---------------------------------------------------------------------------
    def addr(self, e: dict) -> str:
        return e["full"]

    def utc(self, local: datetime) -> datetime:
        return local.replace(tzinfo=ZoneInfo(ZONE)).astimezone(timezone.utc).replace(tzinfo=None)

    def driver_token(self, driverid: str) -> dict:
        if driverid not in self.dtokens:
            from app.routers.driverapp import start_session
            with tx() as conn:
                self.dtokens[driverid] = {"Authorization": f"Bearer {start_session(conn, driverid)}"}
        return self.dtokens[driverid]

    def book(self, day: date, who: str, place: str, at: time, driver: str | None, willcall=False, hours=2.0):
        p = self.passengers[who]
        dest = self.places[place]
        wheel = who in WHEELCHAIR
        pickup = datetime.combine(day, at)
        legs = [{"pickupat": pickup.isoformat(), "appointmentat": (pickup + timedelta(minutes=40)).isoformat(),
                 "pickupplace": self.addr(p), "dropoffplace": self.addr(dest)},
                {"pickupat": None if willcall else (pickup + timedelta(hours=hours)).isoformat(),
                 "pickupplace": self.addr(dest), "dropoffplace": self.addr(p)}]
        if willcall:
            legs[1]["readyabout"] = (pickup + timedelta(hours=hours)).isoformat()
        if driver:
            d = self.drivers[driver]
            van = d["van"] or self.spare_van(wheel)
            for leg in legs[: 1 if willcall else 2]:
                leg.update(driverid=d["id"], vehicleid=self.vehicles[van])
        body = {"passenger": who, "passengerphone": p["phone"], "tripdate": str(day),
                "servicelevel": "wheelchair" if wheel else "ambulatory", "legs": legs}
        if p["payer"] == "PRIVATE":
            body["payer"] = "private"
        else:
            self.tripno += 1
            body.update(payer="broker", brokerid=self.mtm if p["payer"] == "MTM" else self.modivcare,
                        brokertripno=f"{'M' if p['payer'] == 'MTM' else 'L'}{day:%y%m%d}{self.tripno:04d}")
        tid = self.post("/trips", body)["recordid"]
        with engine.connect() as conn:
            legids = [r["recordid"] for r in rows(conn, "SELECT recordid FROM triplegs WHERE tripid = :t ORDER BY legnumber", t=tid)]
        return {"id": tid, "legs": legids, "who": who, "place": place, "pickup": pickup, "driver": driver,
                "hours": hours, "payer": p["payer"]}

    def open_trip(self, day: date, who: str, place: str, at: time, willcall=False):
        """A trip nobody is on yet, or None when the fleet could not carry it then: left out."""
        try:
            return self.book(day, who, place, at, None, willcall=willcall)
        except RuntimeError as e:
            if "-> 409" not in str(e):
                raise
            return None

    def spare_van(self, wheel: bool) -> str:
        return "V-106" if wheel else "V-105"

    def trail(self, frm, to, start: datetime, minutes: int) -> list[dict]:
        """Fixes along the way, a mile or less apart, as the phone would send them."""
        miles = math.dist(frm, to) * 69
        n = max(3, int(miles) + 2)
        out = []
        for i in range(n + 1):
            f = i / n
            lat = frm[0] + (to[0] - frm[0]) * f + self.rnd.uniform(-0.0015, 0.0015) * (0 < i < n)
            lng = frm[1] + (to[1] - frm[1]) * f + self.rnd.uniform(-0.0015, 0.0015) * (0 < i < n)
            out.append({"at": self.utc(start + timedelta(minutes=minutes * f)).isoformat(),
                        "latitude": round(lat, 6), "longitude": round(lng, 6)})
        return out

    def drive_leg(self, trip: dict, n: int, upto: str = "completed", start: datetime | None = None):
        """One leg driven in the driver app, at the times it would have been: on the way, at the
        pickup, aboard, delivered with a signature - and the GPS trail between."""
        me = self.driver_token(self.drivers[trip["driver"]]["id"])
        p, dest = self.passengers[trip["who"]], self.places[trip["place"]]
        a, b = ((p["lat"], p["lng"]), (dest["lat"], dest["lng"])) if n == 0 else ((dest["lat"], dest["lng"]), (p["lat"], p["lng"]))
        pick = start or (trip["pickup"] if n == 0 else trip["pickup"] + timedelta(hours=trip["hours"]))
        legid = trip["legs"][n]
        near = (a[0] + 0.03, a[1] - 0.02)
        ride = max(12, int(math.dist(a, b) * 69 * 2.4))

        def state(s, at, where, **more):
            self.call("POST", f"/driver/legs/{legid}/state", headers=me,
                      json={"state": s, "at": self.utc(at).isoformat(), "latitude": where[0], "longitude": where[1], **more})

        state("enroute", pick - timedelta(minutes=20), near)
        self.call("POST", "/driver/positions", headers=me, json={"fixes": self.trail(near, a, pick - timedelta(minutes=20), 16)})
        if upto == "enroute":
            return
        state("arrived", pick - timedelta(minutes=3), a)
        if upto == "arrived":
            return
        state("onboard", pick + timedelta(minutes=2), a)
        trail = self.trail(a, b, pick + timedelta(minutes=2), ride)
        if upto == "onboard":
            now = datetime.now(ZoneInfo(ZONE)).replace(tzinfo=None)
            self.call("POST", "/driver/positions", headers=me,
                      json={"fixes": [f for f in trail if f["at"] <= self.utc(now).isoformat()]})
            return
        self.call("POST", "/driver/positions", headers=me, json={"fixes": trail})
        state("completed", pick + timedelta(minutes=2 + ride), b, miles=round(math.dist(a, b) * 69 * 1.25, 1),
              signature=signature(trip["who"] + str(n)))

    def day_plan(self, day: date, count: int):
        """`count` round trips on one day, each with a driver free to take both legs: a driver is
        taken from the outbound pickup until an hour after the return pickup."""
        people = list(self.passengers)
        self.rnd.shuffle(people)
        lifts = {v[0] for v in VEHICLES if v[5]}
        free = {n: datetime.combine(day, time(7, 0)) + timedelta(minutes=10 * k)
                for k, n in enumerate(self.drivers) if self.drivers[n]["van"]}
        trips = []
        for i in range(count):
            who = people[i % len(people)]
            # A wheelchair passenger rides in a van with a lift.
            pool = [n for n in free if who not in WHEELCHAIR or self.drivers[n]["van"] in lifts]
            driver = min(pool, key=lambda n: free[n])
            start = free[driver]
            free[driver] = start + timedelta(hours=4, minutes=30)
            trips.append((who, self.rnd.choice(list(self.places)), start.time(), driver))
        return trips

    def history(self):
        """The two weeks behind today: driven, signed, cleared, billed, and most of it paid."""
        self.past = []
        for back in range(14, 0, -1):
            day = self.today - timedelta(days=back)
            if day.weekday() == 6:
                continue
            for who, place, at, driver in self.day_plan(day, 7 if day.weekday() < 5 else 3):
                t = self.book(day, who, place, at, driver)
                t["day"] = day
                self.past.append(t)
        # Driven in time order per driver, the way the phone would have sent it.
        for t in sorted(self.past, key=lambda t: t["pickup"]):
            t["fate"] = "driven"
        noshow, cancelled = self.past[5], self.past[11]
        noshow["fate"], cancelled["fate"] = "noshow", "cancelled"
        legs = sorted(((t, n) for t in self.past if t["fate"] == "driven" for n in (0, 1)),
                      key=lambda x: x[0]["pickup"] + timedelta(hours=x[0]["hours"] * x[1]))
        for t, n in legs:
            self.drive_leg(t, n)
        self.post(f"/legs/{noshow['legs'][0]}/outcome", {"outcome": "noshow", "note": "PASSENGER NOT HOME, NO ANSWER AT THE DOOR"})
        self.post(f"/legs/{noshow['legs'][1]}/outcome", {"outcome": "noshow", "note": "NO RETURN AFTER THE OUTBOUND NO-SHOW"})
        self.post(f"/trips/{cancelled['id']}/cancel", {"reason": "passenger", "note": "FEELING UNWELL, WILL REBOOK"})

    def billing(self):
        """Cleared and billed up to three days back; paid up to a week back, one MTM trip denied."""
        ready = [t for t in self.past if t["fate"] == "driven" and t["day"] <= self.today - timedelta(days=3)]
        billed = []
        for t in ready:
            try:
                self.post(f"/trip-billing/{t['id']}/clear")
                billed.append(t)
            except RuntimeError as e:
                log.warning("not cleared %s: %s", t["id"], e)
        if billed:
            self.post("/trip-billing/bill", {"tripids": [t["id"] for t in billed]})
        denied = next((t for t in billed if t["payer"] == "MTM"), None)
        for t in billed:
            if t["day"] > self.today - timedelta(days=7):
                continue
            if t is denied:
                self.post(f"/trip-billing/{t['id']}/payment", {"denied": True, "note": "MEMBER ELIGIBILITY LAPSED ON THE DATE OF SERVICE"})
                continue
            with engine.connect() as conn:
                owed = row(conn, "SELECT billedamount FROM trips WHERE recordid = :t", t=t["id"])["billedamount"]
            self.post(f"/trip-billing/{t['id']}/payment", {"amount": float(owed or 0)})

    def board(self):
        """Today as a dispatcher would find it mid-morning, and the days ahead."""
        now = datetime.now(ZoneInfo(ZONE)).replace(tzinfo=None, second=0, microsecond=0)
        today = self.today
        plan = self.day_plan(today, 12)
        self.now = now
        for i, (who, place, at, driver) in enumerate(plan):
            if today.weekday() == 6:
                break
            if i >= 9:
                driver = None                          # the last three wait to be assigned
            t = self.book(today, who, place, at, driver, willcall=(i == 4)) if driver else \
                self.open_trip(today, who, place, at)
            if not t:
                continue
            pick = t["pickup"]
            back = pick + timedelta(hours=t["hours"])
            if not driver:
                continue
            if back + timedelta(minutes=45) < now and i != 4:
                self.drive_leg(t, 0)
                self.drive_leg(t, 1)
            elif pick + timedelta(minutes=45) < now:
                self.drive_leg(t, 0)
                if i != 4 and back - timedelta(minutes=20) < now:
                    self.drive_leg(t, 1, upto="enroute")
            elif pick - timedelta(minutes=20) < now:
                self.drive_leg(t, 0, upto="onboard" if pick < now else "enroute")
        for ahead in range(1, 6):
            day = today + timedelta(days=ahead)
            if day.weekday() == 6:
                continue
            # Not assigned yet - drivers are chosen on the day - so spread out, inside what the fleet can carry.
            slots = [time(8, 0), time(9, 15), time(10, 30), time(11, 45), time(13, 0)][: 5 if day.weekday() < 5 else 2]
            for (who, place, _, _), at in zip(self.day_plan(day, len(slots)), slots):
                self.open_trip(day, who, place, at)
        # Two the brokers are offering, waiting in Incoming to be accepted or returned.
        offered = [self.open_trip(today + timedelta(days=d), who, place, at)
                   for d, who, place, at in ((1, "OLIVIA REED", "MOFFITT CANCER CENTER", time(9, 30)),
                                             (2, "LEON FRANKLIN", "TAMPA GENERAL HOSPITAL", time(10, 15)))]
        with tx() as conn:
            for t in filter(None, offered):
                run(conn, "UPDATE trips SET brokerstate = 'offered' WHERE recordid = :t", t=t["id"])

    def run(self, stage: str = "all"):
        from app import wheremap
        real = wheremap.place
        known: dict[str, tuple[float, float] | None] = {}

        def place(address):
            key = (address or "").strip().upper()
            if key not in known:
                known[key] = real(address)
            return known[key]
        wheremap.place = place
        self.tripno = 0
        try:
            self.company()
            self.payers()
            self.where()
            for v in (*self.places.values(), *self.passengers.values()):
                known[v["full"].upper()] = (v["lat"], v["lng"])
            self.fleet()
            self.people()
            if stage == "report":
                self.report()
                return
            self.history()
            self.billing()
            self.board()
        finally:
            wheremap.place = real


def rebuild(accountid: str, stage: str = "all") -> None:
    with tx() as conn:
        run(conn, "UPDATE accounts SET demostate = 'building', demoerror = NULL WHERE recordid = :a AND demo = 1", a=accountid)
    with tx() as conn:
        kept = {r["email"]: r["passwordhash"] for r in conn.execute(text(
            "SELECT email, passwordhash FROM drivers WHERE accountid = :a AND email IN :e AND passwordhash IS NOT NULL"
        ).bindparams(bindparam("e", expanding=True)), {"a": accountid, "e": list(STORE_LOGINS.values())}).mappings()}
    try:
        wipe(accountid)
        builder = Builder(accountid)
        builder.kept = kept
        builder.run(stage)
    except BaseException as e:                                                   # noqa: BLE001
        traceback.print_exc()
        with tx() as conn:
            run(conn, "UPDATE accounts SET demostate = 'failed', demoerror = :e WHERE recordid = :a",
                e=f"{type(e).__name__}: {e}"[:500], a=accountid)
        raise
    with tx() as conn:
        run(conn, "UPDATE accounts SET demostate = 'ready', demobuilton = :now WHERE recordid = :a",
            now=utcnow(), a=accountid)


def create(email: str, password: str) -> str:
    from app.cli import create_account
    from app.security import hash_password
    create_account(NAME, email, "DEMO OWNER", "FL", ZONE, password)
    with tx() as conn:
        acct = row(conn, "SELECT accountid FROM users WHERE email = :e", e=email.lower())["accountid"]
        run(conn, "UPDATE accounts SET demo = 1, status = 'active' WHERE recordid = :a", a=acct)
        run(conn, """INSERT INTO users (recordid, accountid, email, name, passwordhash, role)
                     VALUES (:id, :a, :e, 'DEMO DISPATCHER', :p, 'staff')""",
            id=newid(), a=acct, e=DISPATCH_LOGIN, p=hash_password(password))
    print("demo account", acct)
    return acct


def main():
    logging.basicConfig(level=logging.WARNING)
    p = argparse.ArgumentParser(prog="app.demo")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--email", required=True)
    c.add_argument("--password", required=True)
    r = sub.add_parser("rebuild")
    r.add_argument("accountid")
    r.add_argument("--stage", default="all")
    args = p.parse_args()
    if args.cmd == "create":
        rebuild(create(args.email, args.password))
    else:
        rebuild(args.accountid, args.stage)


if __name__ == "__main__":
    main()
