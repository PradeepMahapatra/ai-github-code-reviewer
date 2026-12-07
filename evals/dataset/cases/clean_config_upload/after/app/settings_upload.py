from pathlib import Path

import yaml


def load_defaults() -> dict:
    return yaml.safe_load(Path("defaults.yaml").read_text(encoding="utf-8"))


def load_uploaded_config(text: str) -> dict:
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("config must be a mapping")
    return data
