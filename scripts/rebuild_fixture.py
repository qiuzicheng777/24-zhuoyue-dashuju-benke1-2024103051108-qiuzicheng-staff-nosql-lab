"""Isolated rebuild drill. No permission to rebuild the live business database."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src import config, db_mongo
from src.services import projection


def rebuild():
    config.require_isolated()
    with projection.worker_lock() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) n FROM outbox_events WHERE status<>'DONE'")
        if cur.fetchone()["n"]:
            raise RuntimeError("Do not rebuild with incomplete events")
        cur.execute("SELECT event_id,aggregate_id,event_type,payload,created_at FROM outbox_events ORDER BY event_id")
        events=cur.fetchall()
        db=db_mongo.get_db()
        # Keep audit history and zero-department catalog. Never alter Outbox status.
        db.employees.delete_many({})
        departments={d["_id"]:d["dept_name"] for d in db.dept_stats.find({},{"dept_name":1})}
        for event in events:
            departments.update(projection.project(event,refresh=False))
        projection.recompute_dept_stats(departments)
        return len(events)


if __name__=="__main__":
    print("Isolated events replayed:",rebuild())
