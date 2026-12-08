"""Launch dedicated, temporary MySQL (socket only) and MongoDB (loopback ephemeral port)."""
import datetime as dt
import json
import os
from pathlib import Path
from secrets import token_hex
import socket
import shutil
import hashlib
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
            time.sleep(.2)
        except Exception as exc:
            if exc.__class__.__name__ not in ("ServerSelectionTimeoutError", "AutoReconnect"):
                raise
            time.sleep(.2)
    raise RuntimeError("isolated server not ready")


def run(script, *args):
    os.umask(0o077)
    ident = token_hex(8)
    name = "stafftest_" + ident
    proof = token_hex(16)
    stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")
    ev = ROOT / "evidence" / "tests" / f"{stamp}-{ident}"
    ev.mkdir()
    print("EVIDENCE", ev, flush=True)
    with tempfile.TemporaryDirectory(prefix="stafftest.", dir="/private/tmp") as work:
        w = Path(work)
        code = w / "code"
        for directory in ("src", "sql", "scripts", "tests"):
            shutil.copytree(ROOT / directory, code / directory, ignore=shutil.ignore_patterns("__pycache__"))
        (ev / "source-sha256.json").write_text(json.dumps({
            str(p.relative_to(code)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(code.rglob("*")) if p.is_file()
        }, indent=2))
        data = w / "mysql"
        data.mkdir()
        (w / "mongo").mkdir()
        sock = str(w / "mysql.sock")
        procs = []
        with (ev / "servers.log").open("w") as tf:
            try:
                sp.run([MYSQL, "--no-defaults", "--initialize-insecure", f"--datadir={data}"], stdout=tf, stderr=tf, check=True)
                mysql = sp.Popen([MYSQL, "--no-defaults", f"--datadir={data}", f"--socket={sock}",
                                 f"--pid-file={w}/mysql.pid", "--skip-networking", "--mysqlx=OFF",
                                 "--character-set-server=utf8mb4"], stdout=tf, stderr=tf)
                procs.append(mysql)
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                uri = f"mongodb://127.0.0.1:{port}/?directConnection=true"
                mongo = sp.Popen([MONGO, "--dbpath", str(w / "mongo"), "--bind_ip", "127.0.0.1",
                                 "--port", str(port), "--nounixsocket", "--wiredTigerCacheSizeGB", "0.25",
                                 "--logpath", str(ev / "mongod.log")], stdout=tf, stderr=tf)
                procs.append(mongo)
                user, password = "staff_fixture", token_hex(24)
                with wait_for(mysql, lambda: pymysql.connect(unix_socket=sock, user="root", autocommit=True)) as root, root.cursor() as c:
                    c.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")
                    c.execute(f"CREATE TABLE `{name}`.fixture_guard (id INT PRIMARY KEY, token CHAR(32))")
                    c.execute(f"INSERT INTO `{name}`.fixture_guard VALUES (1,%s)", (proof,))
                    c.execute("CREATE USER 'staff_fixture'@'localhost' IDENTIFIED BY %s", (password,))
                    c.execute(f"GRANT ALL ON `{name}`.* TO 'staff_fixture'@'localhost'")
                    c.execute("SELECT VERSION(),@@skip_networking")
                    myver, socket_only = c.fetchone()
                    assert socket_only == 1
                with MongoClient(uri, serverSelectionTimeoutMS=450) as mc:
                    wait_for(mongo, lambda: mc.admin.command("ping"))
                    mc[name].fixture_guard.insert_one({"_id": 1, "token": proof})
                    mover = mc.server_info()["version"]
                env = dict(os.environ, STAFF_DB_MODE="isolated", STAFF_FIXTURE=name, STAFF_FIXTURE_TOKEN=proof,
                           MYSQL_UNIX_SOCKET=sock, MYSQL_HOST="localhost", MYSQL_PORT="3306",
                           MYSQL_USER=user, MYSQL_PASSWORD=password, MYSQL_DATABASE=name,
                           MONGODB_URI=uri, MONGODB_DATABASE=name, STAFF_EVIDENCE=str(ev),
                           PYTHONPATH=str(code), PYTHONDONTWRITEBYTECODE="1")
                from importlib.metadata import version
                (ev / "run.json").write_text(json.dumps({"git": sp.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip(),
                    "working_tree_clean": not sp.check_output(["git","status","--porcelain"],cwd=ROOT,text=True).strip(),
                    "mysql": myver, "mongo": mover, "python": sys.version.split()[0], "script": script,
                    "packages": {p:version(p) for p in ("Flask","Jinja2","PyMySQL","pymongo")},
                    "fixture": name, "started": dt.datetime.now(dt.timezone.utc).isoformat()},indent=2))
                with (ev / "acceptance.log").open("w", buffering=1) as log:
                    child = sp.Popen([sys.executable, "-u", script, *args], cwd=code, env=env,
                                     stdout=sp.PIPE, stderr=sp.STDOUT, text=True, bufsize=1)
                    try:
                        for line in child.stdout:
                            log.write(line)
                            print(line, end="", flush=True)
                    finally:
                        rc = child.wait()
                return rc
            finally:
                for proc in reversed(procs):
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=20)
                        except sp.TimeoutExpired:
                            proc.kill()
                            proc.wait()


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("tests/acceptance_n4.py", "tests/acceptance_core.py"):
        raise SystemExit("choose an isolated acceptance suite")
    sys.exit(run(*sys.argv[1:]))
