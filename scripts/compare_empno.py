"""工号生成方案对比实验（对齐 5.2 工号计数器集合：仅用于对比，不作生产来源）。

- 方案 A（生产）：MySQL 权威库序列 emp_seq + LAST_INSERT_ID 原子自增。
- 方案 B（实验）：MongoDB emp_no_counter 集合 findOneAndUpdate $inc 原子自增。
两方案在 10 线程并发下都能生成不重号，但按 A4 生产只能用权威库。
"""
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import config, db_mongo, db_mysql
from src.services.employee_service import _next_emp_no

THREADS = 10
PER_THREAD = 20


def mysql_worker(results, lock):
    local = []
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            for _ in range(PER_THREAD):
                local.append(_next_emp_no(cur))
        conn.commit()
    with lock:
        results.extend(local)


def mongo_worker(results, lock):
    coll = db_mongo.emp_no_counter()
    local = []
    for _ in range(PER_THREAD):
        r = coll.find_one_and_update(
            {"_id": "emp_no"}, {"$inc": {"current_max": 1}},
            return_document=True,  # AFTER
        )
        local.append(int(r["current_max"]))
    with lock:
        results.extend(local)


def run(label, worker_fn):
    results, lock = [], threading.Lock()
    t0 = time.time()
    ts = [threading.Thread(target=worker_fn, args=(results, lock)) for _ in range(THREADS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    dt = time.time() - t0
    total = THREADS * PER_THREAD
    uniq = len(set(results))
    print(f"[{label}] generated={len(results)} unique={uniq} (expected {total}) "
          f"distinct={uniq == total} elapsed={dt:.3f}s")
    return uniq == total


def reset():
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE emp_seq SET last_no=0 WHERE id=1")
    db_mongo.emp_no_counter().update_one({"_id": "emp_no"}, {"$set": {"current_max": 0}})


def main():
    reset()
    ok_mysql = run("MySQL 权威序列", mysql_worker)
    reset()
    ok_mongo = run("MongoDB 计数器（仅实验）", mongo_worker)
    reset()
    print("-" * 50)
    print(f"MySQL 方案并发唯一: {ok_mysql}  → 生产采用（A4）")
    print(f"Mongo 方案并发唯一: {ok_mongo}  → 仅对比实验，不作工号来源")
    if ok_mysql and ok_mongo:
        print("RESULT: PASS 两方案并发下均不重号")
        sys.exit(0)
    print("RESULT: FAIL")
    sys.exit(1)


if __name__ == "__main__":
    main()
