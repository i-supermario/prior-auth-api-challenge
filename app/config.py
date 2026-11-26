from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example)."""

    DATABASE_URL: str = "postgresql+psycopg://priorauth:priorauth@localhost:5432/priorauth"
    TEST_DATABASE_URL: str = (
        "postgresql+psycopg://priorauth:priorauth@localhost:5432/priorauth_test"
    )
    JWT_SECRET: str  # required: a default would let anyone with the repo mint admin tokens
    LOG_LEVEL: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
