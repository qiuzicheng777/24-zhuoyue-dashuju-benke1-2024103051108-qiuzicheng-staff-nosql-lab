"""针对正式前端页面、静态资源及新增只读接口（/api/info, /api/reconcile, /api/operation-logs）的回归测试。"""
import os
from pathlib import Path
from secrets import token_hex
import socket
import subprocess as sp
import sys
import tempfile
import time

import pymysql
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[1]
MYSQL = Path("/opt/homebrew/opt/mysql@8.0/bin/mysqld")
MONGO = Path("/opt/homebrew/bin/mongod")


def wait_for(process, action, seconds=25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"server exited {process.returncode}")
        try:
            return action()
        except (pymysql.MySQLError, OSError, RuntimeError):
            time.sleep(0.2)
        except Exception as exc:
            if exc.__class__.__name__ not in ("ServerSelectionTimeoutError", "AutoReconnect"):
                raise
            time.sleep(0.2)
    raise RuntimeError("isolated server not ready")


def run_assertions():
    from scripts.apply_schema import apply
    from src import config
    from src.app import create_app
    from src.services import projection as p

    config.require_isolated()
    apply()
    app = create_app()
    cli = app.test_client()

    # 1. 正式首页与本地静态资源
    r_home = cli.get("/")
    assert r_home.status_code == 200 and "text/html" in r_home.content_type
    html = r_home.get_data(as_text=True)
    assert "员工信息管理系统" in html
    assert "/static/css/app.css" in html
    assert "/static/js/app.js" in html
    # 确认无外部 CDN 链接
    assert "http://" not in html and "https://" not in html

    r_css = cli.get("/static/css/app.css")
    assert r_css.status_code == 200 and "--sidebar-bg" in r_css.get_data(as_text=True)

    r_js = cli.get("/static/js/app.js")
    assert r_js.status_code == 200 and "/api/reconcile" in r_js.get_data(as_text=True)

    # 2. 原接口摘要移至 /api/info
    r_info = cli.get("/api/info")
    assert r_info.status_code == 200
    info = r_info.get_json()
    assert "GET  /api/reconcile" in info["endpoints"] and "GET  /api/operation-logs" in info["endpoints"]

    # 3. 写入一条员工并同步，验证 /api/reconcile 与 /api/operation-logs
    r_create = cli.post("/api/employees", json={
        "name": "回归测试员",
        "dept_id": "D001",
        "salary": "12345.67",
        "hire_date": "2024-06-01",
        "profile": {"skills": ["Python"], "projects": [{"name": "测试项目"}], "certificates": ["软考"]},
    })
    assert r_create.status_code == 201
    emp_no = r_create.get_json()["emp_no"]

    # 同步前对账应返回 SYNCING
    r_rec_syncing = cli.get("/api/reconcile")
    assert r_rec_syncing.status_code == 200
    assert r_rec_syncing.get_json()["state"] == "SYNCING"

    # 运行一次投影
    with p.worker_lock() as conn:
        p.process_once(conn)

    # 同步后对账应返回 CLEAN，且 watermark 均为整数
    r_rec_clean = cli.get("/api/reconcile")
    assert r_rec_clean.status_code == 200
    rec = r_rec_clean.get_json()
    assert rec["state"] == "CLEAN" and rec["diff_total"] == 0
    assert rec["mysql_count"] == 1 and rec["mongo_count"] == 1
    assert isinstance(rec["watermark_after"]["pending"], int)

    # 操作日志只读接口与参数校验
    r_logs = cli.get(f"/api/operation-logs?emp_no={emp_no}&limit=10")
    assert r_logs.status_code == 200
    logs = r_logs.get_json()
    assert logs["count"] == 1 and logs["items"][0]["action"] == "create"
    assert logs["items"][0]["emp_no"] == emp_no

    assert cli.get("/api/operation-logs?limit=0").status_code == 400
    assert cli.get("/api/operation-logs?limit=101").status_code == 400
    assert cli.get("/api/operation-logs?limit=abc").status_code == 400
    assert cli.post("/api/reconcile").status_code == 405
    assert cli.post("/api/operation-logs").status_code == 405

    print("PASS web_and_api_regression: /, /static/*, /api/info, /api/reconcile, /api/operation-logs", flush=True)


def main():
    if os.getenv("STAFF_RUN_INNER") == "1":
        run_assertions()
        return 0

    os.umask(0o077)
    ident = token_hex(8)
    name = "stafftest_" + ident
    proof = token_hex(16)
    with tempfile.TemporaryDirectory(prefix="stafftest.", dir="/private/tmp") as work:
        w = Path(work)
        (w / "mysql").mkdir()
        (w / "mongo").mkdir()
        sock = str(w / "mysql.sock")
        procs = []
        with (w / "servers.log").open("w") as tf:
            try:
                sp.run([MYSQL, "--no-defaults", "--initialize-insecure", f"--datadir={w / 'mysql'}"], stdout=tf, stderr=tf, check=True)
                mysql = sp.Popen([MYSQL, "--no-defaults", f"--datadir={w / 'mysql'}", f"--socket={sock}",
                                  f"--pid-file={w}/mysql.pid", "--skip-networking", "--mysqlx=OFF",
                                  "--character-set-server=utf8mb4"], stdout=tf, stderr=tf)
                procs.append(mysql)
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    mongo_port = s.getsockname()[1]
                uri = f"mongodb://127.0.0.1:{mongo_port}/?directConnection=true"
                mongo = sp.Popen([MONGO, "--dbpath", str(w / "mongo"), "--bind_ip", "127.0.0.1",
                                  "--port", str(mongo_port), "--nounixsocket", "--wiredTigerCacheSizeGB", "0.25",
                                  "--logpath", str(w / "mongod.log")], stdout=tf, stderr=tf)
                procs.append(mongo)
                user, password = "staff_fixture", token_hex(24)
                with wait_for(mysql, lambda: pymysql.connect(unix_socket=sock, user="root", autocommit=True)) as root, root.cursor() as c:
                    c.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")
                    c.execute(f"CREATE TABLE `{name}`.fixture_guard (id INT PRIMARY KEY, token CHAR(32))")
                    c.execute(f"INSERT INTO `{name}`.fixture_guard VALUES (1,%s)", (proof,))
                    c.execute("CREATE USER 'staff_fixture'@'localhost' IDENTIFIED BY %s", (password,))
                    c.execute(f"GRANT ALL ON `{name}`.* TO 'staff_fixture'@'localhost'")
                with MongoClient(uri, serverSelectionTimeoutMS=450) as mc:
                    wait_for(mongo, lambda: mc.admin.command("ping"))
                    mc[name].fixture_guard.insert_one({"_id": 1, "token": proof})
                env = dict(os.environ, STAFF_RUN_INNER="1", STAFF_DB_MODE="isolated",
                           STAFF_FIXTURE=name, STAFF_FIXTURE_TOKEN=proof,
                           MYSQL_UNIX_SOCKET=sock, MYSQL_HOST="localhost", MYSQL_PORT="3306",
                           MYSQL_USER=user, MYSQL_PASSWORD=password, MYSQL_DATABASE=name,
                           MONGODB_URI=uri, MONGODB_DATABASE=name,
                           PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
                r = sp.run([sys.executable, "-u", __file__], cwd=ROOT, env=env)
                return r.returncode
            finally:
                for proc in reversed(procs):
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except sp.TimeoutExpired:
                            proc.kill()
                            proc.wait()


if __name__ == "__main__":
    sys.exit(main())
