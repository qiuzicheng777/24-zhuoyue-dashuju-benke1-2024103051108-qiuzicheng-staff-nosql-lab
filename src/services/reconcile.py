"""双库对账：比较 MySQL 权威库与 MongoDB 派生库的员工数据，输出差异清单。

只报告，不自动修复（对齐 4.2 对账机制：不自动修复，只报告）。
差异类别：缺档（MySQL 有 Mongo 无）、薪资差异、状态差异（status/deleted）、冗余（Mongo 有 MySQL 无）。
"""
from .. import db_mongo, db_mysql


def run() -> dict:
    mysql_rows = {}
    with db_mysql.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT emp_no, name, dept_id, salary, status, deleted FROM employees"
            )
            for r in cur.fetchall():
                mysql_rows[r["emp_no"]] = r

    mongo_docs = {}
    for doc in db_mongo.employees().find(
        {}, {"name": 1, "dept_id": 1, "salary": 1, "status": 1, "deleted": 1}
    ):
        mongo_docs[doc["_id"]] = doc

    missing = []          # 缺档：权威库有，派生库无
    salary_diff = []      # 薪资差异
    status_diff = []      # 状态 / 删除标记差异
    for emp_no, m in mysql_rows.items():
        doc = mongo_docs.get(emp_no)
        if doc is None:
            missing.append({"emp_no": emp_no, "name": m["name"]})
            continue
        if float(m["salary"]) != float(doc.get("salary") or 0):
            salary_diff.append({
                "emp_no": emp_no, "mysql": float(m["salary"]),
                "mongo": float(doc.get("salary") or 0),
            })
        if m["status"] != doc.get("status") or int(m["deleted"]) != int(doc.get("deleted", 0)):
            status_diff.append({
                "emp_no": emp_no,
                "mysql": {"status": m["status"], "deleted": int(m["deleted"])},
                "mongo": {"status": doc.get("status"), "deleted": int(doc.get("deleted", 0))},
            })

    extra = [{"emp_no": eid} for eid in mongo_docs if eid not in mysql_rows]  # 冗余

    return {
        "mysql_count": len(mysql_rows),
        "mongo_count": len(mongo_docs),
        "missing": missing,
        "salary_diff": salary_diff,
        "status_diff": status_diff,
        "extra": extra,
        "diff_total": len(missing) + len(salary_diff) + len(status_diff) + len(extra),
    }


def is_clean(report: dict) -> bool:
    return report["diff_total"] == 0
