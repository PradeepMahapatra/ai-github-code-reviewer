import os

from flask import Flask, abort, request, send_file

from app.auth import login_required

app = Flask(__name__)
REPORT_DIR = "/srv/reports"


@app.get("/reports/download")
@login_required
def download_report():
    path = os.path.join(REPORT_DIR, request.args.get("name", ""))
    if not os.path.isfile(path):
        abort(404)
    return send_file(path)
