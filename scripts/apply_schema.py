"""Initialize an explicitly named database; administrative bootstrapping is separate."""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src import config, db_mongo, db_mysql


def statements(path):
    return [x.strip() for x in "\n".join(
        line.split("--", 1)[0] for line in path.read_text().splitlines()
    ).split(";") if x.strip()]


def mysql_schema(conn, upgrade=False):
    with conn.cursor() as cur:
        for filename in ("01_schema_mysql.sql", "03_seed_departments.sql"):
            for stmt in statements(ROOT / "sql" / filename):
                cur.execute(stmt)
        cur.execute("SHOW COLUMNS FROM outbox_events")
        fields = {r["Field"]: r["Type"] for r in cur.fetchall()}
        if not (fields.get("created_at") == "datetime(6)" and fields.get("completed_at") == "datetime(6)"):
            if not upgrade:
                raise RuntimeError("old schema: back up, stop writers/Worker, then use --upgrade-existing")
            if "completed_at" not in fields:
                cur.execute("ALTER TABLE outbox_events ADD completed_at DATETIME(6) NULL")
            cur.execute("ALTER TABLE outbox_events MODIFY created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),"
                        " MODIFY available_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)")
        cur.execute("SHOW INDEX FROM outbox_events WHERE Key_name='idx_aggregate_event'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE outbox_events ADD INDEX idx_aggregate_event (aggregate_id,event_id,status)")
    conn.commit()


def mongo_schema(db, department_rows):
    db.employees.create_index([("dept_id", 1), ("deleted", 1)], name="dept_id_1_deleted_1")
    db.employees.create_index([("name", 1)], name="name_1")
    db.employees.create_index([("hire_date", 1)], name="hire_date_1")
    db.employees.create_index([("status", 1), ("deleted", 1)], name="status_1_deleted_1")
    db.employees.create_index([("dept_id", 1), ("deleted", 1), ("_id", 1), ("hire_date", 1)],
                              name="list_dept_deleted_emp_date")
    db.dept_stats.create_index([("count", -1), ("_id", 1)], name="report_order")
    db.operation_logs.create_index([("created_at", 1)], name="ttl_created_at",
                                  expireAfterSeconds=config.OP_LOG_TTL_SECONDS)
    db.emp_no_counter.update_one({"_id": "emp_no"}, {"$setOnInsert": {"current_max": 0}}, upsert=True)
    from datetime import datetime, timezone
    for row in department_rows:
        did = row["dept_id"]
        db.dept_stats.update_one({"_id": did}, {"$setOnInsert": {
            "dept_name": row["name"], "count": 0, "avg_salary": None,
            "max_salary": None, "min_salary": None, "refreshed_at": datetime.now(timezone.utc),
        }}, upsert=True)


def apply(upgrade=False):
    if config.ISOLATED:
        config.require_isolated()
    with db_mysql.connect() as conn:
        mysql_schema(conn, upgrade)
        with conn.cursor() as cur:
            cur.execute("SELECT dept_id,name FROM departments")
            rows = cur.fetchall()
    mongo_schema(db_mongo.get_db(), rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--target", required=True, help="must equal configured MySQL and MongoDB database names")
    p.add_argument("--upgrade-existing", action="store_true", help="offline migration after verified backup")
    a = p.parse_args()
    if a.target != config.MYSQL["database"] or a.target != config.MONGODB_DATABASE:
        raise SystemExit("target must match both configured databases")
    apply(a.upgrade_existing)
    print("Schema initialized:", a.target)
