"""查询侧服务：只读 MongoDB 派生库（A3：不做任何写入）。

- 员工列表 / 详情：读 employees 宽表；详情未命中时回源权威库（只读）。
- 部门统计：读 dept_stats 物化集合（秒开），同时提供实时聚合用于对比。
- 操作日志：读 operation_logs（审计追溯）。
"""
from .. import config, db_mongo
from ..errors import NotFoundError


def _public_doc(doc: dict) -> dict:
    """把 mongo 文档（_id 即工号）转成对外字段。"""
    if not doc:
        return None
    return {
        "emp_no": doc["_id"],
        "name": doc.get("name"),
        "dept_id": doc.get("dept_id"),
        "dept_name": doc.get("dept_name"),
        "salary": doc.get("salary"),
        "hire_date": doc.get("hire_date"),
        "status": doc.get("status"),
        "deleted": doc.get("deleted", 0),
        "profile": doc.get("profile"),
        "version": doc.get("version"),
        "updated_at": doc.get("updated_at"),
    }


def list_employees(page: int = 1, size: int = None, dept_id: str = None,
                   hire_from: str = None, hire_to: str = None,
                   sort: str = "emp_no", desc: bool = False,
                   include_deleted: bool = False) -> dict:
    size = min(size or config.DEFAULT_PAGE_SIZE, config.MAX_PAGE_SIZE)
    page = max(page, 1)
    flt = {}
    if not include_deleted:
        flt["deleted"] = 0
    if dept_id:
        flt["dept_id"] = dept_id
    if hire_from or hire_to:
        rng = {}
        if hire_from:
            rng["$gte"] = hire_from
        if hire_to:
            rng["$lte"] = hire_to
        flt["hire_date"] = rng

    sort_field = "_id" if sort == "emp_no" else sort  # _id 即工号
    direction = -1 if desc else 1
    coll = db_mongo.employees()
    total = coll.count_documents(flt)
    cursor = coll.find(flt).sort(sort_field, direction).skip((page - 1) * size).limit(size)
    items = [_public_doc(d) for d in cursor]
    return {"items": items, "total": total, "page": page, "size": size}


def get_employee_detail(emp_no: str) -> dict:
    doc = db_mongo.employees().find_one({"_id": emp_no})
    if doc:
        return _public_doc(doc)
    # 派生库未命中：回源权威库（只读，不写回，保持查询侧无副作用）
    from .employee_service import get_employee
    return get_employee(emp_no)


def department_stats() -> list:
    """物化报表路径：读 dept_stats，按人数降序；与权威库部门表合并以补全人数为 0 的部门。"""
    by_id = {}
    for doc in db_mongo.dept_stats().find({}):
        doc["dept_id"] = doc.pop("_id")
        by_id[doc["dept_id"]] = doc
    from .projection import _dept_id_map
    for did, name in _dept_id_map().items():
        if did not in by_id:
            by_id[did] = {"dept_id": did, "dept_name": name, "count": 0,
                          "avg_salary": None, "max_salary": None, "min_salary": None}
    return sorted(by_id.values(), key=lambda x: x["count"], reverse=True)


def department_stats_realtime() -> list:
    """实时聚合路径：每次现算，用于与物化结果核对（path 6 对比）。"""
    from .projection import _dept_id_map
    names = _dept_id_map()
    pipeline = [
        {"$match": {"deleted": 0, "status": "active"}},
        {"$group": {
            "_id": "$dept_id",
            "dept_name": {"$first": "$dept_name"},
            "count": {"$sum": 1},
            "avg_salary": {"$avg": "$salary"},
            "max_salary": {"$max": "$salary"},
            "min_salary": {"$min": "$salary"},
        }},
        {"$sort": {"count": -1}},
    ]
    out = []
    found = {}
    for r in db_mongo.employees().aggregate(pipeline):
        found[r["_id"]] = True
        out.append({
            "dept_id": r["_id"], "dept_name": r["dept_name"], "count": r["count"],
            "avg_salary": round(r["avg_salary"], 2) if r["avg_salary"] is not None else None,
            "max_salary": r["max_salary"], "min_salary": r["min_salary"],
        })
    # 补齐人数为 0 的部门
    for did, name in names.items():
        if did not in found:
            out.append({"dept_id": did, "dept_name": name, "count": 0,
                        "avg_salary": None, "max_salary": None, "min_salary": None})
    out.sort(key=lambda x: x["count"], reverse=True)
    return out


def operation_logs(emp_no: str = None, limit: int = 50) -> list:
    flt = {"emp_no": emp_no} if emp_no else {}
    cur = db_mongo.operation_logs().find(flt, {"_id": 0}).sort("created_at", -1).limit(limit)
    return list(cur)
