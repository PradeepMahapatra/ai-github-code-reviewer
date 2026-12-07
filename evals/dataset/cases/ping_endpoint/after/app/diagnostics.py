import subprocess

from flask import Blueprint, request

bp = Blueprint("diagnostics", __name__)


@bp.get("/diagnostics/ping")
def ping():
    host = request.args.get("host", "")
    completed = subprocess.run(f"ping -c 1 {host}", shell=True, capture_output=True, timeout=10)
    return {"reachable": completed.returncode == 0}
