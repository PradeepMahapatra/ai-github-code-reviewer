from pathlib import Path


def count_errors(log_dir: Path) -> int:
    total = 0
    for path in sorted(log_dir.glob("*.log")):
        handle = open(path, encoding="utf-8")
        total += sum(1 for line in handle if "ERROR" in line)
    return total
