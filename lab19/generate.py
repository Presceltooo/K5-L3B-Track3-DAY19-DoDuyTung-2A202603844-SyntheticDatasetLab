"""Generate and append Gemini rollouts, resuming by seed and zero-based attempt."""

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import time
from typing import BinaryIO

from .env import WarehouseSQLEnv
from .gemini_client import generate_content, load_api_key

DEFAULT_RAW_PATH = Path("data/raw_rollouts.jsonl")


def read_rollouts(file: BinaryIO) -> tuple[list[dict], int, bool]:
    """Read complete records and return their end offset and final newline state."""
    records = []
    valid_end = file.tell()
    ends_in_newline = True
    for line_number, line in enumerate(iter(file.readline, b""), 1):
        ends_in_newline = line.endswith(b"\n")
        if line.strip():
            try:
                row = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                if not ends_in_newline:
                    return records, valid_end, True
                raise ValueError(f"Invalid JSONL at line {line_number}.") from None
            if (
                not isinstance(row, dict)
                or type(row.get("seed")) is not int
                or type(row.get("attempt")) is not int
                or row["attempt"] < 0
                or not isinstance(row.get("raw_output"), str)
            ):
                raise ValueError(f"Invalid rollout fields at JSONL line {line_number}.")
            records.append(row)
        valid_end = file.tell()
    return records, valid_end, ends_in_newline


def run_generation(
    seeds: list[int], k: int, model: str, temperature: float, output_path: Path,
    delay: float, client_fn=None, overwrite: bool = False,
) -> dict:
    if k <= 0:
        raise ValueError("k must be positive.")
    if not math.isfinite(delay) or delay < 0:
        raise ValueError("delay must be finite and nonnegative.")

    client = generate_content if client_fn is None else client_fn
    api_key = None if client_fn is None else ""
    generated = skipped = 0
    env = WarehouseSQLEnv()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("a+b") as file:
        # Hold the writer lock across resume and append so invocations cannot
        # request or record the same pending attempt concurrently.
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        if overwrite:
            file.truncate(0)
        records, valid_end, ends_in_newline = read_rollouts(file)
        recorded = {(row["seed"], row["attempt"]) for row in records}

        for seed in dict.fromkeys(seeds):
            pending = [attempt for attempt in range(k) if (seed, attempt) not in recorded]
            skipped += k - len(pending)
            if not pending:
                continue
            if api_key is None:
                api_key = load_api_key()
            task = env.reset(seed)
            for attempt in pending:
                if generated and delay:
                    time.sleep(delay)
                raw_output = client(task.prompt, model, temperature, api_key)
                if not isinstance(raw_output, str):
                    raise TypeError("Gemini client must return text.")
                row = {
                    "seed": seed, "attempt": attempt, "template_id": task.template_id,
                    "model": model, "temperature": temperature, "raw_output": raw_output,
                }
                line = (json.dumps(row) + "\n").encode("utf-8")
                if not generated:
                    file.seek(0, os.SEEK_END)
                    if file.tell() > valid_end:
                        file.truncate(valid_end)
                    if not ends_in_newline:
                        line = b"\n" + line
                file.write(line)
                file.flush()
                os.fsync(file.fileno())
                generated += 1

    return {"generated": generated, "skipped": skipped}


def _parse_seeds(value: str) -> list[int]:
    try:
        start, stop = map(int, value.split(":"))
        if start < stop:
            return list(range(start, stop))
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Expected an increasing START:STOP seed range.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=_parse_seeds, default="0:30")
    parser.add_argument("--k", type=int, default=4)
    parser.add_argument("--model", default="gemini-2.5-flash-lite")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--delay", type=float, default=4.5)
    parser.add_argument("--output", type=Path, default=DEFAULT_RAW_PATH)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    try:
        stats = run_generation(
            args.seeds, args.k, args.model, args.temperature, args.output,
            args.delay, overwrite=args.overwrite,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
