"""Outbox 投影 Worker（独立进程）。

用法：
  .venv/bin/python scripts/run_worker.py            # 持续运行，直到 Ctrl-C
  .venv/bin/python scripts/run_worker.py --once     # 只处理一批，用于测试
  .venv/bin/python scripts/run_worker.py --latency /tmp/lat.csv  # 记录每条事件同步延迟到 CSV
"""
import argparse
import csv
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import config
from src.services import projection

running = True


def _stop(signum, frame):
    global running
    running = False
    print("\n[worker] received stop signal, finishing current batch...", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="只处理一批后退出")
    parser.add_argument("--latency", metavar="FILE", help="把每条事件的同步延迟写入 CSV")
    parser.add_argument("--batch", type=int, default=config.OUTBOX_BATCH_SIZE)
    args = parser.parse_args()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    lat_fp = None
    writer = None
    if args.latency:
        lat_fp = open(args.latency, "w", newline="")
        writer = csv.writer(lat_fp)
        writer.writerow(["event_order", "latency_ms"])

    order = 0
    idle = 0
    print(f"[worker] start db={config.MONGODB_DATABASE} batch={args.batch} "
          f"poll={config.OUTBOX_POLL_INTERVAL}s", flush=True)
    while running:
        stats = projection.process_once(batch=args.batch)
        if stats["processed"]:
            idle = 0
            for ms in stats["latencies_ms"]:
                order += 1
                if writer:
                    writer.writerow([order, f"{ms:.3f}"])
            print(f"[worker] done={stats['done']} retried={stats['retried']} "
                  f"failed={stats['failed']} pending≈{projection.pending_count()}", flush=True)
        else:
            idle += 1
            if idle % 20 == 0:
                print(f"[worker] idle, pending={projection.pending_count()}", flush=True)
            time.sleep(config.OUTBOX_POLL_INTERVAL)
        if args.once:
            break

    if lat_fp:
        lat_fp.close()
    print("[worker] stopped", flush=True)


if __name__ == "__main__":
    main()
