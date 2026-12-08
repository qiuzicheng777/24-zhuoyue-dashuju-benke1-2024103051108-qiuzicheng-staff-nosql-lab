"""Flask 应用：正式管理后台页面 + 命令侧 JSON API（写 MySQL + Outbox）+ 查询侧 JSON API（读 MongoDB）。

请求内绝不直接双写（A1），跨库同步由独立 Worker 完成；
对账与查询接口严格只读，不改变权威库与派生库边界。
"""
import datetime as dt
import os

from flask import Flask, jsonify, render_template, request

from . import db_mysql
from .errors import ConflictError, NotFoundError, ValidationError
from .services import employee_service, query_service, reconcile


def create_app() -> Flask:
    app = Flask(__name__)
    app.json.sort_keys = False
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

    # ---------------- 错误处理 ----------------
    @app.errorhandler(ValidationError)
    def _bad_request(e):
        return jsonify({"error": "validation_error", "message": str(e)}), 400

    @app.errorhandler(NotFoundError)
    def _not_found(e):
        return jsonify({"error": "not_found", "message": str(e)}), 404

    @app.errorhandler(ConflictError)
    def _conflict(e):
        body = {"error": "conflict", "message": str(e)}
        if e.current_version is not None:
            body["current_version"] = e.current_version
        return jsonify(body), 409

    @app.errorhandler(404)
    def _http_404(e):
        return jsonify({"error": "not_found", "message": "资源不存在"}), 404

    @app.errorhandler(500)
    def _http_500(e):
        return jsonify({"error": "server_error", "message": "服务器内部错误"}), 500

    def body(optional=False):
        if optional and not request.get_data(cache=True):
            return {}
        result = request.get_json(silent=True)
        if not isinstance(result, dict):
            raise ValidationError("请求体必须为 JSON 对象")
        return result

    def query_int(name, default):
        try:
            return int(request.args.get(name, default))
        except (TypeError, ValueError):
            raise ValidationError(f"{name} 必须是整数") from None

    def query_bool(name):
        value = request.args.get(name, "0")
        if value not in ("0","1","true","false"):
            raise ValidationError(f"{name} 必须是布尔值")
        return value in ("1","true")

    # Local lab only. Actor is a server-side demo identity, not client supplied.
    actor = "local-demo"

    # ---------------- 根页面与接口摘要 ----------------
    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/info")
    def api_info():
        return jsonify({
            "project": "staff-nosql-lab 项目二：员工信息管理系统",
            "architecture": "MySQL 权威库 + Outbox + MongoDB 派生库（单向最终一致）",
            "endpoints": {
                "GET  /": "正式人力资源管理后台页面",
                "GET  /api/employees": "员工列表（分页/筛选/排序，读 Mongo）",
                "GET  /api/employees/<emp_no>": "员工详情（读 Mongo，未命中回源 MySQL）",
                "POST /api/employees": "新增员工（写 MySQL + Outbox）",
                "PUT  /api/employees/<emp_no>": "修改员工（乐观锁，传 expected_version）",
                "DELETE /api/employees/<emp_no>": "软删除",
                "POST /api/employees/<emp_no>/restore": "恢复",
                "GET  /api/employees/<emp_no>/salary-changes": "薪资流水（读 MySQL）",
                "GET  /api/departments": "部门列表（读 MySQL）",
                "GET  /api/departments/stats": "部门统计（物化，读 Mongo）",
                "GET  /api/departments/stats/realtime": "部门统计（实时聚合，对比用）",
                "GET  /api/outbox/status": "Outbox 投递状态",
                "GET  /api/reconcile": "只读双库对账状态与水位",
                "GET  /api/operation-logs": "操作审计日志（读 Mongo）",
            },
        })

    # ---------------- 查询侧（读 Mongo） ----------------
    @app.get("/api/employees")
    def list_employees():
        page = query_int("page", 1)
        size = query_int("size", 20)
        sort = request.args.get("sort", "emp_no")
        desc = query_bool("desc")
        data = query_service.list_employees(
            page=page, size=size,
            dept_id=request.args.get("dept_id") or None,
            hire_from=request.args.get("hire_from") or None,
            hire_to=request.args.get("hire_to") or None,
            sort=sort, desc=desc,
            include_deleted=query_bool("include_deleted"),
        )
        return jsonify(data)

    @app.get("/api/employees/<emp_no>")
    def employee_detail(emp_no):
        return jsonify(query_service.get_employee_detail(emp_no))

    @app.get("/api/departments")
    def list_departments():
        with db_mysql.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT dept_id, name, manager FROM departments ORDER BY dept_id")
                return jsonify(cur.fetchall())

    @app.get("/api/departments/stats")
    def dept_stats():
        return jsonify({"source": "materialized", "items": query_service.department_stats()})

    @app.get("/api/departments/stats/realtime")
    def dept_stats_realtime():
        return jsonify({"source": "realtime_aggregation", "items": query_service.department_stats_realtime()})

    # ---------------- 命令侧（写 MySQL + Outbox） ----------------
    @app.post("/api/employees")
    def create_employee():
        data = body()
        emp_no = employee_service.create_employee(data, operator=actor)
        return jsonify({"emp_no": emp_no, "status": "accepted",
                        "note": "已写入权威库并生成 Outbox 事件，MongoDB 由 Worker 异步投影"}), 201

    @app.put("/api/employees/<emp_no>")
    def update_employee(emp_no):
        data = body()
        if "expected_version" not in data:
            return jsonify({"error": "validation_error", "message": "缺少 expected_version"}), 400
        expected_version = data.pop("expected_version")
        after = employee_service.update_employee(emp_no, data, operator=actor,
                                                 expected_version=expected_version)
        return jsonify({"emp_no": emp_no, "status": "accepted", "after": after})

    @app.delete("/api/employees/<emp_no>")
    def delete_employee(emp_no):
        data = body(optional=True)
        if set(data) - {"expected_version"}:
            raise ValidationError("只接受 expected_version")
        after = employee_service.delete_employee(emp_no, operator=actor, expected_version=data.get("expected_version"))
        return jsonify({"emp_no": emp_no, "status": "deleted", "after": after})

    @app.post("/api/employees/<emp_no>/restore")
    def restore_employee(emp_no):
        data = body(optional=True)
        if set(data) - {"expected_version"}:
            raise ValidationError("只接受 expected_version")
        after = employee_service.restore_employee(emp_no, operator=actor, expected_version=data.get("expected_version"))
        return jsonify({"emp_no": emp_no, "status": "restored", "after": after})

    @app.get("/api/employees/<emp_no>/salary-changes")
    def salary_changes(emp_no):
        with db_mysql.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT change_id, emp_no, old_salary, new_salary, changed_at, operator "
                    "FROM salary_changes WHERE emp_no=%s ORDER BY changed_at DESC, change_id DESC",
                    (emp_no,),
                )
                rows = cur.fetchall()
        for r in rows:
            r["old_salary"] = format(r["old_salary"], ".2f")
            r["new_salary"] = format(r["new_salary"], ".2f")
        return jsonify({"emp_no": emp_no, "items": rows})

    # ---------------- 运维 / 对账 / 审计（只读） ----------------
    @app.get("/api/outbox/status")
    def outbox_status():
        with db_mysql.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT status, COUNT(*) n FROM outbox_events GROUP BY status")
                counts = {r["status"]: r["n"] for r in cur.fetchall()}
        return jsonify({
            "pending": counts.get("PENDING", 0),
            "done": counts.get("DONE", 0),
            "failed": counts.get("FAILED", 0),
        })

    @app.get("/api/reconcile")
    def reconcile_status():
        report = reconcile.run()
        # 将 MySQL SUM 返回的 Decimal 显式规范为整数，确保标准 JSON 序列化
        for key in ("watermark_before", "watermark_after"):
            wm = report.get(key)
            if isinstance(wm, dict):
                report[key] = {k: int(v) for k, v in wm.items()}
        return jsonify(report)

    @app.get("/api/operation-logs")
    def list_operation_logs():
        emp_no = request.args.get("emp_no") or None
        limit = query_int("limit", 20)
        if not 1 <= limit <= 100:
            raise ValidationError("limit 必须在 1–100 之间")
        logs = query_service.operation_logs(emp_no=emp_no, limit=limit)
        items = []
        for row in logs:
            item = dict(row)
            created = item.get("created_at")
            if isinstance(created, dt.datetime):
                if created.tzinfo is None:
                    created = created.replace(tzinfo=dt.timezone.utc)
                item["created_at"] = created.astimezone(dt.timezone.utc).isoformat()
            items.append(item)
        return jsonify({"items": items, "count": len(items)})

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("STAFF_HTTP_PORT", "5051")), debug=False)
