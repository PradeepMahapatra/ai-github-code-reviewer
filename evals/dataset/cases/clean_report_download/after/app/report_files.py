from flask import Flask, request, send_from_directory

from app.auth import login_required

app = Flask(__name__)
REPORT_DIR = "/srv/reports"


@app.get("/reports/download")
@login_required
def download_report():
    return send_from_directory(REPORT_DIR, request.args.get("name", ""))
