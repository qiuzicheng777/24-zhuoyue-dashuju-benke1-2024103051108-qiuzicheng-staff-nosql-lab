"""MySQL commands; business state and its Outbox snapshot use one transaction."""
import datetime as dt
import decimal
import json
import re

from .. import config, db_mysql
from ..errors import ConflictError, NotFoundError, ValidationError

Decimal = decimal.Decimal
CENT = Decimal("0.01")
MAX_SALARY = Decimal("99999999.99")
WRITABLE_FIELDS = {"name", "dept_id", "salary", "status", "profile"}
CREATE_FIELDS = {"name", "dept_id", "salary", "hire_date", "profile"}
VALID_STATUS = {"active", "resigned"}


def _loads_profile(value):
    return json.loads(value) if isinstance(value, str) else value


def _dept_name(cur, dept_id):
    cur.execute("SELECT name FROM departments WHERE dept_id=%s", (dept_id,))
    row = cur.fetchone()
    if not row:
        raise ValidationError("部门不存在")
    return row["name"]


def _row_to_snapshot(row, dept_name):
    return {
        "emp_no":row["emp_no"], "name":row["name"], "dept_id":row["dept_id"],
        "dept_name":dept_name, "salary":format(row["salary"], ".2f"),
        "hire_date":row["hire_date"].isoformat(), "status":row["status"],
        "deleted":int(row["deleted"]), "profile":_loads_profile(row["profile"]),
        "version":int(row["version"]), "updated_at":row["updated_at"].replace(tzinfo=dt.timezone.utc).isoformat(),
    }


def _next_emp_no(cur):
    cur.execute("UPDATE emp_seq SET last_no=LAST_INSERT_ID(last_no+1) WHERE id=1")
    if cur.rowcount != 1:
        raise RuntimeError("employee sequence is missing")
    cur.execute("SELECT LAST_INSERT_ID() AS n")
    return f'{config.EMP_NO_PREFIX}{cur.fetchone()["n"]:06d}'


def _write_event(cur, emp_no, action, operator, before, after):
    payload = dict(after, op={"action":action,"operator":operator,"before":before,"after":after})
    cur.execute("INSERT INTO outbox_events (aggregate_id,event_type,payload,status)"
                " VALUES (%s,'employee.upsert',%s,'PENDING')",
                (emp_no, json.dumps(payload, ensure_ascii=False, allow_nan=False)))


def _text(value, label, size):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > size:
        raise ValidationError(f"{label}必填，长度不超过 {size}")
    return value.strip()


def _salary(value):
    if not isinstance(value, (str,int,float,Decimal)) or isinstance(value,bool):
        raise ValidationError("薪资须为合法金额")
    try:
        n=Decimal(str(value))
        if not n.is_finite() or not (0 < n <= MAX_SALARY) or n != n.quantize(CENT):
            raise ValueError()
    except (decimal.InvalidOperation, ValueError):
        raise ValidationError("薪资须大于 0，最多两位小数且未超范围") from None
    return n.quantize(CENT)


def _date(value):
    if not isinstance(value,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",value):
        raise ValidationError("日期格式应为 YYYY-MM-DD")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise ValidationError("日期无效") from None


def _profile(value):
    if value is None:
        return None
    if not isinstance(value,dict):
        raise ValidationError("弹性档案必须是对象或 null")
    try:
        encoded=json.dumps(value,ensure_ascii=False,allow_nan=False)
    except (TypeError,ValueError,RecursionError):
        raise ValidationError("弹性档案不是有效 JSON") from None
    if len(encoded.encode()) > 16384:
        raise ValidationError("弹性档案过大")
    return value


def _fields(data, create=False):
    allowed = CREATE_FIELDS if create else WRITABLE_FIELDS
    if not isinstance(data,dict) or not data or set(data)-allowed:
        raise ValidationError("请求必须为非空对象，且仅包含白名单字段")
    if create and not {"name","dept_id","salary","hire_date"} <= data.keys():
        raise ValidationError("新增必须提供姓名、部门、薪资及入职日期")
    out=dict(data)
    for key,fn in {"name":lambda x:_text(x,"姓名",64),"dept_id":lambda x:_text(x,"部门",16),
                   "salary":_salary,"profile":_profile,"hire_date":_date}.items():
        if key in out:
            out[key]=fn(out[key])
    if "status" in out and (not isinstance(out["status"],str) or out["status"] not in VALID_STATUS):
        raise ValidationError("在职状态只能是 active 或 resigned")
    return out


def _read(cur, emp_no, locked=False):
    cur.execute("SELECT * FROM employees WHERE emp_no=%s"+(" FOR UPDATE" if locked else ""), (emp_no,))
    row=cur.fetchone()
    if not row:
        raise NotFoundError("员工不存在")
    return row


def _check_version(row, expected):
    if type(expected) is not int or expected < 1:
        raise ValidationError("expected_version 必须是正整数")
    if row["version"] != expected:
        raise ConflictError("版本号不匹配，请刷新后重试", current_version=row["version"])


def create_employee(data, operator="system"):
    f=_fields(data,create=True)
    operator=_text(operator,"操作人",64)
    with db_mysql.transaction() as conn, conn.cursor() as cur:
        dept=_dept_name(cur,f["dept_id"])
        emp_no=_next_emp_no(cur)
        cur.execute("INSERT INTO employees (emp_no,name,dept_id,salary,hire_date,status,deleted,profile,version)"
                    " VALUES (%s,%s,%s,%s,%s,'active',0,%s,1)",
                    (emp_no,f["name"],f["dept_id"],f["salary"],f["hire_date"],
                     json.dumps(f.get("profile"),ensure_ascii=False) if f.get("profile") is not None else None))
        after=_row_to_snapshot(_read(cur,emp_no),dept)
        _write_event(cur,emp_no,"create",operator,None,after)
        return emp_no


def update_employee(emp_no,data,operator,expected_version):
    f=_fields(data)
    operator=_text(operator,"操作人",64)
    with db_mysql.transaction() as conn, conn.cursor() as cur:
        row=_read(cur,emp_no,True)
        _check_version(row,expected_version)
        if row["deleted"]:
            raise ConflictError("已软删除，须先恢复", current_version=row["version"])
        before=_row_to_snapshot(row,_dept_name(cur,row["dept_id"]))
        new={k:row[k] for k in ("name","dept_id","salary","status")}
        new["profile"]=_loads_profile(row["profile"])
        changed={k for k,v in f.items() if new[k]!=v}
        if not changed:
            return before
        new.update(f)
        dept=_dept_name(cur,new["dept_id"])
        if "salary" in changed:
            cur.execute("INSERT INTO salary_changes (emp_no,old_salary,new_salary,operator)"
                        " VALUES (%s,%s,%s,%s)",(emp_no,row["salary"],new["salary"],operator))
        cur.execute("UPDATE employees SET name=%s,dept_id=%s,salary=%s,status=%s,profile=%s,version=version+1"
                    " WHERE emp_no=%s AND version=%s",
                    (new["name"],new["dept_id"],new["salary"],new["status"],
                     json.dumps(new["profile"],ensure_ascii=False) if new["profile"] is not None else None,
                     emp_no,expected_version))
        if cur.rowcount!=1:
            raise ConflictError("版本号不匹配，请刷新后重试")
        after=_row_to_snapshot(_read(cur,emp_no),dept)
        action=("salary_change" if "salary" in changed else "transfer" if "dept_id" in changed else
                ("reinstate" if new["status"]=="active" else "resign") if "status" in changed else "update")
        _write_event(cur,emp_no,action,operator,before,after)
        return after


def _set_deleted(emp_no,deleted,operator,expected_version):
    operator=_text(operator,"操作人",64)
    with db_mysql.transaction() as conn,conn.cursor() as cur:
        row=_read(cur,emp_no,True)
        if expected_version is not None:
            _check_version(row,expected_version)
        dept=_dept_name(cur,row["dept_id"])
        before=_row_to_snapshot(row,dept)
        if row["deleted"]==deleted:
            return before
        cur.execute("UPDATE employees SET deleted=%s,version=version+1 WHERE emp_no=%s",(deleted,emp_no))
        after=_row_to_snapshot(_read(cur,emp_no),dept)
        _write_event(cur,emp_no,"delete" if deleted else "restore",operator,before,after)
        return after


def delete_employee(emp_no,operator="system",expected_version=None):
    return _set_deleted(emp_no,1,operator,expected_version)


def restore_employee(emp_no,operator="system",expected_version=None):
    return _set_deleted(emp_no,0,operator,expected_version)


def get_employee(emp_no):
    with db_mysql.connect() as conn,conn.cursor() as cur:
        row=_read(cur,emp_no)
        return _row_to_snapshot(row,_dept_name(cur,row["dept_id"]))
