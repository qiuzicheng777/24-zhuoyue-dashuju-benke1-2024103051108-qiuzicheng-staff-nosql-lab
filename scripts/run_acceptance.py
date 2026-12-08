"""Safe acceptance entry: always spawns private database servers before loading app code."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "tests"))
from isolated_runner import run

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("suite",choices=("core","n4"))
    args=parser.parse_args()
    sys.exit(run(f"tests/acceptance_{args.suite}.py"))
