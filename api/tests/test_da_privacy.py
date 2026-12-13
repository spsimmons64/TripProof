###################################################################################################
# Why a driver is barred under the drug and alcohol rules is for the owner, an admin and the DER.
# Everybody else in the office sees that the driver is not cleared, and who holds the details.
###################################################################################################
from sqlalchemy import text

REASON = "Positive DOT pre-employment test 07/22/2026. Next: an evaluation by a SAP"


def test_the_barred_reason_is_for_owner_admin_and_der(client, db):
    from app.cli import create_account
    from app import eligibility
    create_account("Da Privacy Transport", "owner@daprivacy.test", "Owner D", "FL", "America/New_York",
                   "correct horse battery")
    tok = client.post("/api/auth/login", json={"email": "owner@daprivacy.test", "password": "correct horse battery"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    me = client.get("/api/auth/me", headers=h).json()
    staff = client.post("/api/account/users", headers=h,
                        json={"email": "dispatch@daprivacy.test", "name": "DISPATCH PERSON", "role": "staff"}).json()["recordid"]
    der = client.post("/api/account/users", headers=h,
                      json={"email": "der@daprivacy.test", "name": "DANA DER", "role": "staff"}).json()["recordid"]
    assert client.post("/api/company/roles/der", headers=h, json={"userid": der}).status_code == 200

    def rows_():
        return [{"code": "DA_PROHIBITION", "why": REASON}, {"code": "DA_STATUS", "why": REASON},
                {"code": "DRIVER_LICENSE", "why": "Expired 01/01/2026"}]

    acct = me["accountid"]
    with db.connect() as conn:
        owner = eligibility.guard(conn, {"accountid": acct, "recordid": me["recordid"], "role": "owner"}, rows_())
        holder = eligibility.guard(conn, {"accountid": acct, "recordid": der, "role": "staff"}, rows_())
        other = eligibility.guard(conn, {"accountid": acct, "recordid": staff, "role": "staff"}, rows_())
        gate = eligibility.guard_gate(conn, {"accountid": acct, "recordid": staff, "role": "staff"},
                                      {"stops": rows_(), "adverse": rows_(),
                                       "dotdrugalcohol": {"status": "prohibited", "why": REASON}})
    assert owner[0]["why"] == REASON and holder[0]["why"] == REASON
    assert REASON not in other[0]["why"] and REASON not in other[1]["why"]
    assert other[0]["why"] == "Not cleared under the drug and alcohol testing rules. The details are with the DER, Dana Der."
    # Nothing else is withheld.
    assert other[2]["why"] == "Expired 01/01/2026"
    assert REASON not in str(gate)
