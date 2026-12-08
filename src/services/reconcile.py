"""Read-only reporting. A quiet and verifiable watermark is required for CLEAN."""
import json
from bson.decimal128 import Decimal128

from .. import db_mongo, db_mysql
from .projection import counts, salary_text


def source_marker(cur):
    cur.execute("SELECT COUNT(*) n, COALESCE(MAX(event_id),0) latest,"
                " COALESCE(SUM(status='PENDING'),0) pending, COALESCE(SUM(status='FAILED'),0) failed"
                " FROM outbox_events")
    return cur.fetchone()


def run():
    with db_mysql.connect() as conn, conn.cursor() as cur:
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        marker0 = source_marker(cur)
        cur.execute("SELECT e.emp_no,e.name,e.dept_id,d.name dept_name,e.salary,e.hire_date,e.status,"
                    "e.deleted,e.profile,e.version FROM employees e JOIN departments d ON d.dept_id=e.dept_id")
        authority = {d["emp_no"]: d for d in cur.fetchall()}
    docs = {d["_id"]: d for d in db_mongo.employees().find({})}
    with db_mysql.connect() as conn, conn.cursor() as cur:
        marker1 = source_marker(cur)
    categories = dict(missing=[], extra=[], salary_diff=[], status_diff=[], field_diff=[])
    for ident, row in authority.items():
        doc = docs.get(ident)
        if doc is None:
            categories["missing"].append(ident)
            continue
        missing = [k for k in ("name", "dept_id", "dept_name", "hire_date", "profile", "version") if k not in doc]
        expected = {k:row[k] for k in ("name","dept_id","dept_name","version")}
        expected["hire_date"] = row["hire_date"].isoformat()
        expected["profile"] = json.loads(row["profile"]) if isinstance(row["profile"], str) else row["profile"]
        fields = sorted(set(missing) | {k for k, value in expected.items() if doc.get(k) != value})
        if fields:
            categories["field_diff"].append({"emp_no":ident,"fields":fields})
        actual = doc.get("salary")
        if not isinstance(actual, Decimal128) or salary_text(actual) != salary_text(row["salary"]):
            categories["salary_diff"].append({"emp_no":ident})
        if "deleted" not in doc or "status" not in doc or doc["deleted"] != row["deleted"] or doc["status"] != row["status"]:
            categories["status_diff"].append({"emp_no":ident})
    categories["extra"] = sorted(docs.keys() - authority.keys())
    n = sum(len(v) for v in categories.values())
    state = "SYNCING" if marker0 != marker1 or marker1["pending"] else ("FAILED_EVENTS" if marker1["failed"] else ("DIRTY" if n else "CLEAN"))
    if marker1["failed"]:
        state = "FAILED_EVENTS"
    return {"mysql_count":len(authority), "mongo_count":len(docs), **categories, "diff_total":n,
            "state":state,"outbox":counts(),"watermark_before":marker0,"watermark_after":marker1}


def is_clean(report):
    return report["state"] == "CLEAN" and report["diff_total"] == 0
