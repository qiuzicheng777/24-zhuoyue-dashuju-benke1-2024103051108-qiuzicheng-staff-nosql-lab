"""Query side. Lists and reports depend only on MongoDB; detail miss may fall back."""
from .. import config, db_mongo
from ..errors import NotFoundError, ValidationError
from .employee_service import _date
from .projection import salary_text


def _public(doc):
    out={k:doc.get(k) for k in ("name","dept_id","dept_name","hire_date","status","deleted","version","updated_at")}
    out["emp_no"]=doc["_id"]
    out["salary"]=salary_text(doc["salary"])
    if doc.get("profile"):
        out["profile"]={key:value for key,value in doc["profile"].items() if value not in (None,"",[],{})}
        if not out["profile"]:
            out.pop("profile")
    return out


def list_shape(page=1,size=20,dept_id=None,hire_from=None,hire_to=None,sort="emp_no",desc=False,include_deleted=False):
    if type(page) is not int or not 1 <= page <= 100000:
        raise ValidationError("page 必须在 1–100000 之间")
    if type(size) is not int or not 1 <= size <= config.MAX_PAGE_SIZE:
        raise ValidationError("size 必须在 1–100 之间")
    if sort != "emp_no":
        raise ValidationError("目前仅支持按工号排序")
    flt={} if include_deleted else {"deleted":0}
    if dept_id:
        if len(dept_id)>16:
            raise ValidationError("部门标识过长")
        flt["dept_id"]=dept_id
    date_filter={}
    for key,value in [("$gte",hire_from),("$lte",hire_to)]:
        if value:
            date_filter[key]=_date(value).isoformat()
    if hire_from and hire_to and date_filter["$gte"]>date_filter["$lte"]:
        raise ValidationError("入职日期区间倒置")
    if date_filter:
        flt["hire_date"]=date_filter
    return flt,{"_id":-1 if desc else 1},(page-1)*size,size


def list_employees(page=1,size=20,dept_id=None,hire_from=None,hire_to=None,sort="emp_no",desc=False,include_deleted=False):
    flt,order,skip,limit=list_shape(page,size,dept_id,hire_from,hire_to,sort,desc,include_deleted)
    coll=db_mongo.employees()
    total=coll.count_documents(flt)
    items=[_public(d) for d in coll.find(flt).sort(list(order.items())).skip(skip).limit(limit)]
    return {"items":items,"total":total,"page":page,"size":size}


def get_employee_detail(emp_no):
    doc=db_mongo.employees().find_one({"_id":emp_no})
    if doc:
        if doc["deleted"]:
            raise NotFoundError("员工不存在")
        return _public(doc)
    from .employee_service import get_employee
    out=get_employee(emp_no)
    if out["deleted"]:
        raise NotFoundError("员工不存在")
    if not out["profile"]:
        out.pop("profile")
    return out


def department_stats():
    rows=[]
    for d in db_mongo.dept_stats().find({}, {"refresh_generation": 0}).sort([("count",-1),("_id",1)]):
        d["dept_id"]=d.pop("_id")
        rows.append(d)
    return rows


def department_stats_realtime():
    # dept_stats provides the local department catalog even before the first employee.
    pipeline=[
        {"$project":{"count":{"$literal":0},"dept_name":1}},
        {"$unionWith":{"coll":"employees","pipeline":[
            {"$match":{"deleted":0,"status":"active"}},
            {"$group":{"_id":"$dept_id","dept_name":{"$first":"$dept_name"},"count":{"$sum":1},
                       "avg_salary":{"$avg":"$salary"},"max_salary":{"$max":"$salary"},"min_salary":{"$min":"$salary"}}}
        ]}},
        {"$sort":{"count":-1}},
        {"$group":{"_id":"$_id","row":{"$first":"$$ROOT"}}},
        {"$replaceWith":"$row"},{"$sort":{"count":-1,"_id":1}},
    ]
    out=[]
    for d in db_mongo.dept_stats().aggregate(pipeline):
        d["dept_id"]=d.pop("_id")
        for field in ("avg_salary","max_salary","min_salary"):
            d[field]=salary_text(d.get(field))
        out.append(d)
    return out


def operation_logs(emp_no=None,limit=50):
    flt={"emp_no":emp_no} if emp_no else {}
    return list(db_mongo.operation_logs().find(flt,{"_id":0}).sort("created_at",-1).limit(limit))
