"""Run exactly one consumer for the configured MySQL schema."""
import argparse
import csv
import logging
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src import config
from src.services import projection

running = True


def stop(*_):
    global running
    running = False


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--once", action="store_true")
    args.add_argument("--latency", type=Path)
    args.add_argument("--batch", type=int, default=config.OUTBOX_BATCH_SIZE)
    args = args.parse_args()
    if not (1 <= args.batch <= 500):
        raise SystemExit("batch must be between 1 and 500")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with projection.worker_lock() as conn:
            fp = args.latency.open("x", newline="") if args.latency else None
            try:
                writer = csv.DictWriter(fp, fieldnames=("event_id", "attempt", "created_at", "completed_at", "delay_us")) if fp else None
                if writer:
                    writer.writeheader()
                    fp.flush()
                print("WORKER_READY", flush=True)
                while running:
                    stats = projection.process_once(conn, args.batch)
                    if writer:
                        writer.writerows(stats["done"])
                        fp.flush()
                    if stats["done"] or stats["failed"] or stats["retried"]:
                        print(f"DONE={len(stats['done'])} RETRY={stats['retried']} FAILED={stats['failed']}", flush=True)
                    if args.once:
                        break
                    if not stats["done"]:
                        time.sleep(config.OUTBOX_POLL_INTERVAL)
            finally:
                if fp:
                    fp.close()
    except projection.WorkerBusy as exc:
        print(f"WORKER_BUSY: {exc}", file=sys.stderr)
        return 3
    except Exception:
        logging.exception("WORKER_EXIT: rerun to resume pending events")
        return 1
    print("WORKER_STOPPED", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
