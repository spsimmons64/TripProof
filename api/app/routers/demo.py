###################################################################################################
# Reset Demo: the button in the demo company's own top bar. It wipes the demo and builds it again
# (app/demo.py), in a process of its own with nothing sent from it, and the screen asks how it is
# going until it is ready.
###################################################################################################
import os
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.engine import Connection

from app.db import get_conn, row, run
from app.security import account_admin, current_user

router = APIRouter(prefix="/api/demo", tags=["demo"])

QUIET = {"SMTP_HOST": "", "TWILIO_ACCOUNT_SID": "", "BANDWIDTH_CLIENT_ID": "", "FCM_CREDENTIALS": "",
         "BROKER_JOBS": "false", "ONCALL_TEXTS": "false", "PAY_SIMULATOR": "false"}


def _demo(conn: Connection, accountid: str) -> dict:
    held = row(conn, "SELECT demo, demostate, demoerror FROM accounts WHERE recordid = :a", a=accountid)
    if not held or not held["demo"]:
        raise HTTPException(404, "Not the demo company")
    return held


@router.post("/reset")
def reset(user: dict = Depends(account_admin), conn: Connection = Depends(get_conn)):
    held = _demo(conn, user["accountid"])
    if held["demostate"] == "building":
        return {"state": "building"}
    run(conn, "UPDATE accounts SET demostate = 'building', demoerror = NULL WHERE recordid = :a",
        a=user["accountid"])
    conn.commit()
    here = Path(__file__).resolve().parents[2]
    out = open(here.parent / "demo-reset.log", "ab")
    subprocess.Popen([sys.executable, "-m", "app.demo", "rebuild", user["accountid"]], cwd=here,
                     env={**os.environ, **QUIET}, stdout=out, stderr=subprocess.STDOUT,
                     start_new_session=True)
    return {"state": "building"}


@router.get("/status")
def status(user: dict = Depends(current_user), conn: Connection = Depends(get_conn)):
    held = _demo(conn, user["accountid"])
    return {"state": held["demostate"] or "ready", "error": held["demoerror"]}
