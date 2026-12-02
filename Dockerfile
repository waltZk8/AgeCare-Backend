# Imagen del servidor AgeCare (FastAPI). Misma versión de Python que Render.
#   docker build -t agecare-backend .
#   docker run --rm -p 8000:8000 -e DATABASE_URL=... -e JWT_SECRET=... agecare-backend
# Las claves reales se entregan solo como variables de entorno; nada va en la imagen.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /srv

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN useradd --create-home --uid 10001 agecare && chown -R agecare /srv
USER agecare

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'),timeout=4)"

# Aplica las migraciones y levanta el servidor, igual que el servicio en Render.
CMD ["sh", "-c", "python -m alembic upgrade head && python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]