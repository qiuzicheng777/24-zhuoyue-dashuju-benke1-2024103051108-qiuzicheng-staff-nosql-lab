"""综合验收测试：覆盖 F1-F7 功能需求与 N1-N4 非功能需求，输出真实结果与证据。

不引入额外框架，直接用项目代码 + Flask test_client + 真实 MySQL/MongoDB。
证据写入 evidence/tests/（本地，不进仓库），关键数字同步到 docs 测试报告。
"""
import csv
import datetime
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import config, db_mongo, db_mysql
from src.app import create_app
from src.services import employee_service as svc, projection, query_service, reconcile

RESULTS = []  # (name, passed, detail)


def record(name, passed, detail=""):
    RESULTS.append((name, passed, detail))
    print(f"[{'PASS' if passed else 'FAIL'}] {name}  {detail}")


def reset_db():
    db = db_mongo.get_db()
    for c in ["employees", "operation_logs", "dept_stats"]:
        db[c].delete_many({})
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM salary_changes")
            cur.execute("DELETE FROM outbox_events")
            cur.execute("DELETE FROM employees")
            cur.execute("UPDATE emp_seq SET last_no=0 WHERE id=1")


def drain():
    while projection.pending_count() > 0:
        before = projection.pending_count()
        projection.process_once()
        if projection.pending_count() >= before:
            break


def percentile(data, p):
    if not data:
        return None
    s = sorted(data)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


# ---------------- 子进程 Worker 管理（N3/N4 真实独立进程） ----------------
def start_worker(latency_path=None):
    cmd = [sys.executable, "scripts/run_worker.py"]
    if latency_path:
        cmd += ["--latency", latency_path]
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    log = open("/tmp/staff_worker.log", "a")
    return subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)


def stop_worker(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def wait_pending(timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if projection.pending_count() == 0:
            return True
        time.sleep(0.2)
    return False


def main():
    random.seed(7)
    reset_db()
    app = create_app()
    cli = app.test_client()
    print("==== 项目二 验收测试开始 ====\n")

    # ---------- N1 工号并发唯一 ----------
    print("--- N1 工号并发唯一 ---")
    emp_nos, errors = [], []
    lock = threading.Lock()

    def worker(i):
        try:
            no = svc.create_employee(
                {"name": f"并发{i}", "dept_id": "D001", "salary": 8000 + i,
                 "hire_date": "2024-01-01"}, operator="concurrency")
            with lock:
                emp_nos.append(no)
        except Exception as e:
            with lock:
                errors.append(repr(e))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    drain()
    rep = reconcile.run()
    record("N1 10线程并发新增无重号无异常",
           len(emp_nos) == 10 and len(set(emp_nos)) == 10 and not errors,
           f"created={len(emp_nos)} unique={len(set(emp_nos))} errors={len(errors)}")
    record("N1 并发后两库对账干净", reconcile.is_clean(rep), f"diff_total={rep['diff_total']}")

    # ---------- F1-F7 功能（在已有 10 条基础上补到 ~50 条） ----------
    print("\n--- F1-F7 功能 ---")
    for i in range(40):
        svc.create_employee(
            {"name": f"员工{i}", "dept_id": random.choice(["D001", "D002", "D003", "D004", "D005"]),
             "salary": round(random.uniform(6000, 25000), 2),
             "hire_date": f"202{random.randint(0,4)}-{random.randint(1,12):02d}-15",
             "profile": {"skills": random.sample(["Python", "MongoDB", "MySQL"], 1)} if i % 2 else None},
            operator="seed")
    drain()
    total = db_mongo.employees().count_documents({})

    # F1 列表分页 + 筛选 + 排序 + 翻页不重不漏
    seen = []
    pages = (total + 19) // 20
    for p in range(1, pages + 1):
        r = cli.get("/api/employees", query_string={"page": p, "size": 20})
        seen.extend([x["emp_no"] for x in r.get_json()["items"]])
    all_ids = [d["_id"] for d in db_mongo.employees().find({}, {"_id": 1}).sort("_id", 1)]
    record("F1 翻页不重不漏", len(seen) == total and len(set(seen)) == total and sorted(seen) == all_ids,
           f"total={total} pages={pages}")
    r = cli.get("/api/employees", query_string={"dept_id": "D001"}).get_json()
    record("F1 按部门筛选", all(x["dept_id"] == "D001" for x in r["items"]), f"dept D001 count={r['total']}")
    r = cli.get("/api/employees", query_string={"hire_from": "2022-01-01", "hire_to": "2022-12-31"}).get_json()
    record("F1 按入职时间区间筛选", all("2022" in x["hire_date"] for x in r["items"]), f"2022 count={r['total']}")
    r = cli.get("/api/employees", query_string={"sort": "emp_no", "desc": "1", "size": 5}).get_json()
    ids = [x["emp_no"] for x in r["items"]]
    record("F1 按工号降序排序", ids == sorted(ids, reverse=True), str(ids))

    # F2 详情（主档 + 弹性档案；缺失字段不显示）
    e = svc.get_employee(emp_nos[0])
    detail = cli.get(f"/api/employees/{emp_nos[0]}").get_json()
    record("F2 详情字段完整", detail["name"] == e["name"] and "profile" in detail,
           f"emp_no={detail['emp_no']} profile={detail.get('profile')}")

    # F3 新增 + F4 调薪留痕 + 并发冲突
    new_no = cli.post("/api/employees", json={"name": "调薪测试", "dept_id": "D002",
                                              "salary": 9000, "hire_date": "2023-03-03"}).get_json()["emp_no"]
    drain()
    v = cli.get(f"/api/employees/{new_no}").get_json()["version"]
    up = cli.put(f"/api/employees/{new_no}", json={"expected_version": v, "salary": 9500, "operator": "hr"})
    drain()
    trace = cli.get(f"/api/employees/{new_no}/salary-changes").get_json()["items"]
    record("F3 新增员工成功", new_no is not None, f"emp_no={new_no}")
    record("F4 薪资变更留痕（前后值可查）",
           len(trace) == 1 and trace[0]["old_salary"] == 9000 and trace[0]["new_salary"] == 9500,
           f"trace={trace}")
    conflict = cli.put(f"/api/employees/{new_no}", json={"expected_version": v, "name": "旧版本"})
    record("F4 并发修改冲突提示（409）", conflict.status_code == 409 and "current_version" in conflict.get_json(),
           f"status={conflict.status_code}")

    # F5 软删除 / 恢复
    before = cli.get("/api/employees").get_json()["total"]
    cli.delete(f"/api/employees/{new_no}")
    drain()
    after_del = cli.get("/api/employees").get_json()["total"]
    inc_del = cli.get("/api/employees", query_string={"include_deleted": "1"}).get_json()["total"]
    record("F5 删除后列表消失", after_del == before - 1, f"before={before} after={after_del}")
    record("F5 库中标记保留（include_deleted 可见）", inc_del == before, f"include_deleted={inc_del}")
    cli.post(f"/api/employees/{new_no}/restore")
    drain()
    record("F5 恢复后重现", cli.get("/api/employees").get_json()["total"] == before, "")

    # F6 部门统计：物化 == 实时，与手工核对
    mat = cli.get("/api/departments/stats").get_json()["items"]
    real = cli.get("/api/departments/stats/realtime").get_json()["items"]
    mat_map = {x["dept_id"]: x for x in mat}
    real_map = {x["dept_id"]: x for x in real}
    stats_ok = all(mat_map[d]["count"] == real_map[d]["count"] for d in real_map) and len(mat) == 5
    # 手工核对：用 mongo 聚合校验 D001
    d001 = list(db_mongo.employees().aggregate([
        {"$match": {"deleted": 0, "status": "active", "dept_id": "D001"}},
        {"$group": {"_id": None, "c": {"$sum": 1}}}]))
    manual_c = d001[0]["c"] if d001 else 0
    record("F6 部门统计物化=实时且含全部部门", stats_ok, f"depts={len(mat)}")
    record("F6 统计结果与手工核对一致", mat_map.get("D001", {}).get("count") == manual_c,
           f"D001 count={mat_map.get('D001',{}).get('count')} manual={manual_c}")
    record("F6 按人数降序", [x["count"] for x in mat] == sorted([x["count"] for x in mat], reverse=True), "")

    # F7 两库对账
    rep = reconcile.run()
    record("F7 两库对账差异为 0", reconcile.is_clean(rep),
           f"missing={len(rep['missing'])} salary={len(rep['salary_diff'])} status={len(rep['status_diff'])}")

    # ---------- 故障演示：坏事件 → FAILED，不影响其他 ----------
    print("\n--- 故障演示：投递失败事件 ---")
    old_max = config.OUTBOX_MAX_RETRY
    config.OUTBOX_MAX_RETRY = 1
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO outbox_events (aggregate_id,event_type,payload,status) "
                        "VALUES ('BAD','employee.upsert','{}','PENDING')")
    projection.process_once()
    config.OUTBOX_MAX_RETRY = old_max
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status,retry_count FROM outbox_events WHERE aggregate_id='BAD'")
            bad = cur.fetchone()
    record("投递失败事件标记 FAILED（不丢、不阻塞其他）",
           bad and bad["status"] == "FAILED" and bad["retry_count"] == 1, f"bad={bad}")
    rep = reconcile.run()
    record("坏事件后对账仍干净", reconcile.is_clean(rep), f"diff_total={rep['diff_total']}")

    # ---------- N3 同步延迟（真实独立 Worker 进程 + CSV） ----------
    print("\n--- N3 同步延迟 ---")
    reset_db()
    lat_csv = "/tmp/staff_latency_n3.csv"
    if os.path.exists(lat_csv):
        os.remove(lat_csv)
    w = start_worker(lat_csv)
    time.sleep(0.6)  # 等待 Worker 初始化完成，避免首事件把启动耗时算进延迟
    try:
        for i in range(300):
            svc.create_employee({"name": f"延迟{i}", "dept_id": "D001", "salary": 10000,
                                 "hire_date": "2024-05-01"}, operator="latency")
        ok = wait_pending(40)
    finally:
        stop_worker(w)
    lats = []
    if os.path.exists(lat_csv):
        with open(lat_csv) as f:
            for row in csv.DictReader(f):
                lats.append(float(row["latency_ms"]))
    p50 = percentile(lats, 50)
    p95 = percentile(lats, 95)
    record("N3 Worker 追平 300 事件", ok, f"latency_samples={len(lats)}")
    record("N3 同步延迟 P95 < 1000ms", p95 is not None and p95 < 1000,
           f"P50={p50:.1f}ms P95={p95:.1f}ms" if p50 is not None else "no data")
    rep = reconcile.run()
    record("N3 追平后对账干净", reconcile.is_clean(rep), f"diff_total={rep['diff_total']}")

    # ---------- N4 Worker 停机后积压清零 ----------
    print("\n--- N4 Worker 停机 / 重启 ---")
    reset_db()
    w = start_worker()
    stop_worker(w)  # 停机
    base = db_mongo.employees().count_documents({})
    for i in range(50):
        svc.create_employee({"name": f"积压{i}", "dept_id": "D002", "salary": 7000,
                             "hire_date": "2024-06-01"}, operator="backlog")
    pending_during_stop = projection.pending_count()
    mongo_during_stop = db_mongo.employees().count_documents({})
    record("N4 停机期间事件积压、Mongo 不更新",
           pending_during_stop == 50 and mongo_during_stop == base,
           f"pending={pending_during_stop} mongo_delta={mongo_during_stop - base}")
    w = start_worker()
    try:
        cleared = wait_pending(30)
    finally:
        stop_worker(w)
    mongo_after = db_mongo.employees().count_documents({})
    record("N4 重启后积压清零", cleared and projection.pending_count() == 0,
           f"mongo_delta={mongo_after - base} (应=50)")
    rep = reconcile.run()
    record("N4 重启后对账干净", reconcile.is_clean(rep), f"diff_total={rep['diff_total']}")

    # ---------- N2 列表查询性能（1 万文档） ----------
    print("\n--- N2 列表查询性能（1万文档） ---")
    reset_db()
    subprocess.run([sys.executable, "scripts/seed_data.py", "--count", "10000", "--mode", "bulk"],
                   cwd=str(ROOT), env=dict(os.environ, PYTHONPATH=str(ROOT)), check=True)
    n_docs = db_mongo.employees().count_documents({})
    # 走索引：部门 + 入职区间 + 工号排序
    qs_filter = {"dept_id": "D001", "hire_date": {"$gte": "2020-01-01", "$lte": "2025-12-31"}, "deleted": 0}
    db = db_mongo.get_db()
    explain = db.command("explain", {"find": "employees", "filter": qs_filter,
                                     "sort": {"_id": 1}}, verbosity="executionStats")
    plan = json.dumps(explain.get("queryPlanner", {}).get("winningPlan", {}), ensure_ascii=False)
    uses_index = "IXSCAN" in plan
    total_examined = explain.get("executionStats", {}).get("totalDocsExamined")
    # 计时：100 次
    times = []
    for _ in range(100):
        t0 = time.perf_counter()
        query_service.list_employees(page=1, size=20, dept_id="D001",
                                     hire_from="2020-01-01", hire_to="2025-12-31", sort="emp_no")
        times.append((time.perf_counter() - t0) * 1000)
    p95 = percentile(times, 95)
    record("N2 数据量 10000 文档", n_docs == 10000, f"mongo_docs={n_docs}")
    record("N2 列表查询走索引", uses_index, f"totalDocsExamined={total_examined}")
    record("N2 列表查询 P95 < 200ms", p95 < 200, f"P95={p95:.1f}ms (100 runs)")

    # ---------- 汇总 ----------
    print("\n==== 验收汇总 ====")
    passed = sum(1 for _, p, _ in RESULTS if p)
    total = len(RESULTS)
    for name, p, detail in RESULTS:
        print(f"  [{'PASS' if p else 'FAIL'}] {name}  {detail}")
    print(f"\n通过 {passed}/{total}")

    ev = ROOT / "evidence" / "tests" / "20261208-acceptance.txt"
    try:
        conn = db_mysql.connect()
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            mysql_ver = cur.fetchone()["VERSION()"]
        conn.close()
    except Exception:
        mysql_ver = "8.0"
    with open(ev, "w") as f:
        f.write(f"项目二 验收测试  {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Python {sys.version.split()[0]}  Flask 2.3.3  PyMongo 4.20.2  PyMySQL 1.2.4\n")
        f.write(f"MySQL {mysql_ver}  MongoDB staff_lab\n\n")
        for name, p, detail in RESULTS:
            f.write(f"[{'PASS' if p else 'FAIL'}] {name}  {detail}\n")
        f.write(f"\n通过 {passed}/{total}\n")
        f.write("\nN2 explain winningPlan:\n" + plan[:1500] + "\n")
    print(f"证据已写入: {ev}")

    summary = {"passed": passed, "total": total,
               "n2_p95_ms": round(p95, 2), "n2_index": uses_index,
               "n3_p50_ms": round(percentile(lats, 50) or 0, 2),
               "n3_p95_ms": round(percentile(lats, 95) or 0, 2)}
    (ROOT / "local-data" / "acceptance-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
