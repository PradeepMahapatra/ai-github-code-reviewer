import os
from pathlib import Path

UPLOAD_DIR = Path("/srv/uploads")


def make_thumbnail(filename: str) -> Path:
    target = UPLOAD_DIR / f"thumb_{filename}"
    os.system("convert " + str(UPLOAD_DIR / filename) + " -resize 128x128 " + str(target))
    return target
