"""Try the production planner with synthetic inputs and no accounts."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import planner
import publish


def example(name, stats, coverage=None):
    checks = []
    if coverage is not None:
        checks.append(dict(name=f"Patch coverage {coverage}%", conclusion="success"))
    ci = planner.summarize_checks([dict(check_runs=checks)])
    # These examples use only file names, line counts and synthetic CI data.
    plan = planner.assess(stats, "", ci)
    roles = [seat["role"] for seat in plan["seats"]]
    suffix = "" if len(roles) == 1 else "s"
    print(f"{name}  ·  {plan['depth']} effort  ·  {len(roles)} role{suffix}")
    print("  " + " + ".join(roles))
    print("  " + ", ".join(plan["reasons"] or ["small documentation edit"]))
    print()
    return roles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--coverage", type=int, help="Try a different patch coverage percentage (0–100)"
    )
    args = parser.parse_args()
    if args.coverage is not None and not 0 <= args.coverage <= 100:
        parser.error("coverage must be between 0 and 100")
    print("CuttleCouncil  /  Offline demo  /  Synthetic PRs\n")
    example("Fix a README typo", "1\t1\tREADME.md")
    stats = "75\t15\tsrc/refunds.py"
    samples = [94, 65] if args.coverage is None else [args.coverage]
    for percent in samples:
        roles = example(f"Change refund logic · {percent}% patch coverage", stats, percent)
    print("Example receipt if the last role is unavailable")
    receipt = dict(
        reviewers=["demo"] * (len(roles) - 1), skipped=[dict(role=roles[-1])]
    )
    print(publish.pass_summary(receipt))
    print("\nNo GitHub requests, model calls or changes to your settings.")


if __name__ == "__main__":
    main()
