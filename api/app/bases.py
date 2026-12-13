###################################################################################################
# Bases: the main base and the sub-bases a company dispatches from.
#
# A trip is the base's that covers the state its first leg is picked up in; a trip picked up where
# no base covers is the main base's. A driver or vehicle with no base is the main base's.
#
# Who sees what: the owner and admins (and TripProof staff inside a portal) see every base. A
# staff or auditor login given bases sees only theirs; one given none sees every base, so a company
# with a single base works exactly as before.
###################################################################################################
from sqlalchemy.engine import Connection

from app.db import newid, row, rows, run, utcnow

EVERY_BASE_ROLES = ("owner", "admin")


def ensure_main(conn: Connection, accountid: str) -> dict:
    """The company's main base, made from its own address the first time it is asked for."""
    held = row(conn, "SELECT * FROM bases WHERE accountid = :a AND ismain = 1", a=accountid)
    if held:
        return held
    acct = row(conn, "SELECT state, address1, address2, city, zip, latitude, longitude FROM accounts "
                     "WHERE recordid = :a", a=accountid) or {}
    bid = newid()
    st = (acct.get("state") or "").upper()[:2] or None
    run(conn, """
        INSERT INTO bases (recordid, accountid, name, address1, address2, city, state, zip, latitude, longitude,
                           ismain, added)
        VALUES (:id, :a, :n, :a1, :a2, :c, :s, :z, :lat, :lng, 1, :now)
    """, id=bid, a=accountid, n=f"{st or 'MAIN'} BASE", a1=acct.get("address1"), a2=acct.get("address2"),
        c=acct.get("city"), s=st, z=acct.get("zip"), lat=acct.get("latitude"), lng=acct.get("longitude"), now=utcnow())
    if st and not row(conn, "SELECT 1 AS x FROM basestates WHERE accountid = :a AND state = :s", a=accountid, s=st):
        run(conn, "INSERT INTO basestates (accountid, state, baseid) VALUES (:a, :s, :b)", a=accountid, s=st, b=bid)
    return row(conn, "SELECT * FROM bases WHERE recordid = :b", b=bid)


def listed(conn: Connection, accountid: str) -> list[dict]:
    """Every base, main first, with the states it covers."""
    ensure_main(conn, accountid)
    out = rows(conn, """
        SELECT b.recordid, b.name, b.address1, b.address2, b.city, b.state, b.zip, b.latitude, b.longitude, b.ismain,
               (SELECT GROUP_CONCAT(s.state ORDER BY s.state) FROM basestates s WHERE s.baseid = b.recordid) AS states
        FROM bases b WHERE b.accountid = :a ORDER BY b.ismain DESC, b.name
    """, a=accountid)
    for b in out:
        b["ismain"] = bool(b["ismain"])
        b["states"] = (b["states"] or "").split(",") if b["states"] else []
    return out


def of_user(conn: Connection, user: dict) -> list[str] | None:
    """The bases this login dispatches, or None for every base."""
    if user.get("launched") or user.get("role") in EVERY_BASE_ROLES:
        return None
    mine = [r["baseid"] for r in rows(conn, "SELECT baseid FROM userbases WHERE userid = :u AND accountid = :a",
                                      u=user["recordid"], a=user["accountid"])]
    return mine or None


def chosen(conn: Connection, user: dict, base: str | None) -> list[str] | None:
    """The bases a screen shows: the one asked for, if the login may see it, else all of theirs.
    None is every base."""
    mine = of_user(conn, user)
    if base and base != "all":
        if mine is not None and base not in mine:
            return mine
        return [base]
    return mine


def _in(ids: list[str], prefix: str) -> tuple[str, dict]:
    names = {f"{prefix}{i}": v for i, v in enumerate(ids)}
    return ", ".join(f":{k}" for k in names), names


def trip_base_sql(trip: str = "t") -> str:
    """SQL for the base a trip is: the base covering its first leg's pickup state, else the main."""
    return f"""COALESCE(
        (SELECT bs.baseid FROM basestates bs WHERE bs.accountid = {trip}.accountid AND bs.state =
            (SELECT f.pickupstate FROM triplegs f WHERE f.tripid = {trip}.recordid ORDER BY f.legnumber LIMIT 1)),
        (SELECT mb.recordid FROM bases mb WHERE mb.accountid = {trip}.accountid AND mb.ismain = 1 LIMIT 1))"""


def unit_base_sql(unit: str) -> str:
    """SQL for the base a driver or vehicle is: its own, else the main."""
    return f"""COALESCE({unit}.baseid,
        (SELECT mb.recordid FROM bases mb WHERE mb.accountid = {unit}.accountid AND mb.ismain = 1 LIMIT 1))"""


def trip_filter(ids: list[str] | None, trip: str = "t") -> tuple[str, dict]:
    """A WHERE fragment keeping trips of these bases ("1=1" for every base)."""
    if ids is None:
        return "1=1", {}
    if not ids:
        return "1=0", {}
    names, params = _in(ids, "tb")
    return f"{trip_base_sql(trip)} IN ({names})", params


def unit_filter(ids: list[str] | None, unit: str) -> tuple[str, dict]:
    """A WHERE fragment keeping drivers or vehicles of these bases."""
    if ids is None:
        return "1=1", {}
    if not ids:
        return "1=0", {}
    names, params = _in(ids, f"ub{unit}")
    return f"{unit_base_sql(unit)} IN ({names})", params


def base_of_leg(conn: Connection, accountid: str, legid: str) -> str | None:
    return (row(conn, f"""SELECT {trip_base_sql('t')} AS b FROM triplegs l JOIN trips t ON t.recordid = l.tripid
                          WHERE l.recordid = :l AND l.accountid = :a""", l=legid, a=accountid) or {}).get("b")


def drivers_on(conn: Connection, accountid: str, baseid: str) -> set[str]:
    return {r["recordid"] for r in rows(conn, f"""SELECT d.recordid FROM drivers d
            WHERE d.accountid = :a AND {unit_base_sql('d')} = :b""", a=accountid, b=baseid)}
