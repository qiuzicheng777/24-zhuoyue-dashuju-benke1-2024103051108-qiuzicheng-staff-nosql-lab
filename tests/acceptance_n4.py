"""Actual 600-second Worker-down test. No sleep substitution or clock mocking."""
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import time
from datetime import datetime, timezone

from scripts.apply_schema import apply
from src import config, db_mongo
from src.services import employee_service as svc, projection, reconcile

ev = Path(os.environ["STAFF_EVIDENCE"])


def start(name):
    f = (ev / name).open("w", buffering=1)
    p = sp.Popen([sys.executable, "scripts/run_worker.py"], stdout=f, stderr=sp.STDOUT)
    f.close()
    end = time.monotonic() + 15
    while time.monotonic() < end:
        if "WORKER_READY" in (ev / name).read_text():
            return p
        assert p.poll() is None
        time.sleep(.05)
    p.terminate()
    p.wait()
    raise RuntimeError("Worker not ready")


def wait_done(n):
    end = time.monotonic() + 120
    while time.monotonic() < end:
        c = projection.counts()
        if c == {"PENDING": 0, "DONE": n, "FAILED": 0}:
            return
        assert c["FAILED"] == 0, c
        time.sleep(.15)
    raise RuntimeError("timeout waiting for DONE")


def now():
    return datetime.now(timezone.utc).isoformat()


config.require_isolated()
apply()
p = start("n4-worker-before.log")
try:
    svc.create_employee(dict(name="N4 baseline",dept_id="D002",salary="9000.00",hire_date="2024-01-01"))
    wait_done(1)
finally:
    p.terminate()
    assert p.wait(timeout=15) == 0
t0 = time.monotonic()
data = {"stop_confirmed_utc": now(), "stopped_pid":p.pid}
print("N4 ACTUAL_STOP_START", data["stop_confirmed_utc"], flush=True)
base = db_mongo.employees().count_documents({})
for i in range(50):
    svc.create_employee(dict(name=f"N4-{i:02}",dept_id="D002",salary="7000.00",hire_date="2024-01-01"))
checks=[]
def check_stopped():
    c = projection.counts()
    mongo_n = db_mongo.employees().count_documents({})
    assert p.poll() == 0 and c == {"PENDING":50,"DONE":1,"FAILED":0} and mongo_n == base
    checks.append({"utc":now(),"elapsed_seconds":round(time.monotonic()-t0,3),"counts":c,"mongo_count":mongo_n})
    print("N4 STILL_STOPPED", checks[-1], flush=True)
check_stopped()
for mark in (120, 240, 360, 480, 600):
    while time.monotonic()-t0 < mark:
        time.sleep(min(2, max(0, mark-(time.monotonic()-t0))))
    check_stopped()
data.update({"offline_seconds":time.monotonic()-t0, "restart_utc":now(), "checks":checks})
assert data["offline_seconds"] >= 600
t1=time.monotonic()
p=start("n4-worker-after.log")
try:
    wait_done(51)
    r=reconcile.run()
    stat=db_mongo.dept_stats().find_one({"_id":"D002"})
    outbox=projection.counts()
    logs=db_mongo.operation_logs().count_documents({})
    assert r["diff_total"] == 0 and r["mysql_count"] == r["mongo_count"] == 51
    assert logs == 51 and db_mongo.operation_logs().count_documents({"action":"create"}) == 51 and stat["count"] == 51
    assert all(str(stat[k]) == x for k,x in {"avg_salary":"7039.22","min_salary":"7000.00","max_salary":"9000.00"}.items())
    data.update({"catchup_seconds":time.monotonic()-t1,"caught_up_utc":now(),
                 "outbox":outbox,"employee_diffs":r["diff_total"],"employees":51,"logs":logs,
                 "report":{x:stat[x] for x in ("count","avg_salary","min_salary","max_salary")}})
finally:
    p.terminate()
    assert p.wait(timeout=15) == 0
(ev / "n4.json").write_text(json.dumps(data,indent=2))
print("PASS N4", json.dumps(data,ensure_ascii=False),flush=True)
