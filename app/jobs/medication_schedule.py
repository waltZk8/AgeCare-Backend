"""Generador idempotente para ejecutar diariamente con el backend configurado.
No activa alarmas ni envía correo. No ejecutar sobre producción sin migración.
"""

import asyncio, json
from app.core.database import AsyncSessionLocal
from app.features.medications import ensure_horizon


async def run():
    async with AsyncSessionLocal() as db:
        issues = await ensure_horizon(db)
    print(json.dumps({"ok": not issues, "issues": issues}))
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
