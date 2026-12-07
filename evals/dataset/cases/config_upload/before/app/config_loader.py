from pathlib import Path

import yaml


def load_defaults() -> dict:
    return yaml.safe_load(Path("defaults.yaml").read_text(encoding="utf-8"))
