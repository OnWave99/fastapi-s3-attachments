import pytest

from app.core.config import Settings


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "SECRET_KEY": "s" * 32,
        "FIRST_SUPERUSER_PASSWORD": "strong-superuser-pw",
        "DATABASE_URL": "postgresql://postgres:strong-db-pw@db:5432/app",
        "S3_SECRET_KEY": "strong-s3-secret",
        "FASTAPI_ENV": None,
    }
    return Settings.model_validate({**base, **overrides})


def test_default_s3_secret_rejected_outside_development() -> None:
    with pytest.raises(ValueError, match="S3_SECRET_KEY"):
        _settings(S3_SECRET_KEY="changethis")


def test_default_s3_secret_only_warns_in_development() -> None:
    with pytest.warns(UserWarning, match="S3_SECRET_KEY"):
        _settings(S3_SECRET_KEY="changethis", FASTAPI_ENV="development")
