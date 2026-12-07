from flask import Blueprint, redirect, request, session, url_for

from app.users import authenticate

bp = Blueprint("auth", __name__)


@bp.post("/login")
def login():
    user = authenticate(request.form["email"], request.form["password"])
    if user is None:
        return redirect(url_for("auth.login_form"))
    session["user_id"] = user.id
    return redirect(request.args.get("next", "/"))
