"""Import the approved dependencies and verify Flask and Jinja without listening."""
import platform
import sys
from importlib.metadata import version

import jinja2
import pymongo
import pymysql
from flask import Flask, render_template_string

if sys.version_info[:2] != (3, 12) or sys.prefix == sys.base_prefix:
    raise RuntimeError("Expected Python 3.12 in a virtual environment")
print(f"Python {platform.python_version()} {platform.machine()}")
for name in ("Flask", "Jinja2", "Werkzeug", "PyMySQL", "pymongo", "cryptography"):
    print(f"{name} {version(name)}")
if not (version("Flask").startswith("2.") and jinja2.Environment and callable(pymongo.MongoClient) and callable(pymysql.connect)):
    raise RuntimeError("Package version or import check failed")

app = Flask(__name__)

@app.get("/env-smoke")
def env_smoke():
    return render_template_string("ready: {{ marker }}", marker="<demo>")

with app.test_client() as client:
    response = client.get("/env-smoke")
    if response.status_code != 200 or response.get_data(as_text=True) != "ready: &lt;demo&gt;":
        raise RuntimeError("Unexpected Flask/Jinja response")
print("PASS Flask test_client HTTP 200, Jinja rendering and escaping, driver imports")
