"""启动独立隔离的双库联调环境（临时 MySQL socket + 临时 MongoDB + Worker + Flask 5051）。

绝对不触碰原有业务库 staff_lab，也不直写 MongoDB：
所有初始演示员工均经由 employee_service 写入 MySQL + Outbox，由真实 Worker 异步投影。
"""
import argparse
import os
from pathlib import Path
from secrets import token_hex
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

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


def seed_demo_employees(env):
    """通过权威服务写入覆盖 5 个部门、超过 20 条（便于测试分页）的真实员工数据。"""
    code = r"""
from src.services import employee_service as svc

samples = [
    ("张明远", "D001", "18500.00", "2022-03-15", {"skills": ["Python", "MySQL", "MongoDB", "分布式系统"], "projects": [{"name": "员工主数据中台", "role": "架构负责人"}, {"name": "Outbox 异步投影引擎", "role": "核心开发"}], "certificates": ["系统架构设计师", "MongoDB 认证开发"]}),
    ("李思涵", "D001", "15800.00", "2022-07-01", {"skills": ["Python", "Flask", "Docker"], "projects": [{"name": "人事管理后台", "role": "全栈开发"}], "certificates": ["软件设计师"]}),
    ("王景行", "D001", "14200.50", "2023-02-20", {"skills": ["Go", "SQL 优化"], "projects": [{"name": "报表聚合优化", "role": "后端开发"}]}),
    ("陈若溪", "D001", "12600.00", "2023-09-10", {"skills": ["JavaScript", "CSS", "可视化"]}),
    ("赵子昂", "D001", "16900.00", "2024-01-08", None),
    ("周婉清", "D001", "13400.00", "2024-05-12", {"certificates": ["信息系统项目管理师"]}),
    ("吴承宇", "D002", "11800.00", "2022-04-18", {"skills": ["品牌策划", "渠道拓展"], "projects": [{"name": "华东区市场推广", "role": "项目经理"}]}),
    ("郑嘉禾", "D002", "10500.00", "2022-11-03", {"skills": ["数据分析", "SEM"]}),
    ("孙语桐", "D002", "9800.00", "2023-06-14", None),
    ("胡致远", "D002", "13200.00", "2024-02-26", {"skills": ["大客户营销", "方案宣讲"], "certificates": ["高级营销师"]}),
    ("朱安宁", "D002", "11200.00", "2024-08-05", {"projects": [{"name": "秋季招新活动", "role": "执行负责人"}]}),
    ("徐知微", "D003", "10800.00", "2022-05-22", {"skills": ["招聘配置", "员工关系"], "certificates": ["一级人力资源管理师"]}),
    ("马清扬", "D003", "9600.00", "2023-03-11", {"skills": ["薪酬绩效", "Excel 建模"]}),
    ("郭书瑶", "D003", "8900.00", "2023-10-19", None),
    ("何俊哲", "D003", "11500.00", "2024-04-02", {"skills": ["组织发展", "培训体系"], "projects": [{"name": "新人培养计划", "role": "负责人"}]}),
    ("高雅雯", "D004", "14600.00", "2022-01-12", {"skills": ["成本核算", "税务筹划"], "certificates": ["注册会计师 CPA", "中级会计师"]}),
    ("林浩然", "D004", "12400.00", "2022-09-08", {"skills": ["预算管理", "财务分析"]}),
    ("梁诗琪", "D004", "11100.00", "2023-08-21", None),
    ("宋嘉明", "D004", "13500.00", "2024-03-14", {"skills": ["审计内控"], "certificates": ["中级审计师"]}),
    ("唐悦然", "D005", "11900.00", "2022-06-30", {"skills": ["用户增长", "活动运营"], "projects": [{"name": "会员留存提升", "role": "主负责"}]}),
    ("许博文", "D005", "10200.00", "2023-01-17", {"skills": ["内容运营", "社群管理"]}),
    ("韩雪菲", "D005", "9500.00", "2023-11-28", None),
    ("冯毅恒", "D005", "12800.00", "2024-06-09", {"skills": ["商业分析", "SQL"], "projects": [{"name": "运营看板建设", "role": "数据分析"}]}),
    ("邓语嫣", "D001", "15100.00", "2024-09-01", {"skills": ["测试自动化", "性能压测"], "certificates": ["ISTQB 认证"]}),
    ("曹景明", "D002", "10900.00", "2024-10-15", {"skills": ["内容营销"]}),
]

created = []
for name, dept, salary, hire_date, profile in samples:
    emp_no = svc.create_employee(
        {"name": name, "dept_id": dept, "salary": salary, "hire_date": hire_date, "profile": profile},
        operator="local-demo",
    )
    created.append(emp_no)

# 为首条员工制造一条历史调薪记录，方便直接演示流水追溯
svc.update_employee(created[0], {"salary": "19800.00"}, operator="local-demo", expected_version=1)
# 为一条员工设置离职状态，便于直观展示在职与离职状态区分
svc.update_employee(created[8], {"status": "resigned"}, operator="local-demo", expected_version=1)
print(f"SEEDED {len(created)} employees", flush=True)
"""
    sp.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description="启动独立隔离双库联调环境")
    parser.add_argument("--port", type=int, default=5051, help="Flask HTTP 监听端口（默认 5051）")
    parser.add_argument("--no-seed", action="store_true", help="不预置初始演示员工")
    args = parser.parse_args()

    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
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

        def cleanup(*_):
            for proc in reversed(procs):
                if proc.poll() is None:
                    proc.terminate()
            for proc in reversed(procs):
                try:
                    proc.wait(timeout=10)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            raise SystemExit(0)

        signal.signal(signal.SIGINT, cleanup)
        signal.signal(signal.SIGTERM, cleanup)

        log_file = (w / "servers.log").open("w")
        try:
            sp.run(
                [MYSQL, "--no-defaults", "--initialize-insecure", f"--datadir={w / 'mysql'}"],
                stdout=log_file, stderr=log_file, check=True,
            )
            mysql = sp.Popen(
                [
                    MYSQL, "--no-defaults", f"--datadir={w / 'mysql'}", f"--socket={sock}",
                    f"--pid-file={w}/mysql.pid", "--skip-networking", "--mysqlx=OFF",
                    "--character-set-server=utf8mb4",
                ],
                stdout=log_file, stderr=log_file,
            )
            procs.append(mysql)

            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                mongo_port = s.getsockname()[1]
            uri = f"mongodb://127.0.0.1:{mongo_port}/?directConnection=true"
            mongo = sp.Popen(
                [
                    MONGO, "--dbpath", str(w / "mongo"), "--bind_ip", "127.0.0.1",
                    "--port", str(mongo_port), "--nounixsocket", "--wiredTigerCacheSizeGB", "0.25",
                    "--logpath", str(w / "mongod.log"),
                ],
                stdout=log_file, stderr=log_file,
            )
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

            env = dict(
                os.environ,
                STAFF_DB_MODE="isolated",
                STAFF_FIXTURE=name,
                STAFF_FIXTURE_TOKEN=proof,
                MYSQL_UNIX_SOCKET=sock,
                MYSQL_HOST="localhost",
                MYSQL_PORT="3306",
                MYSQL_USER=user,
                MYSQL_PASSWORD=password,
                MYSQL_DATABASE=name,
                MONGODB_URI=uri,
                MONGODB_DATABASE=name,
                STAFF_HTTP_PORT=str(args.port),
                PYTHONPATH=str(ROOT),
                PYTHONDONTWRITEBYTECODE="1",
            )

            sp.run([sys.executable, "scripts/apply_schema.py", "--target", name], cwd=ROOT, env=env, check=True)
            if not args.no_seed:
                seed_demo_employees(env)

            worker = sp.Popen([sys.executable, "scripts/run_worker.py"], cwd=ROOT, env=env)
            procs.append(worker)

            web = sp.Popen([sys.executable, "-m", "src.app"], cwd=ROOT, env=env)
            procs.append(web)

            opener = build_opener(ProxyHandler({}))
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                if worker.poll() is not None or web.poll() is not None:
                    raise RuntimeError("demo Worker or Web exited during startup")
                try:
                    with opener.open(f"http://127.0.0.1:{args.port}/api/info", timeout=0.5) as response:
                        if response.status == 200:
                            # Allow a bind failure to surface even if the port is already serving HTTP.
                            time.sleep(0.1)
                            if web.poll() is not None or worker.poll() is not None:
                                raise RuntimeError("demo process exited")
                            break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("demo HTTP did not become ready")
            print(f"DEMO_ENV_READY http://127.0.0.1:{args.port} db={name} mongo_port={mongo_port}", flush=True)
            return web.wait()
        finally:
            log_file.close()
            for proc in reversed(procs):
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except sp.TimeoutExpired:
                        proc.kill()
                        proc.wait()


if __name__ == "__main__":
    main()
