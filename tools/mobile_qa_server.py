"""Opt-in localhost QA fixture server. Never connects to production services.

Set AGECARE_QA_MODE=local-synthetic before running. Data is retained under
.qa-local (or an explicitly chosen AGECARE_QA_DATA_DIR). No reset/delete API.
The fixed credentials are fictional, local-only demonstration accounts.
"""
import os
from pathlib import Path
import sys
import uuid

if os.environ.get('AGECARE_QA_MODE') != 'local-synthetic':
    raise SystemExit('Servidor exclusivo QA: define AGECARE_QA_MODE=local-synthetic de forma explícita.')

REPO = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get('AGECARE_QA_DATA_DIR', str(REPO/'.qa-local'))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(REPO))
os.environ.update(DATABASE_URL='postgresql+asyncpg://mobile_test:fictional@127.0.0.1:65432/mobile_qa',
    DATABASE_SSL='false', JWT_SECRET='mobile-local-fictional-test-secret-20261102',
    EMAIL_ENABLED='false', AI_ENABLED='false', PUSH_ENABLED='false',
    WEARABLE_SIMULATOR_ENABLED='true', ENVIRONMENT='development', DB_ECHO='false')

from datetime import date
from sqlalchemy import JSON, select, event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.main import app
from app.core.database import Base, get_db
from app.core.security import hash_password
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.shared_care import PhotoStorageLock
from app.models.marketplace import CaregiverListing
from app.models.enums import RoleType
import app.models as qa_models

for table in Base.metadata.tables.values():
    for column in table.columns:
        if isinstance(column.type, (ARRAY, JSONB)):
            column.type = JSON()
engine = create_async_engine('sqlite+aiosqlite:///'+str(DATA/'mobile-fixtures.sqlite'))
@event.listens_for(engine.sync_engine, 'connect')
def sqlite_fk(conn, _): conn.execute('PRAGMA foreign_keys=ON')
Session = async_sessionmaker(engine, expire_on_commit=False)

async def local_db():
    async with Session() as db: yield db
app.dependency_overrides[get_db] = local_db

@app.get('/qa/status', include_in_schema=False)
async def qa_status():
    return {'mode':'local-synthetic','email_enabled':False,'ai_enabled':False,'push_enabled':False}

@app.on_event('startup')
async def prepare():
    async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
    async with Session() as db:
        if not await db.get(PhotoStorageLock, 1): db.add(PhotoStorageLock(id=1))
        users = {}
        for role in RoleType:
            email=role.value+'.qa@example.com'
            user=await db.scalar(select(User).where(User.email==email))
            if user is None:
                user=User(id=uuid.uuid5(uuid.NAMESPACE_DNS,email),email=email,full_name='QA móvil '+role.value,
                    profile_role=role,email_verified=True,password_hash=hash_password('AgeCareTest123!'),locale='es')
                db.add(user)
            users[role]=user
        await db.flush()
        for name, private in [('Persona móvil QA',False),('Ficha privada QA',True)]:
            pid=uuid.uuid5(uuid.NAMESPACE_DNS,'mobile-qa-'+name)
            if await db.get(Patient,pid) is not None: continue
            db.add(Patient(id=pid,full_name=name,birth_date=date(1950,5,15),conditions=[],notes='Información ficticia de prueba',version=1))
            await db.flush()
            for role,user in users.items():
                if private and role != RoleType.FAMILY: continue
                db.add(PatientMember(patient_id=pid,user_id=user.id,role=role,is_owner=role==RoleType.FAMILY))
        caregiver=users[RoleType.CAREGIVER]
        if await db.get(CaregiverListing,caregiver.id) is None:
            db.add(CaregiverListing(user_id=caregiver.id,display_name='Cuidador QA de demostración',commune='Comuna QA',
                introduction='Perfil ficticio para verificar el prototipo móvil.',services='Acompañamiento QA',
                availability='Sin disponibilidad real; solo pruebas',years_experience=0,published=True,version=1))
        await db.commit()
    print('API QA local preparada. Cuentas ficticias; correo, IA y push deshabilitados.',flush=True)

if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=8741,access_log=False)
