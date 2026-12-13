###################################################################################################
# The requirements importer.
#
# A requirements file (docs/requirements-format/) becomes rules the engine evaluates. Five steps:
#
#   1. Shape      - the file is checked against the published JSON Schema.
#   2. Citations  - every quote is fetched from its official source and must appear there.
#   3. Translate  - each requirement is put in the engine's terms: category, condition, evidence,
#                   renewal, due stage, what failing it does. Where the file names something TripProof
#                   already tracks under another name, it is linked rather than left waiting.
#   4. Compare    - each one is matched against the rules already in force: what it replaces, and
#                   which current rules nothing in the file covers.
#   5. Load       - not done by a dry run. Rules are loaded as drafts; only an approved rule ever
#                   refuses a trip.
#
#   python -m app.cli import-requirements FILE [FILE ...] --dry-run --report out.json
#
# A dry run writes nothing to the database. It returns a report: ready, waiting (on a fact or an
# evidence type TripProof does not have yet, with why), refused, what each replaces, and orphans.
###################################################################################################
import html
import json
import re
import subprocess
from pathlib import Path

from sqlalchemy.engine import Connection

from app.db import rows

SCHEMA = Path(__file__).parent / "assets" / "requirements.schema.json"
APP = Path(__file__).parent

# Category in the file -> category in the engine. Federal motor carrier rules are the paid add-on.
CATEGORY = {"MEDICAID": "MEDICAID", "FEDERAL": "FEDERAL_NEMT", "STATE": "STATE_NEMT",
            "COMPANY": "COMPANY", "BROKER": "BROKER_PAYER", "CDL_CMV": "FMCSA_DOT"}
FMCSA_PARTS = re.compile(r"^49 CFR (382|383|387|390|391|392|393|395|396)\b")

# Renewal in the file -> the engine's recurrence.
RENEWAL = {"once": "once", "perhire": "perhire", "ondocument": "ondocument",
           "days": "days", "months": "months"}

# Evidence TripProof reads under a name of its own. A credential the file asks for that the engine
# already holds as something else is linked to that; it is the same proof.
CREDENTIAL_IS = {
    "FMCSA_DRIVER_APPLICATION": "signature:APPLICATION",
    "FMCSA_SAFETY_PERFORMANCE_HISTORY": "employerhistory",
    "FMCSA_ANNUAL_MVR_REVIEW": "annualreview",
    "FMCSA_ROAD_TEST_OR_EQUIVALENT": "roadtest",
    "FMCSA_MCS150_REGISTRATION": "mcs150",
    "DOT_SUPERVISOR_SUSPICION_TRAINING": "supervisortraining",
}
EXCLUSION_LIST = {"OIG_LEIE": "exclusioncheck:OIG_LEIE", "SAM": "exclusioncheck:SAM_EXCLUSIONS"}
DRUG_TEST = {"preemployment", "random", "postaccident", "followup"}

# A `needs` entry that names something TripProof already knows. Each resolves to a fact or an
# evidence source the engine has today; anything not here stays waiting.
NEED_IS = {
    # Operations questions (migration 409).
    "company.public_transit_authority": ("fact", {"fact": "company.public_transit_authority", "is": False}),
    "operation.ada_part37_covered": ("fact", {"fact": "operation.ada_part37_covered", "is": True}),
    "company.hipaa_covered_entity": ("fact", {"fact": "company.hipaa", "is": True}),
    "company.cra_employment_purpose": ("fact", {"fact": "company.cra", "is": True}),
    "driver.actual_bbp_occupational_exposure": ("fact", {"fact": "company.exposure", "is": True}),
    "company.medicaid_enrollment_required": ("fact", {"all": [{"fact": "company.medicaid", "is": True},
                                                              {"fact": "company.billsdirect", "is": True}]}),
    "company.medicaid_provider_agreement": ("fact", {"all": [{"fact": "company.medicaid", "is": True},
                                                             {"fact": "company.billsdirect", "is": True}]}),
    "reach.passenger_hos": ("fact", {"fact": "reach.fmcsr", "is": True}),
    "vehicle_open_unsafe_defects": ("evidence", "dvir"),
    "vehicle_current_safety_and_defect_status": ("evidence", "dvir"),
    "fmcsa_vehicle_maintenance_records": ("evidence", "maintenance"),
    "fmCSA_mcs150_status_and_biennial_update": ("evidence", "mcs150"),
    "company_supervisors_dot_training_completion": ("evidence", "supervisortraining"),
    "clearinghouse_annual_limited_full_resolution": ("evidence", "clearinghouse"),
    "clearinghouse_query_scope_result_and_consent": ("evidence", "report:CLEARINGHOUSE_PREEMP"),
    "i9_completed_verification": ("evidence", "signature:I9"),
    "fcra_standalone_disclosure": ("evidence", "signature:FCRA_AUTH"),
    "fmcsamedical_actual_expiration": ("evidence", "credential:DOT_MEDICAL_CARD"),
    "current_federal_program_exclusion_status": ("evidence", "exclusioncheck:OIG_LEIE"),
}


# Facts a file names that TripProof already knows under another name. `{jur}` is the rule's own
# state: a Georgia Medicaid rule reaches a company carrying Georgia Medicaid, and dispatch already
# judges each trip against the rules of the states it is in.
FACT_ALIASES = {
    "trip.medicaid_state": {"fact": "company.medicaidstates", "has": "{jur}"},
    "trip.uses_georgia_roads": {"fact": "company.operatingstates", "has": "{jur}"},
    "trip.operates_in_florida": {"fact": "company.operatingstates", "has": "{jur}"},
    "trip.crosses_state_line": {"fact": "operation.interstate", "is": True},
    "trip.wheelchair_passenger": {"fact": "vehicle.lift", "is": True},
    "operation.fl_14_90_applicable": {"fact": "company.fdot1490", "is": True},
    "company.39019T_applicability": {"fact": "reach.fmcsr", "is": True},
    "company.part382_designated_supervisors": {"fact": "reach.part382", "is": True},
    "company.part387_for_hire_covered": {"fact": "reach.authority", "is": True},
    "company.medicaid_disclosing_entity": {"all": [{"fact": "company.medicaid", "is": True},
                                                   {"fact": "company.billsdirect", "is": True}]},
    "company.npi_eligible": {"fact": "company.billsdirect", "is": True},
    # Operations questions (migration 417), each asked only where its state is carried.
    "operation.fl_ctc_coordinated": {"fact": "operation.fl_ctc_coordinated", "is": True},
    "company.contracted_through_transportation_coordinator": {"fact": "operation.fl_ctc_coordinated", "is": False},
    "company.fl_ahca_enrollment_required": {"fact": "company.fl_ahca_enrolled", "is": True},
    "company.fl_transportation_enrollment_specialty": {"fact": "company.fl_ahca_specialty_bond", "is": True},
    "company.fl_local_license_required": {"fact": "company.fl_local_license_required", "is": True},
    "company.fl_local_td_service_plan": {"fact": "company.fl_local_td_plan_rules", "is": True},
    "company.is_tnc_under_627748": {"fact": "company.fl_tnc", "is": True},
    "company.ga_passenger_carrier_certificate_required": {"fact": "company.ga_passenger_carrier", "is": True},
    "company.ga_broker_approved_alternate_training": {"fact": "company.ga_broker_alternate_training", "is": False},
    "company.ga_dhs_direct_transport_contract": {"fact": "company.ga_dhs_contract", "is": True},
    "company.fta_part655_covered": {"fact": "company.fta_part655", "is": True},
    "company.contracts_business_associates": {"fact": "company.business_associates", "is": True},
}

# A file's flag that a source still has to be checked by a person. Not a fact anything can answer:
# the rule loads as a draft carrying the flag, and the person approving it does the check.
CHECK_FIRST = {
    "ga_medicaid_current_manual_confirmed":
        "Quoted from the July 2022 Georgia NEMT manual. Confirm the wording against the October 2026 manual before approving.",
    "rule.ga_40_5_122_effective_date_verified":
        "Confirm the effective date of O.C.G.A. 40-5-122 before approving.",
    "ga_approved_mvr_source":
        "The 2022 manual names the Georgia State Patrol for the driving record; confirm the 2026 manual's accepted source before approving.",
    "company.ga_broker_training_refresh":
        "The manual sets no fixed refresher interval; set the renewal from the broker's own standard before approving.",
}

# Facts only TripProof cannot answer yet, for want of a feature: hours of service for transit buses,
# bus and taxicab classification, residency. A rule needing one waits.
CANNOT_YET = {
    "driver.florida_resident", "driver.projected_24h_driving_hours", "driver.projected_24h_on_duty_hours",
    "driver.seven_day_duty_hours_and_restart", "driver.last_qualifying_off_duty_period",
    "driver.part382_prior_testing_exception", "fleet.highest_passenger_capacity",
    "company.operates_cmv_seven_days", "company.part387_exception_or_transit_grant",
    "vehicle.is_taxicab", "vehicle.is_nonpublic_sector_bus", "vehicle.is_bus_or_truck",
    "vehicle.is_bus_with_pushout_windows_or_emergency_doors", "vehicle.passenger_endorsement_required",
    "driver.qualified_bus_vehicle_types", "vehicle.fl_pip_security_required",
    "vehicle.fl_insurance_proof_statute_applies",
}

# Decided on each trip - the member's eligibility, medical necessity, escorts and mode (the broker's
# call before the trip reaches the provider), or the driver's own conduct on the trip (load, seats,
# assistance at pickup). Neither is a standing requirement on a driver, vehicle or company file, so
# neither is loaded as one.
BROKER_DECIDES = "decided on each trip, not a standing requirement on the driver, vehicle or company file"


def _recorded(rid: str) -> str:
    """The recorded proof for one requirement: the office records it done, with the date and,
    where there is one, the document. A credential type of its own, named after the requirement."""
    return "credential:REC_" + re.sub(r"[^A-Z0-9]", "_", rid.upper())


# --------------------------------------------------------------------------------------------------
# 1. Shape
# --------------------------------------------------------------------------------------------------
def check_shape(doc: dict) -> list[str]:
    import jsonschema
    schema = json.loads(SCHEMA.read_text())
    v = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
    return [f'{"/".join(str(p) for p in e.absolute_path) or "(file)"}: {e.message}' for e in v.iter_errors(doc)]


# --------------------------------------------------------------------------------------------------
# 2. Citations
# --------------------------------------------------------------------------------------------------
def _fetch(url: str) -> str:
    """The page as text. State sources are not all UTF-8, and some are PDFs (a Medicaid handbook,
    a rule chapter): those are read for their text, so a quote from one can be checked too."""
    got = subprocess.run(["curl", "-sL", "--compressed", "-A", "Mozilla/5.0", "--max-time", "90", url],
                         capture_output=True).stdout
    # A Florida Administrative Code rule page is its history; the rule's text is the Word file it
    # links to first (the version in force).
    if "flrules.org/gateway/ruleno.asp" in url.lower():
        m = re.search(rb'href="(/gateway/readFile\.asp\?[^"]+)"', got)
        if m:
            return got.decode("cp1252", "replace") + " " + _fetch(
                "https://flrules.org" + html.unescape(m.group(1).decode()))
    if got[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        # A Word 97 file. Its text sits in the file as plain 8-bit or UTF-16 runs; both readings
        # are kept, and a quote is matched on its letters and digits, so the binary around it does
        # not matter.
        # Only the readable runs, and no angle brackets: a stray "<" in the binary would otherwise
        # be read as the start of a tag and take the text after it with it.
        readable = lambda t: re.sub(r"[^\x20-\x7e -ɏ‘-”\n]+", " ", t).replace("<", " ").replace(">", " ")  # noqa: E731
        return readable(got.decode("cp1252", "replace")) + " " + readable(got.decode("utf-16-le", "replace"))
    if got[:5] == b"%PDF-":
        try:
            import io
            from pypdf import PdfReader
            return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(got)).pages)
        except Exception:  # noqa: BLE001 - an unreadable PDF is "could not be fetched", not a crash
            return ""
    for enc in ("utf-8", "cp1252"):
        try:
            return got.decode(enc)
        except UnicodeDecodeError:
            continue
    return got.decode("latin-1")


def _official_url(url: str) -> str:
    """The machine-readable source for a citation link: eCFR's own API for a CFR section, the link
    itself for anything else."""
    m = re.search(r"ecfr\.gov/.*title-(\d+)/.*section-([0-9A-Za-z.]+)", url)
    if m:
        title, sec = m.group(1), m.group(2)
        return (f"https://www.ecfr.gov/api/versioner/v1/full/current/title-{title}.xml"
                f"?part={sec.split('.')[0]}&section={sec}").replace("/current/", f"/{_ecfr_date()}/")
    return url


_ECFR_DATE = None


def _ecfr_date() -> str:
    """The latest date eCFR has published title 1 through - the API takes a date, not "current"."""
    global _ECFR_DATE
    if _ECFR_DATE is None:
        try:
            got = json.loads(_fetch("https://www.ecfr.gov/api/versioner/v1/titles.json"))
            _ECFR_DATE = max(t.get("up_to_date_as_of") or "" for t in got.get("titles", []))
        except (ValueError, TypeError):
            _ECFR_DATE = ""
        _ECFR_DATE = _ECFR_DATE or "2026-10-01"
    return _ECFR_DATE


def _norm(t: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    for a, b in (("—", "-"), ("–", "-"), ("’", "'"), ("‘", "'"),
                 ("“", '"'), ("”", '"'), ("§", "")):
        t = t.replace(a, b)
    return re.sub(r"\s+", " ", t).strip().lower()


BLOCKED = "not checked: the official site refuses automated reading"
CHECK_BY_HAND = ("Citation not checked automatically: the official site refuses automated reading. "
                 "Check the quote against the source by hand before approving.")


def _across_a_break(want: str, flat: str) -> bool:
    """The quote, whole, but for one interruption of a few hundred characters - a PDF's running
    header or footer where the quoted sentence crosses a page."""
    if len(want) < 40:
        return False
    for cut in range(len(want) - 10, max(int(len(want) * 0.5), 20) - 1, -1):
        at = flat.find(want[:cut])
        if at >= 0:
            rest = want[cut:]
            return rest in flat[at + cut: at + cut + 400 + len(rest)]
    return False


def check_citations(reqs: list[dict]) -> dict[str, str]:
    """id -> "verified", or why not. A quote must appear word for word in the official text."""
    cache: dict[str, str] = {}
    out = {}
    for r in reqs:
        # The link must be the section the citation names: a quote that happens to appear in a
        # neighbouring section (387.33 for 387.33T) proves nothing about the one cited.
        cited = re.match(r"\s*\d+\s+CFR\s+([0-9A-Za-z.]+?)(?=\(|\s|$)", r["citation"])
        linked = re.search(r"section-([0-9A-Za-z.]+)", r["citation_url"])
        if cited and linked and cited.group(1).rstrip(".") != linked.group(1):
            out[r["id"]] = (f"the citation names section {cited.group(1).rstrip('.')} but the link "
                            f"points at section {linked.group(1)}")
            continue
        src = _official_url(r["citation_url"])
        if src not in cache:
            cache[src] = _norm(_fetch(src))
        page, quote = cache[src], _norm(r["citation_text"])
        flat, want = re.sub(r"[^a-z0-9]", "", page), re.sub(r"[^a-z0-9]", "", quote)
        if not page or (len(page) < 600 and re.search(r"\b(403|401|429)\b|forbidden|access denied", page)):
            # Some official sites (Georgia's rules site, Justia) refuse any automated reading. The
            # requirement is still loaded, as a draft, with the check left to the person approving it.
            out[r["id"]] = BLOCKED
        elif quote in page or want in flat:
            out[r["id"]] = "verified"
        elif _across_a_break(want, flat):
            out[r["id"]] = "verified (the quote runs across a page break)"
        else:
            out[r["id"]] = "the quoted text does not appear in the official text"
    return out


# --------------------------------------------------------------------------------------------------
# 3. Translate
# --------------------------------------------------------------------------------------------------
def _evidence(ev: dict, known: dict) -> tuple[str | None, str | None]:
    """(engine evidence source, or None) and why it is waiting, if it is."""
    t = ev["type"]
    if t == "license":
        return "license", None
    if t == "license_copy":
        return "licensecopy", None
    if t == "credential":
        code = ev["credential"]
        if code in CREDENTIAL_IS:
            return CREDENTIAL_IS[code], None
        if code in known["credentials"]:
            return f"credential:{code}", None
        # A document type is data: loading creates it, and the engine reads it like any other.
        return f"credential:{code}", None
    if t == "signature":
        return f"signature:{ev['document']}", None
    if t == "exclusion_check":
        return EXCLUSION_LIST[ev["list"]], None
    if t == "driving_record":
        return "mvr", None
    if t == "drug_test":
        if ev["reason"] in DRUG_TEST:
            return f"drugtest:{ev['reason']}", None
        return None, f"no evidence type yet for a {ev['reason']} drug test"
    if t == "company_role":
        if ev["role"] == "supervisor":
            return "supervisortraining", None
        return f"companyrole:{ev['role']}", None
    if t == "policy":
        if ev["policy"] in known["policies"]:
            return f"policy:{ev['policy']}", None
        return None, f"no policy template yet for {ev['policy']}"
    if t == "fact":
        fact = ev["fact"]
        if fact == "driver.age" and ev.get("gte") in (18, 21):
            return f"driverfact:driver.age{ev['gte']}", None
        if fact == "driver.prohibited" and ev.get("is") is False:
            return "prohibition", None
        if ev.get("is") is True:
            return f"driverfact:{fact}", None
        return None, f"no way yet to read {fact} as evidence"
    return None, f"new evidence type: {ev.get('describe') or t}"


def translate(r: dict, known: dict) -> dict:
    category = "FMCSA_DOT" if FMCSA_PARTS.match(r["citation"]) else CATEGORY[r["category"]]
    condition = r["applies_when"]
    jur = (r.get("jurisdiction") or "US").upper()
    waiting, linked, notes, setaside = [], [], [], None
    source, why = _evidence(r["evidence"], known)
    if r["evidence"]["type"] == "other":
        # Anything the file describes rather than names is a record the office keeps.
        source, why = _recorded(r["id"]), None
        linked.append(f"evidence -> recorded proof {source.split(':', 1)[1]}")
    if why:
        waiting.append(why)

    def require(cond):
        nonlocal condition
        condition = cond if condition is None else {"all": [condition, cond]}

    for n in r.get("needs") or []:
        name = n["name"]
        if name in FACT_ALIASES:
            cond = json.loads(json.dumps(FACT_ALIASES[name]).replace("{jur}", jur))
            linked.append(f"{name} -> {json.dumps(cond)}")
            require(cond)
            continue
        if name in CHECK_FIRST:
            notes.append(CHECK_FIRST[name])
            continue
        hit = NEED_IS.get(name)
        if hit:
            kind, what = hit
            linked.append(f'{name} -> {json.dumps(what) if kind == "fact" else what}')
            if kind == "fact":
                require(what)
            elif source is None or source != what:
                source = what
                waiting = [w for w in waiting if not w.startswith("new evidence type")
                           and not w.startswith("no way yet")]
            continue
        if n["kind"] == "fact" and name.startswith("trip."):
            setaside = setaside or f"{name}: {BROKER_DECIDES}"
            continue
        if n["kind"] == "fact" and name in CANNOT_YET:
            waiting.append(f"fact {name}: {n['why']}")
            continue
        # Whatever else the file says has to be established - a status, an inventory, a review of
        # the driver's history - is established by somebody looking and recording that they did.
        notes.append(f"Confirm: {n['why'].rstrip('.')}.")
        if not source:
            source = _recorded(r["id"])
            linked.append(f"{name} -> recorded proof {source.split(':', 1)[1]}")
            waiting = [w for w in waiting if not w.startswith("new evidence type")
                       and not w.startswith("no way yet") and not w.startswith("no policy template")]
    # A policy TripProof has no template for is the company's own document, filed under its name:
    # the engine reads a policy that has not been adopted as a document of the same code.
    if any(w.startswith("no policy template") for w in waiting):
        source = f"credential:{r['evidence']['policy']}"
        waiting = [w for w in waiting if not w.startswith("no policy template")]
        linked.append(f"policy {r['evidence']['policy']} -> the company's own document")
    programs = r["programs"]
    if programs and len(programs) > 1:
        # One program per rule in the engine: a rule several programs ask for reaches them all.
        notes.append(f"Asked by {', '.join(programs)}.")
        programs = None
    v = r["validity"]
    rule = {
        "code": r["id"], "qualificationcode": r["qualification"], "name": r["name"],
        "description": r["requirement_text"], "subject": r["subject"],
        "authoritycategory": category, "authority": r["authority"], "jurisdiction": r["jurisdiction"],
        "citation": r["citation"], "sourceurl": r["citation_url"],
        "applieswhen": condition, "program": programs[0] if programs else None,
        "evidencesource": source,
        "recurrence": RENEWAL[v["renewal"]],
        "recurrencedays": v.get("every") if v["renewal"] == "days" else None,
        "recurrencemonths": v.get("every") if v["renewal"] == "months" else None,
        "warndays": v.get("warn_days", 30),
        "duestage": r["due"], "duedays": r.get("due_within_days"),
        "gate": "hardstop" if r["on_failure"] == "block" else "deficiency",
        "blocking": 1 if r["on_failure"] == "block" else 0,
        "enforcement": "hr" if r["on_failure"] == "track" and r["subject"] == "driver" else "dispatch",
        "effectivefrom": r["effective_from"], "effectiveto": r.get("effective_to"),
        "legalreview": "draft",
        "note": " ".join(x for x in (*dict.fromkeys(notes), r.get("notes") or "") if x)[:512] or None,
    }
    # Hyphens, never em or en dashes, in anything TripProof shows.
    rule = {k: (v.replace("\u2014", "-").replace("\u2013", "-") if isinstance(v, str) else v)
            for k, v in rule.items()}
    return {"rule": rule, "waiting": waiting, "linked": linked, "setaside": setaside}


# --------------------------------------------------------------------------------------------------
# 4. Compare
# --------------------------------------------------------------------------------------------------
def _section(citation: str | None) -> str:
    """'49 CFR 391.11(b)(1)' -> '49 CFR 391.11'; '42 U.S.C. 1396a(a)(87)(B)' -> '42 U.S.C. 1396a'."""
    m = re.match(r"\s*(\d+\s+(?:CFR|U\.S\.C\.)\s+[0-9A-Za-z.]+?)(?=\(|;|\s|$)", citation or "")
    return m.group(1).rstrip(".") if m else (citation or "").strip()


def _paragraph(citation: str | None) -> str:
    """The first cited paragraph, spacing aside: '49 CFR 391.11(b)(5); ...' -> '49cfr391.11(b)(5)'."""
    return re.sub(r"\s+", "", (citation or "").split(";")[0]).lower()


def _coded_in_app(codes: set[str]) -> set[str]:
    """Rule codes the application refers to by name - each one is special handling in code that a
    replacement must keep or retire on purpose."""
    text = "\n".join(p.read_text(errors="ignore") for p in APP.rglob("*.py"))
    return {c for c in codes if f'"{c}"' in text or f"'{c}'" in text}


def compare(conn: Connection, translated: list[dict]) -> dict:
    # Only rules of the same jurisdictions as the file: a federal file says nothing about Georgia's
    # Medicaid manual, and must not be read as replacing it or leaving it orphaned.
    places = sorted({t["rule"]["jurisdiction"] for t in translated}) or ["US"]
    marks = ", ".join(f":j{i}" for i in range(len(places)))
    current = rows(conn, f"""
        SELECT recordid, code, name, subject, authoritycategory, evidencesource, citation,
               legalreview, recurrence, duestage, qualificationcode
        FROM compliancerules
        WHERE accountid IS NULL AND effectiveto IS NULL AND jurisdiction IN ({marks})
          AND authoritycategory IN ('MEDICAID', 'FEDERAL_NEMT', 'FMCSA_DOT', 'STATE_NEMT')
    """, **{f"j{i}": p for i, p in enumerate(places)})
    special = _coded_in_app({c["code"] for c in current})

    # Every plausible pairing, scored; then the best pairs taken first, each side used once. One
    # requirement replaces at most one rule and one rule is replaced at most once - two new
    # requirements both claiming the pre-employment driving record is a load that would end it twice.
    def score(r: dict, c: dict) -> int:
        if c["subject"] != r["subject"]:
            return 0
        same_proof = bool(r["evidencesource"]) and c["evidencesource"] == r["evidencesource"]
        same_text = bool(c["citation"]) and _paragraph(c["citation"]) == _paragraph(r["citation"])
        if not (same_proof or same_text):
            return 0
        return (4 * same_proof + 3 * same_text + (c["recurrence"] == r["recurrence"])
                + (c["duestage"] == r["duestage"]))
    pairs = sorted(((score(t["rule"], c), i, j) for i, t in enumerate(translated)
                    for j, c in enumerate(current)), reverse=True)
    taken_new, taken_old = set(), set()
    for t in translated:
        t["replaces"] = []
    for sc, i, j in pairs:
        if sc == 0 or i in taken_new or j in taken_old:
            continue
        c = current[j]
        translated[i]["replaces"] = [{"recordid": c["recordid"], "code": c["code"], "name": c["name"],
                                      "qualificationcode": c["qualificationcode"],
                                      "legalreview": c["legalreview"], "special": c["code"] in special}]
        taken_new.add(i)
        taken_old.add(j)
    orphans = [{k: v for k, v in {**c, "special": c["code"] in special}.items() if k != "recordid"}
               for j, c in enumerate(current) if j not in taken_old]
    return {"orphans": orphans}


# --------------------------------------------------------------------------------------------------
# 5. Load
# --------------------------------------------------------------------------------------------------
# Not yet in force. Every query that reads the rules in force asks `effectiveto IS NULL` or
# `effectiveto >= :day`, and neither is true of this date, so a staged rule is invisible to them.
STAGED_UNTIL = "1000-01-01"
# The engine's evidencekind, by the file's evidence type.
EVIDENCE_KIND = {"license": "document", "license_copy": "document", "credential": "document",
                 "signature": "attestation", "exclusion_check": "query", "driving_record": "record",
                 "drug_test": "test", "company_role": "person", "policy": "policy", "fact": "fact",
                 "other": "record"}
QUALIFICATION_AREA = {"DRV": "licensing", "BKG": "background", "TRN": "training", "MED": "medical",
                      "DAT": "drugalcohol", "EMP": "employment"}


def load(conn: Connection, report: dict, sources: dict[str, dict], by: str | None = None) -> dict:
    """Stage every ready requirement. Nothing reaches any account until it is approved."""
    from app.db import newid, run, row as one
    staged, skipped = [], []
    allotted: dict[str, str] = {}

    def qualification(t: dict, req: dict) -> str:
        """The catalog qualification this rule proves. A file's code is the file's own label: it is
        used only where TripProof does not already use it for something else. A rule replacing one
        in force proves what that one proved."""
        replaced = t["replaces"][0] if t["replaces"] else None
        if replaced and replaced.get("qualificationcode"):
            return replaced["qualificationcode"]
        # The same proof for the same subject is the same qualification, whatever rule asks for it:
        # a federal "valid license" and the State's are one row on the driver's file, two reasons.
        if t["rule"]["evidencesource"]:
            same = one(conn, """SELECT qualificationcode FROM compliancerules
                                WHERE accountid IS NULL AND effectiveto IS NULL AND subject = :s
                                  AND evidencesource = :e AND qualificationcode IS NOT NULL
                                ORDER BY sortorder LIMIT 1""",
                       s=t["rule"]["subject"], e=t["rule"]["evidencesource"])
            if same:
                return same["qualificationcode"]
        code = t["rule"]["qualificationcode"]
        if code in allotted:
            return allotted[code]
        held = one(conn, "SELECT name FROM qualificationcatalog WHERE code = :c", c=code)
        if held is None or held["name"].strip().lower() == req["name"].strip().lower():
            allotted[code] = code
            return code
        prefix = code.split("-")[0]
        top = one(conn, "SELECT MAX(CAST(SUBSTRING_INDEX(code, '-', -1) AS UNSIGNED)) AS n "
                        "FROM qualificationcatalog WHERE code LIKE :p", p=f"{prefix}-%")
        fresh = f"{prefix}-{max(900, (top or {}).get('n') or 0) + 1:03d}"
        allotted[code] = fresh
        return fresh

    for t in report["ready"]:
        r, req = t["rule"], sources[t["id"]]
        if one(conn, "SELECT 1 AS x FROM compliancerules WHERE sourceref = :s AND accountid IS NULL "
                     "AND (staged = 1 OR effectiveto IS NULL)", s=t["id"]):
            skipped.append(t["id"])
            continue
        r = {**r, "qualificationcode": qualification(t, req)}
        if not one(conn, "SELECT 1 AS x FROM qualificationcatalog WHERE code = :c", c=r["qualificationcode"]):
            run(conn, """INSERT INTO qualificationcatalog (code, name, area, subject, sortorder)
                         VALUES (:c, :n, :a, :s, 900)""",
                c=r["qualificationcode"], n=r["name"][:128],
                a=QUALIFICATION_AREA.get(r["qualificationcode"][:3], "licensing"), s=r["subject"])
        source = r["evidencesource"] or ""
        if source.startswith("credential:"):
            code = source.split(":", 1)[1]
            if not one(conn, "SELECT 1 AS x FROM credentialtypes WHERE code = :c AND accountid IS NULL", c=code):
                ev = req["evidence"]
                run(conn, """INSERT INTO credentialtypes (recordid, accountid, code, name, subject, active)
                             VALUES (:i, NULL, :c, :n, :s, 1)""",
                    i=newid(), c=code, n=(ev.get("credential_name") or r["name"]).replace("\u2014", "-").replace("\u2013", "-")[:128], s=r["subject"])
        replaces = t["replaces"][0] if t["replaces"] else None
        run(conn, """
            INSERT INTO compliancerules
              (recordid, accountid, code, qualificationcode, name, description, subject, evidencekind,
               authoritytype, authoritycategory, authority, jurisdiction, citation, sourceurl,
               applieswhen, program, evidencesource, recurrence, recurrencedays, recurrencemonths,
               warndays, duestage, duedays, gate, blocking, enforcement, legalreview,
               effectivefrom, effectiveto, supersedes, note, staged, sourceref, sortorder, added, addedby)
            VALUES
              (:id, NULL, :code, :q, :name, :description, :subject, :evidencekind,
               :authoritytype, :category, :authority, :jurisdiction, :citation, :sourceurl,
               :applieswhen, :program, :evidencesource, :recurrence, :recurrencedays, :recurrencemonths,
               :warndays, :duestage, :duedays, :gate, :blocking, :enforcement, 'draft',
               :effectivefrom, :staged_until, :supersedes, :note, 1, :ref, 900, UTC_TIMESTAMP(), :by)
        """, id=newid(), code=t["id"], q=r["qualificationcode"], name=r["name"][:160],
            evidencekind=EVIDENCE_KIND.get(req["evidence"]["type"], "record"),
            authoritytype=("contract" if r["authoritycategory"] == "BROKER_PAYER"
                           else "policy" if r["authoritycategory"] == "COMPANY"
                           else "statute" if "U.S.C." in r["citation"] else "regulation"),
            description=(r["description"] or "")[:1200], subject=r["subject"],
            category=r["authoritycategory"], authority=r["authority"][:96], jurisdiction=r["jurisdiction"],
            citation=r["citation"][:160], sourceurl=r["sourceurl"][:512],
            applieswhen=json.dumps(r["applieswhen"]) if r["applieswhen"] else None,
            program=r["program"], evidencesource=r["evidencesource"], recurrence=r["recurrence"],
            recurrencedays=r["recurrencedays"], recurrencemonths=r["recurrencemonths"],
            warndays=r["warndays"], duestage=r["duestage"], duedays=r["duedays"], gate=r["gate"],
            blocking=r["blocking"], enforcement=r["enforcement"], effectivefrom=r["effectivefrom"],
            staged_until=STAGED_UNTIL, supersedes=replaces["recordid"] if replaces else None,
            note=r["note"], ref=t["id"], by=by)
        staged.append({"id": t["id"], "replaces": replaces["code"] if replaces else None})
    return {"staged": staged, "already_staged": skipped}


def go_live(conn: Connection, recordid: str) -> dict:
    """Bring a staged rule into force, ending the rule it replaces in the same act. It takes over
    that rule's code, so everything that refers to the rule by name - and its version history -
    carries on unbroken."""
    from datetime import date
    from app.db import run, row as one
    r = one(conn, "SELECT recordid, code, supersedes FROM compliancerules WHERE recordid = :i AND staged = 1",
            i=recordid)
    if not r:
        return {"ok": False}
    code = r["code"]
    if r["supersedes"]:
        old = one(conn, "SELECT recordid, code FROM compliancerules WHERE recordid = :i AND effectiveto IS NULL",
                  i=r["supersedes"])
        if old:
            run(conn, "UPDATE compliancerules SET effectiveto = :d WHERE recordid = :i",
                d=date.today(), i=old["recordid"])
            code = old["code"]
    run(conn, "UPDATE compliancerules SET staged = 0, effectiveto = NULL, code = :c WHERE recordid = :i",
        c=code, i=recordid)
    return {"ok": True, "code": code}


# --------------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------------
def run_import(conn: Connection, paths: list[str], verify: bool = True) -> dict:
    docs, reqs, refused = [], [], []
    for p in paths:
        doc = json.loads(Path(p).read_text())
        errs = check_shape(doc)
        docs.append({"file": Path(p).name, "title": doc.get("title"), "requirements": len(doc.get("requirements", [])),
                     "shape_errors": errs})
        reqs += doc.get("requirements", []) if not errs else []
    # A state's files number their own rules (ST-DRV-004 in Florida and in Georgia), and the id
    # becomes the rule's code, so a state rule carries its state: FL-ST-DRV-004. Federal ids (US)
    # are already unique and stay as written.
    for r in reqs:
        jur = (r.get("jurisdiction") or "US").upper()
        if jur != "US" and not r["id"].startswith(f"{jur}-"):
            r["id"] = f"{jur}-{r['id']}"
    ids = [r["id"] for r in reqs]
    dupes = {i for i in ids if ids.count(i) > 1}
    for i in dupes:
        refused.append({"id": i, "why": "the same id appears more than once"})
    cited = check_citations(reqs) if verify else {r["id"]: "not checked" for r in reqs}
    known = {
        "credentials": {r["code"] for r in rows(conn, "SELECT code FROM credentialtypes WHERE active = 1")},
        "policies": {(r["evidencesource"] or "").split(":", 1)[1] for r in rows(conn, """
            SELECT DISTINCT evidencesource FROM compliancerules WHERE evidencesource LIKE 'policy:%'""")},
    }
    translated = []
    for r in reqs:
        if r["id"] in dupes:
            continue
        if not (cited[r["id"]].startswith("verified") or cited[r["id"]] in ("not checked", BLOCKED)):
            refused.append({"id": r["id"], "citation": r["citation"], "why": cited[r["id"]]})
            continue
        t = translate(r, known)
        if cited[r["id"]] == BLOCKED:
            t["rule"]["note"] = " ".join(x for x in (CHECK_BY_HAND, t["rule"].get("note")) if x)
        t["id"], t["citation_check"] = r["id"], cited[r["id"]]
        translated.append(t)
    setaside = [{"id": t["id"], "name": t["rule"]["name"], "why": t["setaside"]}
                for t in translated if t.get("setaside")]
    translated = [t for t in translated if not t.get("setaside")]
    compared = compare(conn, translated)
    ready = [t for t in translated if not t["waiting"]]
    waiting = [t for t in translated if t["waiting"]]
    new_credentials = sorted({t["rule"]["evidencesource"].split(":", 1)[1] for t in translated
                              if (t["rule"]["evidencesource"] or "").startswith("credential:")
                              and t["rule"]["evidencesource"].split(":", 1)[1] not in known["credentials"]})
    return {
        "sources": {r["id"]: r for r in reqs},
        "files": docs,
        "totals": {"requirements": len(reqs), "ready": len(ready), "waiting": len(waiting),
                   "setaside": len(setaside), "refused": len(refused), "orphans": len(compared["orphans"])},
        "ready": ready, "waiting": waiting, "setaside": setaside, "refused": refused,
        "orphans": compared["orphans"], "new_credential_types": new_credentials,
    }
