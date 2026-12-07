"""Flask 应用：命令侧 JSON API（写 MySQL + Outbox）+ 查询侧 JSON API（读 MongoDB）。

本轮不开发正式前端页面，仅提供可演示、可测试的 REST 接口；
请求内绝不直接双写（A1），跨库同步由独立 Worker 完成。
"""
from flask import Flask, jsonify, request

from . import db_mysql
from .errors import ConflictError, NotFoundError, ValidationError
from .services import employee_service, projection, query_service


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    app.config["JSON_AS_ASCII"] = False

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

    # ---------------- 根 / 健康 ----------------
    @app.get("/")
    def index():
        return jsonify({
            "project": "staff-nosql-lab 项目二：员工信息管理系统",
            "architecture": "MySQL 权威库 + Outbox + MongoDB 派生库（单向最终一致）",
            "endpoints": {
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
            },
        })

    # ---------------- 查询侧（读 Mongo） ----------------
    @app.get("/api/employees")
    def list_employees():
        page = int(request.args.get("page", 1))
        size = int(request.args.get("size", 20))
        sort = request.args.get("sort", "emp_no")
        desc = request.args.get("desc", "0") in ("1", "true", "True")
        data = query_service.list_employees(
            page=page, size=size,
            dept_id=request.args.get("dept_id") or None,
            hire_from=request.args.get("hire_from") or None,
            hire_to=request.args.get("hire_to") or None,
            sort=sort, desc=desc,
            include_deleted=request.args.get("include_deleted", "0") in ("1", "true"),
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
        body = request.get_json(silent=True) or {}
        operator = body.pop("operator", "api")
        emp_no = employee_service.create_employee(body, operator=operator)
        return jsonify({"emp_no": emp_no, "status": "accepted",
                        "note": "已写入权威库并生成 Outbox 事件，MongoDB 由 Worker 异步投影"}), 201

    @app.put("/api/employees/<emp_no>")
    def update_employee(emp_no):
        body = request.get_json(silent=True) or {}
        if "expected_version" not in body:
            return jsonify({"error": "validation_error", "message": "缺少 expected_version"}), 400
        expected_version = int(body.pop("expected_version"))
        operator = body.pop("operator", "api")
        after = employee_service.update_employee(emp_no, body, operator=operator,
                                                 expected_version=expected_version)
        return jsonify({"emp_no": emp_no, "status": "accepted", "after": after})

    @app.delete("/api/employees/<emp_no>")
    def delete_employee(emp_no):
        body = request.get_json(silent=True) or {}
        operator = body.get("operator", "api") if isinstance(body, dict) else "api"
        after = employee_service.delete_employee(emp_no, operator=operator)
        return jsonify({"emp_no": emp_no, "status": "deleted", "after": after})

    @app.post("/api/employees/<emp_no>/restore")
    def restore_employee(emp_no):
        body = request.get_json(silent=True) or {}
        operator = body.get("operator", "api") if isinstance(body, dict) else "api"
        after = employee_service.restore_employee(emp_no, operator=operator)
        return jsonify({"emp_no": emp_no, "status": "restored", "after": after})

    @app.get("/api/employees/<emp_no>/salary-changes")
    def salary_changes(emp_no):
        with db_mysql.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT change_id, emp_no, old_salary, new_salary, changed_at, operator "
                    "FROM salary_changes WHERE emp_no=%s ORDER BY changed_at DESC",
                    (emp_no,),
                )
                rows = cur.fetchall()
        for r in rows:
            r["old_salary"] = float(r["old_salary"])
            r["new_salary"] = float(r["new_salary"])
        return jsonify({"emp_no": emp_no, "items": rows})

    # ---------------- 运维 / 演示 ----------------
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

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
