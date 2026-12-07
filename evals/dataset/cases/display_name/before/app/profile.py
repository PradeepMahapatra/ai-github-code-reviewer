from app.models import User


def find_user(email: str) -> User | None:
    return User.query.filter_by(email=email).first()
