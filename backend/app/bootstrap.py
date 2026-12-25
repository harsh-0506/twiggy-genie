"""One-time catalogue setup from the repository root."""

import asyncio
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, text

from app.core.config import Settings
from app.core.database import create_engine
from app.seed import load_catalogue, seed


def migrate(connection: Connection) -> None:
    config = Config("alembic.ini")
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
    command.current(config, check_heads=True)
    command.check(config)


async def bootstrap(settings: Settings) -> None:
    catalogue = load_catalogue(Path("data/raw/twiggy_genie_v1"))
    engine = create_engine(settings)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        await seed(engine, catalogue)
        async with engine.connect() as connection:
            counts = (
                await connection.execute(
                    text("""
                SELECT count(*), (SELECT count(*) FROM dishes), count(DISTINCT city)
                FROM restaurants
            """)
                )
            ).one()
            if tuple(counts) != (120, 3000, 6):
                raise RuntimeError("Unexpected catalogue counts")
            print(f"{counts[0]} restaurants, {counts[1]} dishes, {counts[2]} cities")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    warnings.simplefilter("error", GetPassWarning)
    try:
        settings = Settings(
            _env_file=None, database_url=getpass("Direct Neon URI (hidden): ")
        )
        url = settings.connection_url()
        if (
            not url.host.endswith(".neon.tech")
            or "-pooler." in url.host
            or url.query.get("sslmode") not in ("require", "verify-ca", "verify-full")
        ):
            raise SystemExit("Expected a direct Neon endpoint with TLS.")
        asyncio.run(bootstrap(settings))
    except Exception:  # noqa: BLE001 - never emit driver diagnostics or connection details
        raise SystemExit(
            "Setup failed. Check the direct URI, permissions, migrations and local catalogue."
        ) from None
