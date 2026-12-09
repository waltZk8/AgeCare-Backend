"""Administrative CLI for the caregiver entitlement."""
import argparse
import asyncio
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def change_plan(session, email, action):
    from sqlalchemy import func, select
    from app.features.caregiver_plan import premium, set_caregiver_plan
    from app.models.enums import RoleType
    from app.models.user import User

    user = await session.scalar(select(User).where(func.lower(User.email) == email))
    if user is None:
        raise ValueError('No existe una cuenta para ese correo.')
    if user.profile_role != RoleType.CAREGIVER:
        raise ValueError('La cuenta indicada no es de perfil Cuidadora.')
    if action == 'ver':
        return await premium(session, user)
    enabled = action == 'activar'
    await set_caregiver_plan(session, user.id, enabled)
    await session.commit()
    return enabled


async def run(email, action):
    from app.core.database import AsyncSessionLocal, engine

    try:
        async with AsyncSessionLocal() as session:
            return await change_plan(session, email, action)
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description='Administrar el acceso Pro de una cuidadora.')
    parser.add_argument('correo')
    parser.add_argument('accion', choices=('activar', 'desactivar', 'ver'))
    args = parser.parse_args()
    if not os.environ.get('DATABASE_URL'):
        print('Define DATABASE_URL en el entorno de administración.', file=sys.stderr)
        return 2
    # This command never signs tokens. Allow database-only administration
    # without requiring access to the application's JWT signing key.
    os.environ.setdefault('JWT_SECRET', 'unused-by-plan-pro-command-placeholder')
    try:
        enabled = asyncio.run(run(args.correo.strip().lower(), args.accion))
    except ValueError as exc:
        message = str(exc)
        if message not in {'No existe una cuenta para ese correo.',
                           'La cuenta indicada no es de perfil Cuidadora.'}:
            message = 'No se pudo abrir la configuración o comprobar el plan.'
        print(message, file=sys.stderr)
        return 1
    except Exception:
        print('No se pudo comprobar el plan. Revisa la conexión y los permisos de la base.', file=sys.stderr)
        return 1
    print('Plan actual: ' + ('Pro' if enabled else 'Gratis'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
