"""Servidor QA local con cuentas ficticias y SQLite efímero. Nunca usar en Render."""
import sys
from pathlib import Path
from contextlib import asynccontextmanager
import os

if os.environ.get('AGECARE_EPHEMERAL_QA') != '1':
    raise RuntimeError('Este servidor exige AGECARE_EPHEMERAL_QA=1 y solo usa datos ficticios.')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from test_routine import RoutineTests
from app.main import app


@asynccontextmanager
async def lifespan(_):
    fixture = RoutineTests('test_shared_crud_and_optimistic_versions')
    RoutineTests.setUpClass()
    await fixture.asyncSetUp()
    try:
        print('QA_READY: cuentas family/caregiver/doctor/elder/outsider@example.com; clave Synthetic123!', flush=True)
        yield
    finally:
        await fixture.asyncTearDown()


app.router.lifespan_context = lifespan

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8767, log_level='warning')
