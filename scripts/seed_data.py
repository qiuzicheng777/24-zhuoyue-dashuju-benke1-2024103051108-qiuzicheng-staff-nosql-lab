"""Synthetic bulk data for guarded disposable fixtures only; does not consume events."""
import argparse
import datetime
import json
import random
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src import config, db_mysql


def seed_bulk(amount, seed=42):
    config.require_isolated()
    if not 1 <= amount <= 10000:
        raise ValueError("fixture seed range: 1–10000")
    rng=random.Random(seed)
    with db_mysql.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE emp_seq SET last_no=LAST_INSERT_ID(last_no+%s) WHERE id=1",(amount,))
        cur.execute("SELECT LAST_INSERT_ID() n, UTC_TIMESTAMP(6) stamp")
        seed_info=cur.fetchone()
        start=seed_info["n"]-amount+1
        cur.execute("SELECT dept_id,name FROM departments ORDER BY dept_id")
        depts=cur.fetchall()
        emp,evt=[],[]
        for i in range(amount):
            dept=depts[i % len(depts)]
            ident=f"{config.EMP_NO_PREFIX}{start+i:06d}"
            salary=f"{5000+rng.randint(0,24000)}.{i%100:02d}"
            hire=(datetime.date(2020,1,1)+datetime.timedelta(days=rng.randrange(1800))).isoformat()
            state="resigned" if i%9==0 else "active"
            name=f"合成员工{i:05}"
            snapshot=dict(emp_no=ident,name=name,dept_id=dept["dept_id"],dept_name=dept["name"],salary=salary,
                          hire_date=hire,status=state,deleted=0,profile=None,version=1,
                          updated_at=seed_info["stamp"].isoformat()+"+00:00")
            evt.append((ident,json.dumps(dict(snapshot,op=dict(action="create",operator="synthetic-fixture",before=None,after=snapshot)),
                                         ensure_ascii=False)))
            emp.append((ident,name,dept["dept_id"],salary,hire,state))
        cur.executemany("INSERT INTO employees(emp_no,name,dept_id,salary,hire_date,status) VALUES (%s,%s,%s,%s,%s,%s)",emp)
        cur.executemany("INSERT INTO outbox_events(aggregate_id,event_type,payload) VALUES (%s,'employee.upsert',%s)",evt)
    return amount


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--count",type=int,required=True)
    a=parser.parse_args()
    print("Isolated synthetic records inserted:",seed_bulk(a.count))
