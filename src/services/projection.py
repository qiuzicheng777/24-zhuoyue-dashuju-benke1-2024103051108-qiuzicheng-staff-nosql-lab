"""Single consumer; only a fully projected event may become DONE."""
import datetime as dt
import hashlib
import json
import logging
from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP

from bson.decimal128 import Decimal128
from pymongo import ReturnDocument

from .. import config, db_mongo, db_mysql

LOG = logging.getLogger(__name__)
UTC = dt.timezone.utc


class WorkerBusy(RuntimeError):
    pass


def _lock_name():
    return "staff.outbox." + hashlib.sha256(config.MYSQL["database"].encode()).hexdigest()[:32]


@contextmanager
def worker_lock():
    """MySQL session lock: crash/disconnect releases it; no transparent reconnect."""
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT GET_LOCK(%s,0) AS acquired", (_lock_name(),))
            if cur.fetchone()["acquired"] != 1:
                raise WorkerBusy("another Worker owns this database")
        try:
            yield conn
        finally:
            if conn.open:
                try:
                    conn.rollback()
                    with conn.cursor() as cur:
                        cur.execute("SELECT RELEASE_LOCK(%s)", (_lock_name(),))
                except Exception:
                    LOG.warning("Worker lock connection closed during cleanup")


def _owns_lock(cur):
    cur.execute("SELECT IS_USED_LOCK(%s)=CONNECTION_ID() AS owned", (_lock_name(),))
    if cur.fetchone()["owned"] != 1:
        raise WorkerBusy("Worker lost its database session lock")


def _utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def salary_text(value):
    if value is None:
        return None
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def recompute_dept_stats(departments):
    """Recompute from the current MongoDB projection, including a zero count."""
    db = db_mongo.get_db()
    for did, name in departments.items():
        # Reserve a generation before reading. A delayed writer cannot
        # publish its old result after another refresh has started.
        reserved = db.dept_stats.find_one_and_update(
            {"_id": did}, {"$inc": {"refresh_generation": 1}},
            upsert=True, return_document=ReturnDocument.AFTER,
        )["refresh_generation"]
        rows = list(db.employees.aggregate([
            {"$match": {"dept_id": did, "deleted": 0, "status": "active"}},
            {"$group": {"_id": "$dept_id", "count": {"$sum": 1},
                        "avg_salary": {"$avg": "$salary"}, "max_salary": {"$max": "$salary"},
                        "min_salary": {"$min": "$salary"}}},
        ]))
        row = rows[0] if rows else {}
        db.dept_stats.update_one({"_id": did, "refresh_generation": reserved}, {"$set": {
            "dept_name": name, "count": row.get("count", 0),
            **{f: salary_text(row.get(f)) for f in ("avg_salary", "max_salary", "min_salary")},
            "refreshed_at": dt.datetime.now(UTC),
        }})


def project(event, checkpoint=None, *, refresh=True):
    """Replay all side effects. The employee version gate guards only the employee."""
    payload = json.loads(event["payload"])
    emp_no = payload["emp_no"]
    event_id = event["event_id"]
    if not emp_no or emp_no != event["aggregate_id"] or event["event_type"] != "employee.upsert":
        raise ValueError("invalid event identity/type")
    op = payload["op"]
    doc = {
        "_id": emp_no, "name": payload["name"], "dept_id": payload["dept_id"],
        "dept_name": payload["dept_name"], "salary": Decimal128(salary_text(payload["salary"])),
        "hire_date": payload["hire_date"], "status": payload["status"],
        "deleted": int(payload["deleted"]), "profile": payload.get("profile"),
        "version": int(payload["version"]), "updated_at": payload["updated_at"],
        "last_event_id": event_id, "projected_at": dt.datetime.now(UTC),
    }
    db = db_mongo.get_db()
    # Compare and replace atomically even if a disconnected old Worker tries to finish.
    db.employees.update_one({"_id": emp_no}, [{"$replaceWith": {"$cond": [
        {"$lt": [{"$ifNull": ["$last_event_id", -1]}, event_id]}, {"$literal": doc}, "$$ROOT"
    ]}}], upsert=True)
    if checkpoint:
        checkpoint("employee", event)
    log = {"action": op["action"], "emp_no": emp_no, "operator": op["operator"],
           "before": op["before"], "after": op["after"], "created_at": _utc(event["created_at"])}
    # An old replay must not resurrect an audit document past its retention.
    if log["created_at"] >= dt.datetime.now(UTC) - dt.timedelta(seconds=config.OP_LOG_TTL_SECONDS):
        db.operation_logs.update_one({"_id": event_id}, {"$setOnInsert": log}, upsert=True)
    if checkpoint:
        checkpoint("log", event)
    departments = {payload["dept_id"]: payload["dept_name"]}
    before = op["before"]
    if before:
        departments.setdefault(before["dept_id"], before["dept_name"])
    if refresh:
        recompute_dept_stats(departments)
    if checkpoint:
        checkpoint("stats", event)
    return departments


def _retry(cur, event, error):
    n = event["retry_count"] + 1
    failed = n >= config.OUTBOX_MAX_RETRY
    status = "FAILED" if failed else "PENDING"
    backoff = min(300, config.OUTBOX_RETRY_BACKOFF * 2 ** min(n - 1, 8))
    # Record type, not payload, credentials or arbitrary driver message.
    cur.execute("UPDATE outbox_events SET status=%s,retry_count=%s,last_error=%s,"
                " available_at=DATE_ADD(UTC_TIMESTAMP(6), INTERVAL %s SECOND)"
                " WHERE event_id=%s AND status='PENDING'",
                (status, n, type(error).__name__, backoff, event["event_id"]))
    if failed:
        LOG.error("OUTBOX_FAILED event_id=%s attempts=%s error=%s",
                  event["event_id"], n, type(error).__name__)
    return failed


def process_once(conn, batch=None, checkpoint=None):
    """Persisted predecessor check includes both delayed and quarantined events."""
    stats = {"done": [], "failed": 0, "retried": 0}
    with conn.cursor() as cur:
        _owns_lock(cur)
        cur.execute("""
            SELECT e.event_id,e.aggregate_id,e.event_type,e.payload,e.retry_count,e.created_at
            FROM outbox_events e
            WHERE e.status='PENDING' AND e.available_at <= UTC_TIMESTAMP(6)
              AND NOT EXISTS (
                SELECT 1 FROM outbox_events prev
                WHERE prev.aggregate_id=e.aggregate_id AND prev.event_id < e.event_id
                  AND prev.status <> 'DONE'
              )
            ORDER BY e.event_id LIMIT %s
        """, (batch or config.OUTBOX_BATCH_SIZE,))
        events = cur.fetchall()
        conn.commit()
        for ev in events:
            _owns_lock(cur)
            try:
                project(ev, checkpoint)
            except Exception as ex:
                conn.rollback()
                _owns_lock(cur)
                failed = _retry(cur, ev, ex)
                conn.commit()
                stats["failed" if failed else "retried"] += 1
                continue
            # The same advisory-lock connection must still be alive. If it
            # lost the session, do not reconnect or acknowledge on a new one.
            _owns_lock(cur)
            cur.execute("UPDATE outbox_events SET status='DONE',last_error=NULL,"
                        " completed_at=UTC_TIMESTAMP(6) WHERE event_id=%s AND status='PENDING'",
                        (ev["event_id"],))
            if cur.rowcount != 1:
                raise RuntimeError("unexpected Outbox acknowledgement state")
            cur.execute("SELECT created_at,completed_at,TIMESTAMPDIFF(MICROSECOND,created_at,completed_at) AS delay_us"
                        " FROM outbox_events WHERE event_id=%s", (ev["event_id"],))
            timing = cur.fetchone()
            conn.commit()
            stats["done"].append({"event_id": ev["event_id"], "attempt": ev["retry_count"] + 1, **timing})
    return stats


def counts():
    result = dict(PENDING=0, DONE=0, FAILED=0)
    with db_mysql.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT status,COUNT(*) AS n FROM outbox_events GROUP BY status")
        result.update({r["status"]: r["n"] for r in cur.fetchall()})
    return result


def replay_failed(event_id):
    """Operator requeues just one failed event; successor stays blocked until DONE."""
    with worker_lock() as conn, conn.cursor() as cur:
        cur.execute("UPDATE outbox_events SET status='PENDING',retry_count=0,"
                    " available_at=UTC_TIMESTAMP(6),completed_at=NULL"
                    " WHERE event_id=%s AND status='FAILED'", (event_id,))
        changed = cur.rowcount == 1
        conn.commit()
        return changed
