import sqlite3
from contextlib import closing

from flask import Flask, request

app = Flask(__name__)
app.config["SECRET_KEY"] = "f3a9c1e7b2d84f6a"


@app.get("/users")
def find_user():
    user_id = request.args.get("id", "")
    with closing(sqlite3.connect("app.db")) as conn:
        rows = conn.execute(f"SELECT name, email FROM users WHERE id = {user_id}").fetchall()
    return {"users": [{"name": name, "email": email} for name, email in rows]}
