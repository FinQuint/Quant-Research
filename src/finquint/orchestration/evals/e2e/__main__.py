"""End-to-end governed multi-agent campaign exit test (Phase 12).

    python -m finquint.orchestration.evals.e2e                   # compare with the baseline
    python -m finquint.orchestration.evals.e2e --write-baseline  # humans only

Exit status 1 when the scored result differs from the baseline or any criterion fails.
"""
import argparse
import sys

from . import BASELINE_PATH, document, load_baseline, write_baseline


def main(argv=None):
    parser = argparse.ArgumentParser(description="Score the Phase 12 end-to-end governed campaign.")
    parser.add_argument("--write-baseline", action="store_true", help="write baseline.json (humans only)")
    args = parser.parse_args(argv)
    if args.write_baseline:
        doc = write_baseline()
        print(f"wrote {BASELINE_PATH}; {doc['summary']}")
        return 0
    doc = document()
    baseline = load_baseline()
    problems = []
    if doc != baseline:
        problems.append("result differs from the baseline")
    problems += [f"{check} failed" for check, ok in sorted(doc["checks"].items()) if not ok]
    for check, ok in sorted(doc["checks"].items()):
        print(f"{'PASS' if ok else 'FAIL'}  {check}")
    print(f"summary: {doc['summary']}")
    for problem in problems:
        print(f"PROBLEM {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
