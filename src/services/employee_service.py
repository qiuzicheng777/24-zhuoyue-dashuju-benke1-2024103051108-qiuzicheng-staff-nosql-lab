"""命令侧服务：所有写入只落 MySQL 权威库，并与 Outbox 事件同事务提交。

约束对齐指导书：
- A1 事务边界只覆盖 MySQL，请求内不直接双写。
- A4 工号由权威库序列生成（emp_seq + LAST_INSERT_ID），并发安全。
- A5 员工主档 + 薪资流水 + 事件表同事务。
- F4 并发修改用 version 乐观锁防覆盖，冲突抛 ConflictError。
- F3 薪资变更写入 salary_changes 留痕。
"""
import datetime
import decimal
import json

from .. import config, db_mysql
from ..errors import ConflictError, NotFoundError, ValidationError

# 允许客户端写入的字段白名单
WRITABLE_FIELDS = {"name", "dept_id", "salary", "status", "profile"}
VALID_STATUS = {"active", "resigned"}


# ---------------- 工具函数 ----------------
def _json_default(o):
    if isinstance(o, (datetime.date, datetime.datetime)):
        return o.isoformat()
    if isinstance(o, decimal.Decimal):
        return float(o)
    raise TypeError(f"not JSON serializable: {type(o)}")


def _now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _loads_profile(value):
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    return json.loads(value)


def _dept_name(cur, dept_id: str) -> str:
    cur.execute("SELECT name FROM departments WHERE dept_id=%s", (dept_id,))
    row = cur.fetchone()
    if not row:
        raise ValidationError(f"部门不存在: {dept_id}")
    return row["name"]


def _row_to_snapshot(row: dict, dept_name: str) -> dict:
    """把 MySQL 行规整为可 JSON 化 / 可投影的员工快照。"""
    return {
        "emp_no": row["emp_no"],
        "name": row["name"],
        "dept_id": row["dept_id"],
        "dept_name": dept_name,
        "salary": float(row["salary"]),
        "hire_date": row["hire_date"].isoformat() if isinstance(row["hire_date"], (datetime.date, datetime.datetime)) else str(row["hire_date"]),
        "status": row["status"],
        "deleted": int(row["deleted"]),
        "profile": _loads_profile(row["profile"]),
        "version": int(row["version"]),
        "updated_at": row["updated_at"].isoformat(timespec="seconds") if isinstance(row["updated_at"], datetime.datetime) else str(row["updated_at"]),
    }


def _next_emp_no(cur) -> str:
    """权威工号：单行序列原子自增，并发下不重号。"""
    cur.execute("UPDATE emp_seq SET last_no = LAST_INSERT_ID(last_no + 1) WHERE id = 1")
    cur.execute("SELECT LAST_INSERT_ID() AS n")
    n = cur.fetchone()["n"]
    return f"{config.EMP_NO_PREFIX}{int(n):06d}"


def _write_event(cur, emp_no: str, event_type: str, snapshot: dict,
                 action: str, operator: str, before, after) -> None:
    """在当前事务内写一条 Outbox 事件（业务成功则事件必达）。"""
    payload = dict(snapshot)
    payload["op"] = {
        "action": action,
        "operator": operator,
        "before": before,
        "after": after,
        "at": _now_iso(),
    }
    cur.execute(
        "INSERT INTO outbox_events (aggregate_id, event_type, payload, status) "
        "VALUES (%s, %s, %s, 'PENDING')",
        (emp_no, event_type, json.dumps(payload, default=_json_default, ensure_ascii=False)),
    )


# ---------------- 校验 ----------------
def _validate_common(data: dict) -> dict:
    cleaned = {}
    name = (data.get("name") or "").strip()
    if not name or len(name) > 64:
        raise ValidationError("姓名必填且长度 ≤ 64")
    cleaned["name"] = name

    dept_id = (data.get("dept_id") or "").strip()
    if not dept_id:
        raise ValidationError("部门必填")
    cleaned["dept_id"] = dept_id

    try:
        salary = float(data.get("salary"))
    except (TypeError, ValueError):
        raise ValidationError("薪资必须为数字")
    if salary <= 0:
        raise ValidationError("薪资必须大于 0")
    cleaned["salary"] = salary

    hd = data.get("hire_date")
    try:
        datetime.date.fromisoformat(str(hd))
    except (TypeError, ValueError):
        raise ValidationError("入职时间格式应为 YYYY-MM-DD")
    cleaned["hire_date"] = str(hd)

    profile = data.get("profile")
    if profile is not None and not isinstance(profile, dict):
        raise ValidationError("弹性档案必须是对象")
    cleaned["profile"] = profile
    return cleaned


# ---------------- 命令：新增 ----------------
def create_employee(data: dict, operator: str = "system") -> str:
    cleaned = _validate_common(data)
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            dept_name = _dept_name(cur, cleaned["dept_id"])
            emp_no = _next_emp_no(cur)
            profile_json = json.dumps(cleaned["profile"], ensure_ascii=False) if cleaned["profile"] is not None else None
            cur.execute(
                "INSERT INTO employees (emp_no, name, dept_id, salary, hire_date, status, deleted, profile, version) "
                "VALUES (%s, %s, %s, %s, %s, 'active', 0, %s, 1)",
                (emp_no, cleaned["name"], cleaned["dept_id"], cleaned["salary"],
                 cleaned["hire_date"], profile_json),
            )
            cur.execute("SELECT * FROM employees WHERE emp_no=%s", (emp_no,))
            row = cur.fetchone()
            snapshot = _row_to_snapshot(row, dept_name)
            _write_event(cur, emp_no, "employee.upsert", snapshot,
                         action="create", operator=operator, before=None, after=snapshot)
            return emp_no


# ---------------- 命令：修改（含调岗 / 调薪 / 状态变更） ----------------
def update_employee(emp_no: str, data: dict, operator: str, expected_version: int):
    fields = {k: v for k, v in data.items() if k in WRITABLE_FIELDS}
    if not fields:
        raise ValidationError("没有可修改的字段")
    if "status" in fields and fields["status"] not in VALID_STATUS:
        raise ValidationError("状态只能是 active / resigned")

    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM employees WHERE emp_no=%s FOR UPDATE", (emp_no,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError(f"员工不存在: {emp_no}")
            if int(row["version"]) != int(expected_version):
                raise ConflictError("版本号不匹配，数据已被他人修改", current_version=int(row["version"]))

            old_dept_name = _dept_name(cur, row["dept_id"])
            before = _row_to_snapshot(row, old_dept_name)

            new_name = fields.get("name", row["name"])
            new_dept_id = fields.get("dept_id", row["dept_id"])
            new_salary = float(fields["salary"]) if "salary" in fields else float(row["salary"])
            new_status = fields.get("status", row["status"])
            new_profile = fields.get("profile", _loads_profile(row["profile"]))

            # 调岗校验
            new_dept_name = _dept_name(cur, new_dept_id)

            changed = (
                new_name != row["name"]
                or new_dept_id != row["dept_id"]
                or new_salary != float(row["salary"])
                or new_status != row["status"]
                or new_profile != _loads_profile(row["profile"])
            )
            if not changed:
                return before  # 无变化，不写事件

            salary_changed = new_salary != float(row["salary"])
            if salary_changed:
                cur.execute(
                    "INSERT INTO salary_changes (emp_no, old_salary, new_salary, operator) "
                    "VALUES (%s, %s, %s, %s)",
                    (emp_no, float(row["salary"]), new_salary, operator),
                )

            profile_json = json.dumps(new_profile, ensure_ascii=False) if new_profile is not None else None
            cur.execute(
                "UPDATE employees SET name=%s, dept_id=%s, salary=%s, status=%s, profile=%s, "
                "version=version+1 WHERE emp_no=%s AND version=%s",
                (new_name, new_dept_id, new_salary, new_status, profile_json, emp_no, expected_version),
            )
            if cur.rowcount == 0:
                raise ConflictError("版本号不匹配，数据已被他人修改", current_version=int(row["version"]) + 1)

            cur.execute("SELECT * FROM employees WHERE emp_no=%s", (emp_no,))
            after = _row_to_snapshot(cur.fetchone(), new_dept_name)

            if salary_changed:
                action = "salary_change"
            elif new_dept_id != row["dept_id"]:
                action = "transfer"
            elif new_status != row["status"]:
                action = "reinstate" if new_status == "active" else "resign"
            else:
                action = "update"
            _write_event(cur, emp_no, "employee.upsert", after,
                         action=action, operator=operator, before=before, after=after)
            return after


# ---------------- 命令：软删除 / 恢复 ----------------
def delete_employee(emp_no: str, operator: str = "system"):
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM employees WHERE emp_no=%s FOR UPDATE", (emp_no,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError(f"员工不存在: {emp_no}")
            dept_name = _dept_name(cur, row["dept_id"])
            before = _row_to_snapshot(row, dept_name)
            if int(row["deleted"]) == 1:
                return before  # 幂等：已删除不再写事件
            cur.execute("UPDATE employees SET deleted=1, version=version+1 WHERE emp_no=%s", (emp_no,))
            cur.execute("SELECT * FROM employees WHERE emp_no=%s", (emp_no,))
            after = _row_to_snapshot(cur.fetchone(), dept_name)
            _write_event(cur, emp_no, "employee.upsert", after,
                         action="delete", operator=operator, before=before, after=after)
            return after


def restore_employee(emp_no: str, operator: str = "system"):
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM employees WHERE emp_no=%s FOR UPDATE", (emp_no,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError(f"员工不存在: {emp_no}")
            dept_name = _dept_name(cur, row["dept_id"])
            before = _row_to_snapshot(row, dept_name)
            if int(row["deleted"]) == 0:
                return before  # 幂等：已恢复
            cur.execute("UPDATE employees SET deleted=0, version=version+1 WHERE emp_no=%s", (emp_no,))
            cur.execute("SELECT * FROM employees WHERE emp_no=%s", (emp_no,))
            after = _row_to_snapshot(cur.fetchone(), dept_name)
            _write_event(cur, emp_no, "employee.upsert", after,
                         action="restore", operator=operator, before=before, after=after)
            return after


# ---------------- 读（命令侧回源，仅取权威快照） ----------------
def get_employee(emp_no: str):
    with db_mysql.transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM employees WHERE emp_no=%s", (emp_no,))
            row = cur.fetchone()
            if not row:
                raise NotFoundError(f"员工不存在: {emp_no}")
            return _row_to_snapshot(row, _dept_name(cur, row["dept_id"]))
