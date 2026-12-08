"""Compare sequence primitives in the isolated fixture. Never reset an existing sequence."""
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pymongo import ReturnDocument
from src import config, db_mongo, db_mysql
from src.services.employee_service import _next_emp_no


def compare():
    config.require_isolated()
    result={}
    for engine in ("mysql","mongo"):
        gate=threading.Barrier(10,timeout=15)
        def worker():
            gate.wait()
            if engine=="mysql":
                with db_mysql.transaction() as conn, conn.cursor() as cur:
                    return [_next_emp_no(cur) for _ in range(20)]
            coll=db_mongo.emp_no_counter()
            return [coll.find_one_and_update({"_id":"emp_no"},{"$inc":{"current_max":1}},
                                             return_document=ReturnDocument.AFTER)["current_max"] for _ in range(20)]
        start=time.perf_counter()
        with ThreadPoolExecutor(10) as pool:
            ids=[x for group in pool.map(lambda _:worker(),range(10)) for x in group]
        assert len(ids)==len(set(ids))==200, engine
        result[engine]={"unique":len(set(ids)),"seconds":time.perf_counter()-start}
    return result


if __name__=="__main__":
    print(compare())
