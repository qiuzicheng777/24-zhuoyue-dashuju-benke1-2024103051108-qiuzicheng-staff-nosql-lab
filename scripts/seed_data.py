"""生成演示 / 性能测试用员工数据，并经 Outbox 投影到 MongoDB。

用法：
  .venv/bin/python scripts/seed_data.py --count 10000 --mode bulk --drain
  .venv/bin/python scripts/seed_data.py --count 100 --mode service   # 走真实创建路径
"""
import argparse
import datetime
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import config, db_mysql, db_mongo
from src.services import employee_service as svc, projection

DEPT_IDS = ["D001", "D002", "D003", "D004", "D005"]
SURNAMES = list("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜")
GIVEN = ["伟", "芳", "娜", "敏", "静", "丽", "强", "磊", "军", "洋", "勇", "艳", "杰", "娟", "涛", "明", "超", "秀英", "霞", "平"]


def _rand_name():
    return random.choice(SURNAMES) + random.choice(GIVEN)


def _rand_profile():
    if random.random() < 0.5:
        return {"skills": random.sample(["Python", "Java", "MySQL", "MongoDB", "Redis", "Flask"], random.randint(1, 3))}
    return None


def _gen_rows(n):
    rows = []
    for _ in range(n):
        rows.append({
            "name": _rand_name(),
            "dept_id": random.choice(DEPT_IDS),
            "salary": round(random.uniform(5000, 30000), 2),
            "hire_date": datetime.date(2020, 1, 1) + datetime.timedelta(days=random.randint(0, 365 * 5)),
            "status": "resigned" if random.random() < 0.1 else "active",
            "profile": _rand_profile(),
        })
    return rows


def seed_service(n):
    created = 0
    for r in _gen_rows(n):
        svc.create_employee({
            "name": r["name"], "dept_id": r["dept_id"], "salary": r["salary"],
            "hire_date": str(r["hire_date"]), "profile": r["profile"],
        }, operator="seed")
        created += 1
    return created


def seed_bulk(n):
    """批量预留工号 → 批量写员工 + 批量写 Outbox（仍走事件投影，保证同步路径真实）。"""
    rows = _gen_rows(n)
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE emp_seq SET last_no = LAST_INSERT_ID(last_no + %s) WHERE id=1", (n,))
            cur.execute("SELECT LAST_INSERT_ID() AS n")
            end = cur.fetchone()["n"]
            start = end - n + 1
            cur.execute("SELECT dept_id, name FROM departments")
            dept_names = {r["dept_id"]: r["name"] for r in cur.fetchall()}

            emp_args, evt_args = [], []
            for i, r in enumerate(rows):
                emp_no = f"{config.EMP_NO_PREFIX}{start + i:06d}"
                profile_json = json.dumps(r["profile"], ensure_ascii=False) if r["profile"] else None
                emp_args.append((emp_no, r["name"], r["dept_id"], r["salary"], str(r["hire_date"]), r["status"], 0, profile_json, 1))
                payload = {
                    "emp_no": emp_no, "name": r["name"], "dept_id": r["dept_id"],
                    "dept_name": dept_names[r["dept_id"]], "salary": float(r["salary"]),
                    "hire_date": str(r["hire_date"]), "status": r["status"], "deleted": 0,
                    "profile": r["profile"], "version": 1,
                    "op": {"action": "create", "operator": "seed", "before": None,
                           "after": None, "at": datetime.datetime.now().isoformat(timespec="seconds")},
                }
                evt_args.append((emp_no, "employee.upsert", json.dumps(payload, ensure_ascii=False)))
            cur.executemany(
                "INSERT INTO employees (emp_no,name,dept_id,salary,hire_date,status,deleted,profile,version) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", emp_args,
            )
            cur.executemany(
                "INSERT INTO outbox_events (aggregate_id,event_type,payload,status) VALUES (%s,%s,%s,'PENDING')",
                evt_args,
            )
    return n


def drain():
    with projection.bulk_mode():
        while projection.pending_count() > 0:
            before = projection.pending_count()
            projection.process_once()
            if projection.pending_count() >= before:
                break  # 无进展（可能存在失败事件），避免死循环


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--mode", choices=["bulk", "service"], default="bulk")
    parser.add_argument("--drain", action="store_true", default=True)
    parser.add_argument("--no-drain", dest="drain", action="store_false")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    t0 = time.time()
    if args.mode == "service":
        n = seed_service(args.count)
    else:
        n = seed_bulk(args.count)
    t1 = time.time()
    print(f"inserted {n} employees in {t1 - t0:.2f}s (mode={args.mode})")

    if args.drain:
        t0 = time.time()
        drain()
        t1 = time.time()
        mongo_n = db_mongo.employees().count_documents({})
        print(f"projected to mongo in {t1 - t0:.2f}s; mongo employees={mongo_n}")


if __name__ == "__main__":
    main()
