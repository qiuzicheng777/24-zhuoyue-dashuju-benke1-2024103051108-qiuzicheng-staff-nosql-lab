"""双库对账 CLI：打印差异清单，全部为 0 时退出码 0，否则 1。

用法：.venv/bin/python scripts/reconcile.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.services import reconcile


def main():
    report = reconcile.run()
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print("-" * 50)
    print(f"缺档 missing:   {len(report['missing'])}")
    print(f"薪资差异 salary: {len(report['salary_diff'])}")
    print(f"状态差异 status: {len(report['status_diff'])}")
    print(f"冗余 extra:     {len(report['extra'])}")
    print(f"差异合计:        {report['diff_total']}")
    if reconcile.is_clean(report):
        print("RESULT: CLEAN ✔ 两库一致")
        sys.exit(0)
    print(f"RESULT: {report['state']} ✘ 未达到静默一致")
    sys.exit(2 if report["state"] == "SYNCING" else 1)


if __name__ == "__main__":
    main()
