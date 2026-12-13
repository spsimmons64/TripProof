###################################################################################################
# Broker APIs - the brokers TripProof can take trips from directly.
#
# Like the payment gateways: what a broker's API needs is a property of that API, so the adapters
# live in code; where it is (environment, identity server, API address) and whether companies are
# offered it is TripProof's, set on the broker's API tab (admin Brokers); the credentials are each
# company's own, entered per state line on Company > Broker Connections.
###################################################################################################
from sqlalchemy.engine import Connection

from app.config import settings
from app.db import row, rows, run, utcnow

ENVIRONMENTS = {"uat": "UAT", "production": "Production"}


def _f(name, label, secret=False, optional=False):
    return {"name": name, "label": label, "secret": secret, "optional": optional}


# Keyed on the shared payer's code.
ADAPTERS = {
    "MTM": {
        "name": "MTM Link",
        "fields": [_f("clientid", "Client ID"), _f("clientsecret", "Client Secret", secret=True),
                   _f("scope", "Scope", optional=True)],
        "webhook": True,
        "defaults": {"idpurl": settings.mtm_idp_url, "apiurl": settings.mtm_api_url},
    },
}


def adapter(code: str | None) -> dict | None:
    return ADAPTERS.get((code or "").upper())


def settings_for(conn: Connection, code: str) -> dict:
    """Where a broker's API is: its row, else the adapter's defaults."""
    got = row(conn, """
        SELECT a.environment, a.idpurl, a.apiurl, a.offered FROM brokerapis a
        JOIN payers p ON p.recordid = a.payerid WHERE p.code = :c AND p.accountid IS NULL
    """, c=code.upper())
    if got:
        return {**got, "offered": bool(got["offered"])}
    d = ADAPTERS[code.upper()]["defaults"]
    return {"environment": "uat", "idpurl": d["idpurl"], "apiurl": d["apiurl"], "offered": False}


def save(conn: Connection, payerid: str, environment: str, idpurl: str, apiurl: str, offered: bool,
         by: str | None) -> None:
    run(conn, """
        INSERT INTO brokerapis (payerid, environment, idpurl, apiurl, offered, updated, updatedby)
        VALUES (:p, :e, :i, :a, :o, :now, :by)
        ON DUPLICATE KEY UPDATE environment = :e, idpurl = :i, apiurl = :a, offered = :o,
                                updated = :now, updatedby = :by
    """, p=payerid, e=environment, i=idpurl, a=apiurl, o=int(offered), now=utcnow(), by=by)


def offered_codes(conn: Connection) -> list[str]:
    return [r["code"] for r in rows(conn, """
        SELECT p.code FROM brokerapis a JOIN payers p ON p.recordid = a.payerid
        WHERE a.offered = 1 AND p.accountid IS NULL
    """) if r["code"] in ADAPTERS]
