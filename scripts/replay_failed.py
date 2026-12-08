"""Requeue a single known failed event after an operator has resolved its cause."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src import config
from src.services.projection import replay_failed

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--target",required=True)
    p.add_argument("--event-id",required=True,type=int)
    p.add_argument("--confirm-replay",required=True,type=int)
    a=p.parse_args()
    if a.target!=config.MYSQL["database"] or a.event_id!=a.confirm_replay or a.event_id<1:
        raise SystemExit("target or event acknowledgement mismatch")
    if config.ISOLATED:
        config.require_isolated()
    if not replay_failed(a.event_id):
        raise SystemExit("event is not FAILED; no change")
    print(f"REQUEUED event_id={a.event_id}; restart Worker to process it")
