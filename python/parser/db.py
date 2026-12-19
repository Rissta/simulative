import os
from pathlib import Path

import asyncpg
from dotenv import dotenv_values


async def connect_db() -> asyncpg.Connection:
    dsn = os.getenv("DATABASE_URL")
    if dsn:
        return await asyncpg.connect(dsn, timeout=10)

    backend = Path(__file__).resolve().parents[2] / "backend"
    settings = dotenv_values(backend / "src/main/resources/application.properties",
                             encoding="utf-8-sig", interpolate=False)
    settings.update(dotenv_values(backend / ".env", encoding="utf-8-sig", interpolate=False))

    jdbc_url = os.getenv("SPRING_DATASOURCE_URL") or settings.get("spring.datasource.url") or ""
    user = os.getenv("SPRING_DATASOURCE_USERNAME") or os.getenv("PGUSER") or settings.get("spring.datasource.username")
    password = os.getenv("SPRING_DATASOURCE_PASSWORD", os.getenv("PGPASSWORD", settings.get("spring.datasource.password")))
    if jdbc_url.startswith("jdbc:postgresql://") and user and not any(
        "${" in value for value in (jdbc_url, user, password or "")
    ):
        return await asyncpg.connect(jdbc_url.removeprefix("jdbc:"), user=user, password=password, timeout=10)
    raise RuntimeError("Укажите подключение PostgreSQL в backend/.env или DATABASE_URL для Python.")
