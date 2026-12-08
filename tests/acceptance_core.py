"""Independent functional, fault and performance checks against immutable isolated snapshots."""
import csv
import datetime as dt
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import statistics
import subprocess as sp
import sys
import threading
import time
from unittest.mock import patch

from bson.decimal128 import Decimal128
from scripts.apply_schema import apply
from scripts.compare_empno import compare
from scripts.rebuild_fixture import rebuild
from scripts.seed_data import seed_bulk
from src import config, db_mongo, db_mysql
from src.app import create_app
from src.services import employee_service as svc, projection as p, query_service as q, reconcile

E = Path(os.environ["STAFF_EVIDENCE"])
app = create_app()
cli = app.test_client()
DB = db_mongo.get_db()
M = DB.employees


def save(name, obj):
    (E / name).write_text(json.dumps(obj, ensure_ascii=False, default=str, indent=2))


def passed(label, details=""):
    print(f"PASS {label} {details}", flush=True)


def query(sql, params=()):
    with db_mysql.connect() as conn,conn.cursor() as c:
        c.execute(sql,params)
        return list(c.fetchall())


def event(emp):
    return query("SELECT * FROM outbox_events WHERE aggregate_id=%s ORDER BY event_id DESC LIMIT 1",(emp,))[0]


def once(checkpoint=None,batch=50):
    with p.worker_lock() as conn:
        return p.process_once(conn,batch,checkpoint)


def drain(timeout=35):
    end=time.monotonic()+timeout
    with p.worker_lock() as conn:
        while time.monotonic()<end:
            c=p.counts()
            assert not c["FAILED"],c
            if not c["PENDING"]:
                return
            if not p.process_once(conn)["done"]:
                time.sleep(.07)
    raise AssertionError(p.counts())


def worker(key, latency=False):
    path=E/f"{key}-worker.log"
    cmd=[sys.executable,"scripts/run_worker.py"]
    if latency:
        cmd.extend(["--latency",str(E/f"{key}-events.csv")])
    with path.open("w") as f:
        proc=sp.Popen(cmd,stdout=f,stderr=sp.STDOUT)
    until=time.monotonic()+12
    while time.monotonic()<until:
        if "WORKER_READY" in path.read_text():
            return proc
        assert proc.poll() is None, path.read_text()
        time.sleep(.05)
    proc.terminate()
    proc.wait(timeout=10)
    raise AssertionError("Worker did not become ready")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
    assert proc.wait(timeout=25)==0


def wait_done(proc, expected, timeout=100):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        c=p.counts()
        assert proc.poll() is None
        assert c["FAILED"]==0,c
        if c==dict(PENDING=0,DONE=expected,FAILED=0):
            return
        time.sleep(.1)
    raise AssertionError(p.counts())


def profile():
    return {"skills":["Python"],"projects":[{"name":"样本项目"}],"certificates":["样本证书"],"unused":None}


def employee(name="验收",dept="D001",salary="10000.00",date="2024-01-01",**more):
    return dict(name=name,dept_id=dept,salary=salary,hire_date=date,**more)


def api_get(path, **kwargs):
    r=cli.get(path,**kwargs)
    assert r.status_code==200,(path,r.status_code)
    return r.get_json()


def api_add(data):
    r=cli.post("/api/employees",json=data)
    assert r.status_code==201,r.get_json()
    return r.get_json()["emp_no"]


def exercise_schema():
    apply()
    apply()
    assert DB.operation_logs.index_information()["ttl_created_at"]["expireAfterSeconds"]==2592000
    index=DB.employees.index_information()
    assert index["dept_id_1_deleted_1"]["key"]==[("dept_id",1),("deleted",1)]
    assert index["name_1"]["key"]==[("name",1)] and "_id_" in index
    assert DB.dept_stats.count_documents({})==5 and DB.emp_no_counter.find_one({"_id":"emp_no"})["current_max"]==0
    assert DB.dept_stats.index_information()["report_order"]["key"]==[("count",-1),("_id",1)]
    meta=query("SELECT TABLE_NAME,ENGINE,TABLE_COLLATION FROM information_schema.TABLES"
               " WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME<>'fixture_guard'")
    assert len(meta)==5 and all(x["ENGINE"]=="InnoDB" and x["TABLE_COLLATION"].startswith("utf8mb4_") for x in meta)
    idx=query("SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,COLUMN_NAME,SEQ_IN_INDEX FROM information_schema.STATISTICS"
              " WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX")
    all_idx={}
    for x in idx: all_idx.setdefault((x["TABLE_NAME"],x["INDEX_NAME"]),[]).append(x["COLUMN_NAME"])
    assert all_idx[("departments","uk_dept_name")]==["name"]
    assert all_idx[("employees","PRIMARY")]==["emp_no"] and all_idx[("employees","idx_dept_status")]==["dept_id","status"]
    assert all_idx[("salary_changes","idx_emp_time")]==["emp_no","changed_at"]
    assert all_idx[("outbox_events","idx_status_event")]==["status","event_id"]
    fk=query("SELECT REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=DATABASE()"
             " AND TABLE_NAME='employees' AND COLUMN_NAME='dept_id'")
    assert fk==[{"REFERENCED_TABLE_NAME":"departments"}]
    save("schemas.json",{"mysql_tables":meta,"mysql_indexes":idx,"mongo_indexes":{n:DB[n].index_information()
         for n in ("employees","dept_stats","operation_logs","emp_no_counter")}})
    # Also exercise the shipped JS installer against the same isolated server.
    r=sp.run(["/opt/homebrew/bin/mongosh","--norc","--quiet",config.MONGODB_URI.replace("/?","/"+config.MONGODB_DATABASE+"?"),
              "sql/02_indexes_mongo.js"],capture_output=True,text=True,timeout=20,
             env=dict(os.environ,HOME=str(E),MONGOSH_DISABLE_TELEMETRY="1"))
    assert r.returncode==0,r.stderr
    passed("D2 indexes/DDL on empty fixture and repeated initialization")


def faults_tx_and_f1_f7():
    before=query("SELECT last_no FROM emp_seq")[0]["last_no"]
    original=svc._write_event
    def fail_after_event(*a,**kw):
        original(*a,**kw)
        raise RuntimeError("injected after event INSERT")
    with patch.object(svc,"_write_event",fail_after_event):
        r=cli.post("/api/employees",json=employee())
        assert r.status_code==500
    assert query("SELECT last_no FROM emp_seq")[0]["last_no"]==before
    assert query("SELECT emp_no FROM employees")==[] and p.counts()==dict(PENDING=0,DONE=0,FAILED=0) and M.count_documents({})==0
    primary=api_add(employee("目标",salary="9500.11",profile=profile()))
    assert M.count_documents({})==0 and p.counts()["PENDING"]==1
    start=svc.get_employee(primary)
    with patch.object(svc,"_write_event",fail_after_event):
        assert cli.put(f"/api/employees/{primary}",json=dict(expected_version=1,salary="9700.33")).status_code==500
    assert svc.get_employee(primary)==start
    assert query("SELECT * FROM salary_changes")==[] and p.counts()["PENDING"]==1
    passed("A1/A5 rollback includes sequence, employee, salary and inserted Outbox event")
    for bogus in (employee(emp_no="forged"),employee(salary2="bogus"),employee(operator="forged"),
                  employee(salary=1)|{"salary":"1.001"},employee()|{"salary":"NaN"},employee()|{"name":[]}):
        assert cli.post("/api/employees",json=bogus).status_code==400
    gate=threading.Barrier(10,timeout=15)
    def new(i):
        gate.wait()
        with app.test_client() as c:
            r=c.post("/api/employees",json=employee(f"并发{i}","D002","1000.12"))
            return r.status_code,r.get_json()["emp_no"]
    with ThreadPoolExecutor(10) as pool:
        new_rows=list(pool.map(new,range(10)))
    assert all(code==201 for code,_ in new_rows) and len({x[1] for x in new_rows})==10
    passed("F3/N1 10 HTTP requests with simultaneous start and distinct MySQL identifiers",new_rows)
    for i in range(25):
        api_add(employee(f"子集{i}","D001","2000.01","2023-12-31" if i%5==0 else "2024-12-31"))
    expect=[r["emp_no"] for r in query("SELECT emp_no FROM employees WHERE dept_id='D001' AND hire_date BETWEEN '2024-01-01' AND '2024-12-31' ORDER BY emp_no DESC")]
    drain()
    assert len(expect)==21
    args=dict(dept_id="D001",hire_from="2024-01-01",hire_to="2024-12-31",desc=1)
    first=api_get("/api/employees",query_string=args)
    second=api_get("/api/employees",query_string=args|dict(page=2))
    assert first["total"]==second["total"]==len(expect) and first["size"]==20
    assert [r["emp_no"] for r in first["items"]+second["items"]]==expect
    for x in (dict(size=-1),dict(page="x"),dict(sort="salary"),dict(hire_from="2024-02-30"),dict(hire_to="2020-01-01",hire_from="2024-01-01")):
        assert cli.get("/api/employees",query_string=x).status_code==400
    passed("F1 combined predicates, default 20, no missing or duplicated IDs")
    info=api_get(f"/api/employees/{primary}")
    assert {"name","dept_id","emp_no","hire_date","salary","status","profile"}<=info.keys()
    assert info["profile"]=={k:v for k,v in profile().items() if k!="unused"}
    assert "profile" not in api_get("/api/employees/"+new_rows[0][1])
    passed("F2 complete API detail, all three profile categories and empty fields omitted")
    gate=threading.Barrier(2,timeout=15)
    def change(v):
        gate.wait()
        with app.test_client() as c:
            return c.put(f"/api/employees/{primary}",json=dict(expected_version=1,salary=v)).status_code
    with ThreadPoolExecutor(2) as pool:
        codes=list(pool.map(change,["9501.27","9502.39"]))
    assert sorted(codes)==[200,409],codes
    after=svc.get_employee(primary)
    trace=api_get(f"/api/employees/{primary}/salary-changes")["items"]
    assert len(trace)==1 and trace[0]["old_salary"]=="9500.11" and trace[0]["new_salary"]==after["salary"]
    assert trace[0]["operator"]=="local-demo" and len(query("SELECT event_id FROM outbox_events WHERE aggregate_id=%s",(primary,)))==2
    assert cli.put(f"/api/employees/{primary}",json=dict(expected_version=after["version"],salary="10.001")).status_code==400
    drain()
    assert cli.delete(f"/api/employees/{primary}").status_code==200
    drain()
    assert cli.get(f"/api/employees/{primary}").status_code==404
    assert primary not in [r["emp_no"] for r in api_get("/api/employees",query_string={"size":100})["items"]]
    assert svc.get_employee(primary)["deleted"]==M.find_one({"_id":primary})["deleted"]==1
    assert cli.put(f"/api/employees/{primary}",json=dict(expected_version=3,salary="100.00")).status_code==409
    assert cli.post(f"/api/employees/{primary}/restore").status_code==200
    drain()
    assert api_get(f"/api/employees/{primary}")["salary"]==after["salary"]
    for state in ["resigned","active"]:
        v=svc.get_employee(primary)["version"]
        assert cli.put(f"/api/employees/{primary}",json=dict(expected_version=v,status=state)).status_code==200
        drain()
        assert M.find_one({"_id":primary})["status"]==state
    passed("F4/F5 parallel 200/409, one exact salary trace, soft deletion/restoration, resign/reinstate")
    return primary


def fault_projection():
    before_total=p.counts()["DONE"]
    a=svc.create_employee(employee("退避 A","D002"))
    e1=event(a)["event_id"]
    svc.update_employee(a,{"dept_id":"D003","salary":"11500.21"},"test",1)
    e2=event(a)["event_id"]
    b=svc.create_employee(employee("独立 B","D005"))
    e3=event(b)["event_id"]
    def one_fault(stage,ev):
        if ev["event_id"]==e1 and stage=="employee":
            raise RuntimeError("injected after employee before audit log")
    with patch.object(config,"OUTBOX_RETRY_BACKOFF",2):
        attempted=once(one_fault,batch=1)
    assert attempted["retried"]==1 and M.find_one({"_id":a})["last_event_id"]==e1
    assert DB.operation_logs.find_one({"_id":e1}) is None and reconcile.run()["state"]=="SYNCING"
    assert once(batch=1)["done"][0]["event_id"]==e3
    assert event(a)["event_id"]==e2 and event(a)["status"]=="PENDING"
    assert not once(batch=1)["done"]
    drain()
    assert [x["_id"] for x in DB.operation_logs.find({"emp_no":a}).sort("_id",1)]==[e1,e2]
    assert svc.get_employee(a)["version"]==M.find_one({"_id":a})["version"]==2
    save("fault-order.json",{"failed_then_retried":e1,"blocked_successor":e2,
          "independent_finished_while_blocked":e3,"done_before":before_total,"done_after":p.counts()["DONE"]})
    passed("A2 ordered across batches; partial projection retries; different aggregate progresses")

    killed=svc.create_employee(employee("真实进程崩溃","D004"))
    eid=event(killed)["event_id"]
    proc=sp.run([sys.executable,"-u",__file__,"kill-after-log",str(eid)],text=True,capture_output=True,timeout=20)
    (E/"fault-process.log").write_text(proc.stdout+proc.stderr+f"exit={proc.returncode}\n")
    assert proc.returncode==93 and event(killed)["status"]=="PENDING"
    assert DB.operation_logs.count_documents({"_id":eid})==1
    # Starting a second consumer must fail while lock is held.
    with p.worker_lock():
        busy=sp.run([sys.executable,"scripts/run_worker.py","--once"],text=True,capture_output=True,timeout=10)
        assert busy.returncode==3 and "WORKER_BUSY" in busy.stderr
    with (E/"fault-process.log").open("a") as f: f.write(busy.stderr)
    proc=worker("crash-restart")
    try: wait_done(proc,before_total+4)
    finally: stop(proc)
    stable=M.find_one({"_id":killed})
    audit=DB.operation_logs.find_one({"_id":eid})
    with p.worker_lock():
        p.project(event(killed))
    assert stable==M.find_one({"_id":killed}) and audit==DB.operation_logs.find_one({"_id":eid})
    passed("S1/H1 actual process death, restart, duplicate audit upsert, lock refusal")

    failed=svc.create_employee(employee("待重放","D003"))
    bad=event(failed)["event_id"]
    svc.update_employee(failed,{"status":"resigned"},"test",1)
    later=event(failed)["event_id"]
    def block(stage,ev):
        if ev["event_id"]==bad and stage=="stats":
            raise OSError("simulated external projection error")
    with patch.object(config,"OUTBOX_MAX_RETRY",2),patch.object(config,"OUTBOX_RETRY_BACKOFF",1):
        assert once(block)["retried"]==1 and event(failed)["status"]=="PENDING"
        until=time.monotonic()+4
        while time.monotonic()<until:
            if once(block)["failed"]: break
            time.sleep(.05)
    assert p.counts()["FAILED"]==1 and reconcile.run()["state"]=="FAILED_EVENTS"
    assert event(failed)["event_id"]==later and event(failed)["status"]=="PENDING"
    assert not once()["done"]
    replay=sp.run([sys.executable,"scripts/replay_failed.py","--target",config.MYSQL["database"],
                   "--event-id",str(bad),"--confirm-replay",str(bad)],capture_output=True,text=True,timeout=10)
    assert replay.returncode==0,replay.stderr
    drain()
    assert DB.operation_logs.count_documents({"_id":{"$in":[bad,later]}})==2
    assert M.find_one({"_id":failed})["status"]=="resigned"
    save("failure-replay.json",{"failed_id":bad,"successor":later,"replay_stdout":replay.stdout,"outbox":p.counts()})
    passed("H2 retry ceiling, terminal failure, same-employee quarantine, controlled requeue")


def exact_report():
    rows=query("SELECT dept_id,salary FROM employees WHERE deleted=0 AND status='active'")
    expected={}
    for dept in query("SELECT dept_id FROM departments"):
        did=dept["dept_id"]
        ss=[r["salary"] for r in rows if r["dept_id"]==did]
        fmt=lambda x:format(x.quantize(Decimal(".01"),rounding=ROUND_HALF_UP),".2f")
        expected[did]=dict(count=len(ss),avg_salary=fmt(sum(ss)/len(ss)) if ss else None,
                           min_salary=fmt(min(ss)) if ss else None,max_salary=fmt(max(ss)) if ss else None)
    return expected


def report_and_reconcile(primary):
    expected=exact_report()
    report={}
    with patch.object(db_mysql,"connect",side_effect=AssertionError("report tried to access MySQL")):
        for endpoint in ("stats","stats/realtime"):
            samples=[]
            for _ in range(20):
                start=time.perf_counter_ns()
                docs=api_get("/api/departments/"+endpoint)["items"]
                samples.append((time.perf_counter_ns()-start)/1e6)
                assert [r["count"] for r in docs]==sorted([v["count"] for v in docs],reverse=True)
                assert {r["dept_id"]:{key:r[key] for key in expected[r["dept_id"]]} for r in docs}==expected
                if endpoint=="stats": assert all("refreshed_at" in x for x in docs)
            report[endpoint]={"times_ms":samples,"p95_ms":pct(samples,.95)}
    save("report.json",{"authoritative_expected":expected,"times":report})
    passed("F6 Mongo-only reports, all four metrics independently verified", {k:v["p95_ms"] for k,v in report.items()})
    assert reconcile.is_clean(reconcile.run())
    original=M.find_one({"_id":primary})
    M.update_one({"_id":primary},{"$unset":{"salary":"","deleted":""},"$set":{"version":-1}})
    r=reconcile.run()
    assert r["state"]=="DIRTY" and r["salary_diff"] and r["status_diff"] and r["field_diff"]
    M.delete_one({"_id":primary})
    M.insert_one({**original,"_id":"EXTRA-FIXTURE"})
    r2=reconcile.run()
    assert primary in r2["missing"] and "EXTRA-FIXTURE" in r2["extra"]
    M.delete_one({"_id":"EXTRA-FIXTURE"})
    M.insert_one(original)
    assert reconcile.is_clean(reconcile.run())
    statuses=p.counts()
    log_n=DB.operation_logs.count_documents({})
    assert rebuild()==statuses["DONE"]
    assert p.counts()==statuses and DB.operation_logs.count_documents({})==log_n
    assert reconcile.is_clean(reconcile.run())
    save("reconcile-faults.json",{"field_faults":r,"missing_extra":r2,"clean":reconcile.run()})
    passed("F7 field/record errors detected, read-only reconcile, isolated rebuild preserves statuses/audit")


def pct(data,pct):
    s=sorted(data)
    k=(len(s)-1)*pct
    lo,hi=math.floor(k),math.ceil(k)
    return s[lo]+(s[hi]-s[lo])*(k-lo)


def latency():
    old=p.counts()["DONE"]
    lower=query("SELECT COALESCE(MAX(event_id),0) n FROM outbox_events")[0]["n"]
    proc=worker("n3",latency=True)
    try:
        t0=time.monotonic()
        for i in range(300):
            svc.create_employee(employee(f"N3-{i:03}",f"D{(i%5)+1:03}","12345.67"))
            end=t0+(i+1)*.01
            if end>time.monotonic(): time.sleep(end-time.monotonic())
        span=time.monotonic()-t0
        wait_done(proc,old+300)
    finally: stop(proc)
    a=list(csv.DictReader((E/"n3-events.csv").open()))
    truth=query("SELECT event_id,created_at,completed_at,TIMESTAMPDIFF(MICROSECOND,created_at,completed_at) delay_us,"
                "status FROM outbox_events WHERE event_id>%s ORDER BY event_id",(lower,))
    assert len(a)==len(truth)==300 and len({x["event_id"] for x in a})==300
    assert {int(x["event_id"]):int(x["delay_us"]) for x in a}=={x["event_id"]:x["delay_us"] for x in truth}
    assert all(x["status"]=="DONE" and x["delay_us"]>=0 for x in truth)
    ms=[x["delay_us"]/1000 for x in truth]
    outcome=dict(n=len(ms),P50_ms=pct(ms,.5),P95_ms=pct(ms,.95),max_ms=max(ms),over_1000=sum(x>1000 for x in ms),
                 write_seconds=span,sql_poll_seconds=config.OUTBOX_POLL_INTERVAL,clock="MySQL UTC DATETIME(6), created_at to post-projection acknowledgement")
    save("n3.json",outcome)
    print("N3 eligibility:",outcome,flush=True)
    return outcome["P95_ms"]<=1000


def plans_node(x):
    if isinstance(x,dict):
        if "stage" in x: yield x
        for item in x.values(): yield from plans_node(item)
    if isinstance(x,list):
        for item in x: yield from plans_node(item)


def n2():
    old=p.counts()["DONE"]
    n0=M.count_documents({})
    amount=10000-n0
    seed_bulk(amount)
    begin=time.monotonic()
    proc=worker("n2")
    try: wait_done(proc,old+amount,timeout=440)
    finally: stop(proc)
    assert M.count_documents({})==10000
    args=dict(dept_id="D001",hire_from="2022-02-01",hire_to="2023-02-01")
    evidence={}
    for pg in (1,10):
        flt,order,skip,limit=q.list_shape(page=pg,**args)
        def explain(hint=None):
            cmd={"find":"employees","filter":flt,"sort":order,"skip":skip,"limit":limit}
            if hint: cmd["hint"]=hint
            return DB.command("explain",cmd,verbosity="executionStats")
        best=explain()
        forced=explain("_id_")
        compound=explain("list_dept_deleted_emp_date")
        count=DB.command("explain",{"aggregate":"employees","pipeline":[{"$match":flt},{"$group":{"_id":1,"n":{"$sum":1}}}],"cursor":{}},verbosity="executionStats")
        scans=[x.get("stage") for x in plans_node(best["queryPlanner"]["winningPlan"])]
        assert "IXSCAN" in scans
        ms=[]
        for _ in range(100):
            t=time.perf_counter_ns()
            response=api_get("/api/employees",query_string=args|dict(page=pg))
            ms.append((time.perf_counter_ns()-t)/1e6)
            assert len(response["items"])==20 and response["total"]>pg*20
        evidence[str(pg)]={"filter":flt,"skip":skip,"limit":limit,"auto":best,"id_index":forced,"compound_index":compound,
                           "count":count,"http_test_client_ms":ms,"p95_ms":pct(ms,.95)}
    save("n2-explains-and-samples.json",evidence)
    result={k:{"p95_ms":v["p95_ms"],"winning_docs":v["auto"]["executionStats"]["totalDocsExamined"],
               "id_docs":v["id_index"]["executionStats"]["totalDocsExamined"],
               "compound_docs":v["compound_index"]["executionStats"]["totalDocsExamined"],
               "count_docs":v["count"]["executionStats"]["totalDocsExamined"]} for k,v in evidence.items()}
    save("n2.json",dict(document_count=10000,fixture_projection_seconds=time.monotonic()-begin,pages=result))
    print("N2 eligibility:",result,flush=True)
    return all(v["p95_ms"]<=200 for v in result.values())


def final_integrity():
    rep=reconcile.run()
    assert reconcile.is_clean(rep) and rep["mysql_count"]==rep["mongo_count"]==10000
    states=p.counts()
    logs={x["_id"] for x in DB.operation_logs.find({},{"_id":1})}
    done=query("SELECT event_id FROM outbox_events WHERE status='DONE'")
    assert states["PENDING"]==states["FAILED"]==0 and states["DONE"]==len(logs) and logs=={x["event_id"] for x in done}
    expected=exact_report()
    got={r["dept_id"]:{k:r[k] for k in expected[r["dept_id"]]} for r in q.department_stats()}
    assert got==expected
    save("integrity-final.json",dict(reconciliation=rep,outbox=states,logs=len(logs),report=got))
    passed("FINAL expected events fully accounted, no pending/failed, exact journals/reports")


def main():
    config.require_isolated()
    if len(sys.argv)>1:
        assert sys.argv[1]=="kill-after-log"
        target=int(sys.argv[2])
        def crash(stage,ev):
            if ev["event_id"]==target and stage=="log":
                print(f"INJECT_PROCESS_EXIT event_id={target} point=after_log_before_stats_and_ack",flush=True)
                os._exit(93)
        once(crash)
        raise AssertionError("fault injection not reached")
    exercise_schema()
    primary=faults_tx_and_f1_f7()
    fault_projection()
    report_and_reconcile(primary)
    save("counter-comparison.json",compare())
    n3=latency()
    n2_ok=n2()
    final_integrity()
    save("checks.json",{"A1_A5_workflow":True,"F1_F7_API":True,"N1":True,"N2":n2_ok,"N3":n3})
    return 0 if n3 and n2_ok else 1


if __name__=="__main__":
    sys.exit(main())
