from pathlib import Path

import yaml


def load_defaults() -> dict:
    return yaml.safe_load(Path("defaults.yaml").read_text(encoding="utf-8"))


def load_uploaded_config(text: str) -> dict:
    return yaml.load(text, Loader=yaml.Loader)
