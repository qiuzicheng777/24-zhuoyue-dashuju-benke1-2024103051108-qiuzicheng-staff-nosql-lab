"""Outbox 投影器：消费 MySQL outbox_events，幂等、按序地投影到 MongoDB 派生库。

设计要点（对齐指导书 5.3 / 5.4）：
- 单向：MySQL → MongoDB，绝不反向写权威库（A2）。
- 幂等：员工宽表以 _id=工号 replace_one upsert；操作日志 _id=事件号 upsert。
- 有序：同一员工按 event_id 递增应用；mongo 文档记 last_event_id，旧事件重试时被忽略，
  不会回滚已应用的新状态；同聚合内失败会阻塞该聚合后续事件，保证不丢变更。
- 防丢：事件与业务同事务写入（业务成功则事件必达）；只有投影成功才标 DONE。
- 重试：失败退避，超过上限标 FAILED（不自动修复，交由对账/人工）。
"""
import datetime
import json
import time
from contextlib import contextmanager

from .. import config, db_mongo, db_mysql

# 批量加载模式：跳过逐事件的部门统计重算，结束时统一重算一次（加速大批量初始投影）
BULK_MODE = False

# 部门 id→name 小表缓存（部门几乎不变，避免每条事件都查权威库）
_DEPT_CACHE = {"data": None, "ts": 0.0}
_DEPT_CACHE_TTL = 60.0


def _now():
    return datetime.datetime.now()


def reset_dept_cache() -> None:
    _DEPT_CACHE["data"] = None
    _DEPT_CACHE["ts"] = 0.0


def _dept_id_map() -> dict:
    """从权威库取部门 id→name 小表（带 60s 缓存）。"""
    now = time.time()
    if _DEPT_CACHE["data"] is not None and now - _DEPT_CACHE["ts"] < _DEPT_CACHE_TTL:
        return _DEPT_CACHE["data"]
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT dept_id, name FROM departments")
            data = {r["dept_id"]: r["name"] for r in cur.fetchall()}
    _DEPT_CACHE["data"] = data
    _DEPT_CACHE["ts"] = now
    return data


def recompute_dept_stats(dept_ids):
    """按部门重算物化统计（在职、未删除），写入 dept_stats。"""
    if not dept_ids:
        return
    dept_ids = list(dict.fromkeys(dept_ids))  # 去重保序
    names = _dept_id_map()
    db = db_mongo.get_db()
    pipeline = [
        {"$match": {"deleted": 0, "status": "active", "dept_id": {"$in": dept_ids}}},
        {"$group": {
            "_id": "$dept_id",
            "dept_name": {"$first": "$dept_name"},
            "count": {"$sum": 1},
            "avg_salary": {"$avg": "$salary"},
            "max_salary": {"$max": "$salary"},
            "min_salary": {"$min": "$salary"},
        }},
    ]
    result = {doc["_id"]: doc for doc in db["employees"].aggregate(pipeline)}
    existing = {d["_id"] for d in db["dept_stats"].find({}, {"_id": 1})}
    refreshed = _now()
    # 重算受影响部门
    for did in dept_ids:
        r = result.get(did)
        doc = {
            "_id": did,
            "dept_name": r["dept_name"] if r else names.get(did, did),
            "count": r["count"] if r else 0,
            "avg_salary": round(r["avg_salary"], 2) if r and r["avg_salary"] is not None else None,
            "max_salary": float(r["max_salary"]) if r and r["max_salary"] is not None else None,
            "min_salary": float(r["min_salary"]) if r and r["min_salary"] is not None else None,
            "refreshed_at": refreshed,
        }
        db["dept_stats"].replace_one({"_id": did}, doc, upsert=True)
    # 物化报表完整性：确保权威库中的每个部门都有一条记录（未触及的部门人数记 0）
    for did, name in names.items():
        if did not in existing and did not in result:
            db["dept_stats"].replace_one({"_id": did}, {
                "_id": did, "dept_name": name, "count": 0,
                "avg_salary": None, "max_salary": None, "min_salary": None,
                "refreshed_at": refreshed,
            }, upsert=True)


def _project_one(event: dict):
    """投影单条事件到 mongo；返回端到端同步延迟（毫秒，事件产生→投影完成），失败抛异常。

    已应用过（或被更新事件覆盖）的事件幂等跳过，返回 None（不计入延迟统计）。
    """
    payload = json.loads(event["payload"])
    emp_no = payload.get("emp_no")
    if not emp_no:
        raise ValueError("payload 缺少 emp_no，无法投影")

    db = db_mongo.get_db()
    coll = db["employees"]

    # 有序 + 幂等：仅当本事件新于已应用事件时才写员工宽表
    existing = coll.find_one({"_id": emp_no}, {"last_event_id": 1})
    last_applied = existing.get("last_event_id", 0) if existing else 0
    if event["event_id"] <= last_applied:
        return None  # 幂等跳过：不重复应用、不计延迟

    doc = {
        "_id": payload["emp_no"],
        "name": payload["name"],
        "dept_id": payload["dept_id"],
        "dept_name": payload.get("dept_name"),
        "salary": float(payload["salary"]),
        "hire_date": payload["hire_date"],
        "status": payload["status"],
        "deleted": int(payload.get("deleted", 0)),
        "profile": payload.get("profile"),
        "version": int(payload.get("version", 1)),
        "updated_at": payload.get("updated_at"),
        "last_event_id": event["event_id"],
        "projected_at": _now(),
    }
    coll.replace_one({"_id": emp_no}, doc, upsert=True)

    # 操作日志：_id=事件号，天然幂等
    op = payload.get("op") or {}
    if op.get("action"):
        log_doc = {
            "_id": event["event_id"],
            "action": op["action"],
            "emp_no": emp_no,
            "operator": op.get("operator"),
            "before": op.get("before"),
            "after": op.get("after"),
            "created_at": _now(),
        }
        db["operation_logs"].replace_one({"_id": event["event_id"]}, log_doc, upsert=True)

    # 部门统计：重算受影响部门（调岗则新旧部门都算）
    affected = {payload["dept_id"]}
    before = op.get("before")
    if before and before.get("dept_id") and before["dept_id"] != payload["dept_id"]:
        affected.add(before["dept_id"])
    if not BULK_MODE:
        recompute_dept_stats(affected)

    # 端到端同步延迟：从事件产生（created_at）到投影完成
    return (datetime.datetime.now() - event["created_at"]).total_seconds() * 1000


@contextmanager
def bulk_mode():
    """批量投影：期间不逐事件重算部门统计，退出时统一重算全部部门。"""
    global BULK_MODE
    old = BULK_MODE
    BULK_MODE = True
    try:
        yield
    finally:
        BULK_MODE = old
        recompute_dept_stats(list(_dept_id_map().keys()))


def _mark_done(cur, event_id: int) -> None:
    cur.execute("UPDATE outbox_events SET status='DONE', last_error=NULL WHERE event_id=%s", (event_id,))


def _mark_retry(cur, event_id: int, retry_count: int, err: str) -> None:
    if retry_count + 1 >= config.OUTBOX_MAX_RETRY:
        cur.execute(
            "UPDATE outbox_events SET status='FAILED', retry_count=%s, last_error=%s WHERE event_id=%s",
            (retry_count + 1, err[:1000], event_id),
        )
    else:
        backoff = config.OUTBOX_RETRY_BACKOFF * (2 ** retry_count)
        cur.execute(
            "UPDATE outbox_events SET retry_count=%s, last_error=%s, "
            "available_at=DATE_ADD(NOW(), INTERVAL %s SECOND) WHERE event_id=%s",
            (retry_count + 1, err[:1000], int(backoff), event_id),
        )


def process_once(batch: int = None) -> dict:
    """拉取一批 PENDING 事件并按序投影。返回统计信息。"""
    batch = batch or config.OUTBOX_BATCH_SIZE
    stats = {"processed": 0, "done": 0, "failed": 0, "retried": 0, "latencies_ms": []}
    with db_mysql.connect() as conn:
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute(
                "SELECT event_id, aggregate_id, event_type, payload, retry_count, created_at "
                "FROM outbox_events WHERE status='PENDING' AND available_at <= NOW() "
                "ORDER BY event_id ASC LIMIT %s",
                (batch,),
            )
            events = cur.fetchall()
            blocked = set()  # 本批次内失败的聚合，其后续事件跳过以保序
            for ev in events:
                if ev["aggregate_id"] in blocked:
                    continue  # 同聚合前置事件失败，暂不处理后续，保序不丢
                try:
                    latency = _project_one(ev)
                    _mark_done(cur, ev["event_id"])
                    conn.commit()
                    stats["done"] += 1
                    if latency is not None:
                        stats["latencies_ms"].append(latency)
                except Exception as ex:  # 投影失败：退避重试，不影响其他聚合
                    conn.rollback()
                    _mark_retry(cur, ev["event_id"], ev["retry_count"], repr(ex))
                    conn.commit()
                    blocked.add(ev["aggregate_id"])
                    if ev["retry_count"] + 1 >= config.OUTBOX_MAX_RETRY:
                        stats["failed"] += 1
                    else:
                        stats["retried"] += 1
                stats["processed"] += 1
    return stats


def pending_count() -> int:
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) n FROM outbox_events WHERE status='PENDING'")
            return cur.fetchone()["n"]


def rebuild_all(mark_events_done: bool = True) -> dict:
    """从权威库全量重建派生库（恢复 / 对账修复用），返回写入数量。"""
    from .employee_service import _row_to_snapshot, _dept_name, _loads_profile
    db = db_mongo.get_db()
    db["employees"].delete_many({})
    db["operation_logs"].delete_many({})
    db["dept_stats"].delete_many({})
    n = 0
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM employees")
            for row in cur.fetchall():
                snap = _row_to_snapshot(row, _dept_name(cur, row["dept_id"]))
                db["employees"].insert_one({
                    "_id": snap["emp_no"], "name": snap["name"], "dept_id": snap["dept_id"],
                    "dept_name": snap["dept_name"], "salary": snap["salary"],
                    "hire_date": snap["hire_date"], "status": snap["status"],
                    "deleted": snap["deleted"], "profile": snap["profile"],
                    "version": snap["version"], "updated_at": snap["updated_at"],
                    "last_event_id": 0, "projected_at": _now(),
                })
                n += 1
    recompute_dept_stats(list(_dept_id_map().keys()))
    if mark_events_done:
        with db_mysql.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE outbox_events SET status='DONE' WHERE status='PENDING'")
            conn.commit()
    return {"rebuilt": n}
