"""Re-evaluate raw rollouts and write the kept, rejected, and audit datasets."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path
import random
from tempfile import NamedTemporaryFile

from .generate import DEFAULT_RAW_PATH, read_rollouts
from .tasks import generate_task
from .verifier import normalize_sql, verify_v1, verify_v2


def _write_lines(path: Path, lines) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary_path = Path(file.name)
        try:
            file.writelines(lines)
            file.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    _write_lines(path, (json.dumps(row) + "\n" for row in rows))


def evaluate_rollouts(
    raw_path: Path, kept_path: Path, rejected_path: Path, stats_path: Path,
    audit_sample_path: Path | None = None, audit_n: int = 25,
) -> dict:
    paths = [raw_path, kept_path, rejected_path, stats_path]
    if audit_sample_path is not None:
        paths.append(audit_sample_path)
    if len({path.resolve() for path in paths}) != len(paths):
        raise ValueError("Raw and output paths must be distinct.")
    if audit_n < 0:
        raise ValueError("audit_n must be nonnegative.")

    with raw_path.open("rb") as file:
        raw, _, _ = read_rollouts(file)

    tasks = {}
    kept, rejected, graded = [], [], []
    seen_sql = set()
    failure_reasons = Counter()
    task_outcomes = defaultdict(list)
    v1_pass = v2_pass = v1_pass_v2_fail = 0

    for row in raw:
        seed = row["seed"]
        if seed not in tasks:
            tasks[seed] = generate_task(seed)
        task = tasks[seed]
        v1 = verify_v1(row["raw_output"], task)
        v2 = verify_v2(row["raw_output"], task)
        v1_pass += v1.passed
        v2_pass += v2.passed
        v1_pass_v2_fail += v1.passed and not v2.passed
        task_outcomes[seed].append(v2.passed)

        record = {
            **row, "template_id": task.template_id, "prompt": task.prompt,
            "v1": asdict(v1), "v2": asdict(v2),
        }
        graded.append(record)
        if not v2.passed:
            failure_reasons[v2.reason] += 1
            rejected.append(record)
            continue
        key = (seed, normalize_sql(v2.extracted_sql))
        if key not in seen_sql:
            seen_sql.add(key)
            kept.append(record)

    tasks_all_pass = sum(all(outcomes) for outcomes in task_outcomes.values())
    tasks_all_fail = sum(not any(outcomes) for outcomes in task_outcomes.values())
    attempt_counts = Counter(len(outcomes) for outcomes in task_outcomes.values())
    stats = {
        "total_tasks": len(tasks),
        "k": next(iter(attempt_counts)) if len(attempt_counts) == 1 else None,
        "attempts_per_task_distribution": {
            str(attempts): count for attempts, count in sorted(attempt_counts.items())
        },
        "total_rollouts": len(raw),
        "v1_pass": v1_pass,
        "v2_pass": v2_pass,
        "v2_pass_rate": v2_pass / len(raw) if raw else 0.0,
        "v1_pass_v2_fail": v1_pass_v2_fail,
        "kept_after_dedupe": len(kept),
        "duplicates_removed": v2_pass - len(kept),
        "rejected": len(rejected),
        "tasks_all_pass": tasks_all_pass,
        "tasks_all_fail": tasks_all_fail,
        "tasks_mixed": len(tasks) - tasks_all_pass - tasks_all_fail,
        "fail_reasons": dict(sorted(failure_reasons.items())),
    }
    _write_jsonl(kept_path, kept)
    _write_jsonl(rejected_path, rejected)
    if audit_sample_path is not None:
        audit = random.Random(42).sample(graded, min(audit_n, len(graded)))
        _write_jsonl(audit_sample_path, audit)
    _write_lines(stats_path, [json.dumps(stats, indent=2) + "\n"])
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW_PATH)
    parser.add_argument("--kept", type=Path, default=Path("data/dataset_kept.jsonl"))
    parser.add_argument("--rejected", type=Path, default=Path("data/dataset_rejected.jsonl"))
    parser.add_argument("--stats", type=Path, default=Path("data/stats_summary.json"))
    parser.add_argument("--audit", type=Path, default=Path("data/human_audit_sample.jsonl"))
    parser.add_argument("--audit-n", type=int, default=25)
    args = parser.parse_args()
    try:
        stats = evaluate_rollouts(args.raw, args.kept, args.rejected, args.stats, args.audit, args.audit_n)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print("| Metric | Value |")
    print("| --- | --- |")
    for metric, value in stats.items():
        print(f"| {metric} | {json.dumps(value)} |")


if __name__ == "__main__":
    main()
