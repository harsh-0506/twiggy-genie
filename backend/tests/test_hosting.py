import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.database import create_engine
from app.mcp_tools import public_result


def test_hosted_uri(monkeypatch):
    for key in ("POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://fake%40user:fake%2F%40%25@db.invalid/demo%20db?sslmode=require&channel_binding=require",
    )
    settings = Settings(_env_file=None)
    assert "fake" not in repr(settings)
    engine = create_engine(settings)
    _, params = engine.dialect.create_connect_args(engine.url)
    assert params["user"] == "fake@user"
    assert params["password"] == "fake/@%"
    assert params["dbname"] == "demo db"
    assert params["sslmode"] == params["channel_binding"] == "require"
    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(ValidationError, match="Local mode"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "fake-secret",
        "postgresql://fake-secret@host/db",
        "postgresql://user:fake-secret@host/db?unknown=1",
    ],
)
def test_invalid_url_never_falls_back(raw):
    with pytest.raises(ValidationError) as error:
        Settings(
            _env_file=None,
            database_url=raw,
            postgres_user="local",
            postgres_db="local",
            postgres_password="fake-password",
        )
    assert "fake" not in str(error.value)


def test_public_fields_only():
    private = dict.fromkeys(
        (
            "address",
            "latitude",
            "longitude",
            "token",
            "password",
            "description",
            "challenge_id",
            "confirmation_id",
        ),
        "private",
    )
    assert public_result({"order": {"items": [private | {"quantity": 1}]}}) == {
        "order": {"items": [{"quantity": 1}]}
    }
