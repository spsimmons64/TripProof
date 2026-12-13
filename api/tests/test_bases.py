###################################################################################################
# Bases: a trip is the base's that covers its pickup state (the main base's where none does);
# drivers and vehicles have a base; a staff login given bases sees only theirs, and Auto Assign
# only ever gives a trip a driver of its own base.
###################################################################################################
from datetime import date, timedelta

from sqlalchemy import text


def login(client, email, password):
    tok = client.post("/api/auth/login", json={"email": email, "password": password}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_bases_split_the_work(client, db, monkeypatch):
    from app import bases as basesmod, dayplan, mtm, wheremap
    from app.cli import create_account
    from app.routers import trips as tripsmod
    monkeypatch.setattr(wheremap, "place", lambda address: None)
    create_account("Bases Transport", "owner@bases.test", "Owner B", "FL", "America/New_York", "correct horse battery")
    h = login(client, "owner@bases.test", "correct horse battery")
    me = client.get("/api/auth/me", headers=h).json()
    acct = me["accountid"]

    # Every company starts with its main base, covering its home state.
    got = client.get("/api/company/bases", headers=h).json()["bases"]
    assert len(got) == 1 and got[0]["ismain"] and got[0]["name"] == "FL BASE" and got[0]["states"] == ["FL"]
    main = got[0]["recordid"]

    va = {"name": "va base", "address1": "102 e main st", "city": "front royal", "state": "VA", "zip": "22630",
          "states": ["VA"]}
    vaid = client.post("/api/company/bases", headers=h, json=va).json()["recordid"]
    # A state is one base's: GA cannot take VA as well.
    ga = {"name": "GA BASE", "address1": "1 E BAY ST", "city": "SAVANNAH", "state": "GA", "zip": "31401",
          "states": ["GA", "VA"]}
    clash = client.post("/api/company/bases", headers=h, json=ga)
    assert clash.status_code == 409 and "VA is covered by VA BASE" in clash.text
    gaid = client.post("/api/company/bases", headers=h, json={**ga, "states": ["GA"]}).json()["recordid"]
    # One base is always the main base.
    m = next(b for b in client.get("/api/company/bases", headers=h).json()["bases"] if b["ismain"])
    keep = {k: m[k] for k in ("name", "address1", "city", "zip")}
    off = client.put(f"/api/company/bases/{main}", headers=h,
                     json={**keep, "address1": "1 MAIN ST", "city": "JACKSONVILLE", "state": "FL", "zip": "32202",
                           "ismain": False, "states": ["FL"]})
    assert off.status_code == 400
    names = {b["recordid"]: b for b in client.get("/api/company/bases", headers=h).json()["bases"]}
    assert names[vaid]["name"] == "VA BASE" and names[vaid]["address1"] == "102 E MAIN ST"   # stored upper case

    # MTM lines in each state, and a trip picked up in each - and one in Texas, which no base covers.
    with db.connect() as conn:
        payer = conn.execute(text("SELECT recordid FROM payers WHERE code = 'MTM' AND accountid IS NULL")).scalar()
    for st in ("FL", "VA", "GA", "TX"):
        assert client.post("/api/company/operating-profile/contracts", headers=h,
                           json={"payerid": payer, "state": st}).status_code == 200
    on = date.today() + timedelta(days=1)
    places = {"FL": "2901 BEACHWOOD BLVD, JACKSONVILLE, FL 32246", "VA": "102 E MAIN ST, FRONT ROYAL, VA 22630",
              "GA": "1 E BAY ST, SAVANNAH, GA 31401", "TX": "1 MAIN ST, HOUSTON, TX 77002"}
    legs = {}
    with db.begin() as conn:
        for st, place in places.items():
            b = tripsmod.Booking(passenger=f"BASE {st} PASSENGER", tripdate=on, servicelevel="ambulatory",
                                 payer="broker", brokerid=payer, brokertripno=f"BASE{st}",
                                 legs=[tripsmod.Leg(pickupat=f"{on}T09:00:00", pickupplace=place,
                                                    dropoffplace=place)])
            tid = tripsmod.book(conn, mtm.actor(acct), b, assigned=True)["recordid"]
            legs[st] = conn.execute(text("SELECT recordid FROM triplegs WHERE tripid = :t"), {"t": tid}).scalar()
        # The database reads the pickup state off the address.
        got = dict(conn.execute(text("SELECT recordid, pickupstate FROM triplegs WHERE accountid = :a"), {"a": acct}).all())
    assert {got[legs[s]] for s in places} == set(places)

    # A VA dispatcher, and two drivers: one at VA, one left on the main base.
    staff = client.post("/api/account/users", headers=h,
                        json={"email": "va@bases.test", "name": "VA DISPATCHER", "role": "staff"}).json()["recordid"]
    assert client.put(f"/api/account/users/{staff}/bases", headers=h, json={"baseids": [vaid]}).status_code == 200
    listed = {u["recordid"]: u for u in client.get("/api/account/users", headers=h).json()["items"]}
    assert listed[staff]["bases"] == vaid
    vadrv = client.post("/api/drivers", headers=h, json={"firstname": "VIRGINIA", "lastname": "DRIVER", "baseid": vaid}).json()["recordid"]
    fldrv = client.post("/api/drivers", headers=h, json={"firstname": "FLORIDA", "lastname": "DRIVER"}).json()["recordid"]

    owner = {"accountid": acct, "recordid": me["recordid"], "role": "owner", "timezone": "America/New_York"}
    vauser = {"accountid": acct, "recordid": staff, "role": "staff", "timezone": "America/New_York"}

    def board(user, base=None):
        with db.connect() as conn:
            out = tripsmod.dispatch_board(day=on, state="all", q=None, page=1, pagesize=200, sort="pickupat",
                                          dir="asc", base=base, user=user, conn=conn)
        return {i["legid"] if "legid" in i else i["recordid"] for i in out["items"]}

    everything = board(owner)
    assert set(legs.values()) <= everything
    # Texas is covered by no base: the main base's.
    assert legs["TX"] in board(owner, main) and legs["FL"] in board(owner, main)
    assert board(owner, vaid) & set(legs.values()) == {legs["VA"]}
    # The VA dispatcher sees VA's trip only - and asking for another base gets their own.
    assert board(vauser) & set(legs.values()) == {legs["VA"]}
    assert board(vauser, gaid) & set(legs.values()) == {legs["VA"]}

    with db.connect() as conn:
        from app.routers import vault
        mine = vault.list_drivers(q=None, status=None, sort="name", dir="asc", page=1, pagesize=100, user=vauser, conn=conn)
        everyone = vault.list_drivers(q=None, status=None, sort="name", dir="asc", page=1, pagesize=100, user=owner, conn=conn)
        assert {d["recordid"] for d in mine["items"]} == {vadrv}
        assert {vadrv, fldrv} <= {d["recordid"] for d in everyone["items"]} and everyone["manybases"]
        assert {d["recordid"]: d["basename"] for d in everyone["items"]}[fldrv] == "FL BASE"
        # Auto Assign works a trip with its own base: each unassigned leg knows its base, and a
        # dispatcher planning VA plans only VA's trips.
        bases_of = {l["legid"]: l["baseid"] for l in dayplan.unassigned(conn, acct, on)}
        assert bases_of[legs["VA"]] == vaid and bases_of[legs["GA"]] == gaid and bases_of[legs["TX"]] == main
        planned = {p["legid"] for p in dayplan.propose(conn, acct, on, None, [vaid])}
        assert planned & set(legs.values()) <= {legs["VA"]}
        assert basesmod.drivers_on(conn, acct, vaid) == {vadrv}
