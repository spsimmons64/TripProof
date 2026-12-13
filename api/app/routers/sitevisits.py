###################################################################################################
# Website Visitors: the public site reports each page view and each Sign Up press here, and the
# admin sees them by source (Facebook, LinkedIn, Email, Search, Direct, Other Sites), campaign and
# page.
#
# The source is the link's own tag when it has one (?utm_source=email&utm_campaign=...), else the
# site the visitor came from. The page sends the first tag or referrer of the visit with every page
# view after it, so moving from Home to Pricing is still the Facebook visit it began as.
# Nothing that names a person is kept: no IP address, only a random id the browser holds.
###################################################################################################
import json
import re
import time
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.engine import Connection

from app.db import get_conn, localnow, newid, row, rows, run, saved, utcnow
from app.security import client_ip, platform_viewer

router = APIRouter(prefix="/api", tags=["sitevisits"])

SOURCES = {"facebook": "Facebook", "linkedin": "LinkedIn", "email": "Email", "search": "Search",
           "direct": "Direct", "other": "Other Sites"}
TAGGED = {"facebook": "facebook", "fb": "facebook", "meta": "facebook", "linkedin": "linkedin", "li": "linkedin",
          "email": "email", "e-mail": "email", "mail": "email", "newsletter": "email", "google": "search",
          "bing": "search"}
REFERRERS = [(r"(^|\.)(facebook\.com|fb\.com|fb\.me|messenger\.com)$", "facebook"),
             (r"(^|\.)(linkedin\.com|lnkd\.in)$", "linkedin"),
             (r"^(mail\.google\.com|outlook\.live\.com|outlook\.office\.com|outlook\.office365\.com|mail\.yahoo\.com|mail\.aol\.com)$", "email"),
             (r"(^|\.)(google\.[a-z.]+|bing\.com|duckduckgo\.com|search\.yahoo\.com|yahoo\.com|ecosia\.org|search\.brave\.com)$", "search")]
OWN = re.compile(r"(^|\.)tripproofonline\.com$")
BOTS = re.compile(r"bot|crawl|spider|slurp|preview|facebookexternalhit|linkedinbot|headless", re.I)
PERIODS = {"today": 0, "7": 7, "30": 30, "90": 90, "all": None}

# Anybody can post here: this many from one address a minute, and no more.
TRIES, WINDOW = 60, 60
_tried: dict[str, list[float]] = {}


def _clean(value, n: int) -> str:
    return re.sub(r"[^\w\-./ ]", "", str(value or ""))[:n].strip()


def source_of(tag: str, referrer: str) -> tuple[str, str | None]:
    """(source, referrer host) for a visit, from its link tag or the site it came from."""
    host = referrer.lower().split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0] if referrer else ""
    if host.startswith("www."):
        host = host[4:]
    if OWN.search(host):
        host = ""
    tag = tag.lower()
    if tag:
        return TAGGED.get(tag, "other"), host or None
    for pattern, src in REFERRERS:
        if host and re.search(pattern, host):
            return src, host
    return ("other" if host else "direct"), host or None


@router.post("/site/visit", status_code=204)
async def visited(request: Request, conn: Connection = Depends(get_conn)):
    """One page view, or one Sign Up press, from the public site. Sent as text so the browser asks
    no permission first. Always answers 204: a visitor's page never waits on or learns from this."""
    if BOTS.search(request.headers.get("user-agent", "")):
        return Response(status_code=204)
    ip, now = client_ip(request) or "?", time.time()
    recent = [t for t in _tried.get(ip, []) if now - t < WINDOW]
    if len(recent) >= TRIES:
        return Response(status_code=204)
    _tried[ip] = recent + [now]
    try:
        body = json.loads((await request.body())[:4000] or b"{}")
    except ValueError:
        return Response(status_code=204)
    visitor = _clean(body.get("v"), 36)
    page = _clean(body.get("p"), 120) or "/"
    if not visitor or not isinstance(body, dict):
        return Response(status_code=204)
    source, host = source_of(_clean(body.get("s"), 40), str(body.get("r") or "")[:300])
    campaign = _clean(body.get("c"), 80).upper() or None
    run(conn, """INSERT INTO sitevisits (recordid, visitorid, kind, page, source, campaign, referrerhost, visitedon)
                 VALUES (:id, :v, :k, :p, :s, :c, :h, :now)""",
        id=newid(), v=visitor, k="signup" if body.get("k") == "signup" else "visit", p=page, s=source,
        c=campaign, h=(host or "")[:120] or None, now=utcnow())
    saved(conn)
    return Response(status_code=204)


PAGES = {"/": "Home", "/pricing/": "Pricing", "/nemt-software/": "NEMT Software", "/broker/": "Broker",
         "/facility-portal/": "Facility Portal", "/about/": "About", "/contact/": "Contact", "/privacy/": "Privacy"}


@router.get("/admin/site-visitors")
def site_visitors(period: str = "30", user: dict = Depends(platform_viewer), conn: Connection = Depends(get_conn)):
    days = PERIODS.get(period, 30)
    since = None
    if days is not None:
        zone = user.get("timezone") or "America/New_York"
        start = localnow(zone).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=max(days - 1, 0))
        since = start.replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc).replace(tzinfo=None)
    where = "WHERE visitedon >= :since" if since else ""
    p = {"since": since} if since else {}
    total = row(conn, f"""SELECT SUM(kind = 'visit') AS visits, COUNT(DISTINCT CASE WHEN kind = 'visit' THEN visitorid END) AS visitors,
                                 SUM(kind = 'signup') AS signups FROM sitevisits {where}""", **p) or {}
    by = {r["source"]: r for r in rows(conn, f"""
        SELECT source, SUM(kind = 'visit') AS visits, COUNT(DISTINCT CASE WHEN kind = 'visit' THEN visitorid END) AS visitors,
               SUM(kind = 'signup') AS signups FROM sitevisits {where} GROUP BY source""", **p)}
    sources = [{"source": k, "label": v, "visits": int(by.get(k, {}).get("visits") or 0),
                "visitors": int(by.get(k, {}).get("visitors") or 0), "signups": int(by.get(k, {}).get("signups") or 0)}
               for k, v in SOURCES.items()]
    campaigns = [{**r, "label": SOURCES[r["source"]], "visits": int(r["visits"] or 0), "visitors": int(r["visitors"] or 0),
                  "signups": int(r["signups"] or 0)} for r in rows(conn, f"""
        SELECT campaign, source, SUM(kind = 'visit') AS visits,
               COUNT(DISTINCT CASE WHEN kind = 'visit' THEN visitorid END) AS visitors, SUM(kind = 'signup') AS signups
        FROM sitevisits {where + (' AND' if where else 'WHERE')} campaign IS NOT NULL
        GROUP BY campaign, source ORDER BY visits DESC, campaign LIMIT 50""", **p)]
    pages = [{"page": PAGES.get(r["page"], r["page"]), "visits": int(r["visits"] or 0), "visitors": int(r["visitors"] or 0)}
             for r in rows(conn, f"""
        SELECT page, COUNT(*) AS visits, COUNT(DISTINCT visitorid) AS visitors FROM sitevisits
        {where + (' AND' if where else 'WHERE')} kind = 'visit' GROUP BY page ORDER BY visits DESC LIMIT 30""", **p)]
    return {"visits": int(total.get("visits") or 0), "visitors": int(total.get("visitors") or 0),
            "signups": int(total.get("signups") or 0), "sources": sources, "campaigns": campaigns, "pages": pages}
