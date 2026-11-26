"""Mint a dev JWT: python -m scripts.make_token <user_id> [--hours 24]"""

import argparse
from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import User
from app.db.session import get_engine


def make_token(user_id: str, role: str, hours: int = 24) -> str:
    claims = {"sub": user_id, "role": role, "exp": datetime.now(UTC) + timedelta(hours=hours)}
    return jwt.encode(claims, get_settings().JWT_SECRET, algorithm="HS256")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("user_id")
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()
    with Session(get_engine()) as session:
        user = session.get(User, args.user_id)
    if user is None:
        raise SystemExit(f"unknown user: {args.user_id}")
    print(make_token(user.id, user.role, args.hours))
