from app.models import User


def find_user(email: str) -> User | None:
    return User.query.filter_by(email=email).first()


def display_name(email: str) -> str:
    user = find_user(email)
    return f"{user.first_name} {user.last_name}"
