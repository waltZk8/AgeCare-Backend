> **Documento histórico.** Configuración y validación del primer incremento conectado. Para la guía actual, consultar [despliegue Render](../despliegue-render.md).

# AgeCare: primer backend conectado

Este incremento prepara el servidor. No conecta automáticamente el MVP estático de Vercel y no convierte sus registros locales en registros compartidos.

## Render: creación manual

- Repositorio: waltZk8/AgeCare-Backend.
- Rama: main, después de fusionar el PR de este incremento.
- Runtime: Python 3.
- Región: Ohio; corresponde a la región elegida en Neon.
- Plan: Free.
- Root Directory: vacío; app y requirements.txt están en la raíz.
- Build Command: `pip install -r requirements.txt`.
- Start Command: `python -m alembic upgrade head && python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Advanced / Health Check Path: `/ready`.

El archivo render.yaml describe la misma configuración para una futura creación por Blueprint. Crear un Web Service manual no aplica automáticamente todos los campos del YAML.

## Variables privadas en Render

| Clave | Valor |
|---|---|
| PYTHON_VERSION | 3.12.12 |
| DATABASE_URL | URL PostgreSQL directa copiada de Neon, sin comillas |
| DATABASE_SSL | true |
| JWT_SECRET | Usar Generate de Render; valor aleatorio de al menos 32 caracteres |
| ENVIRONMENT | development |
| DEBUG | false |
| CORS_ORIGINS | `["https://agecarevercelmvp.vercel.app","https://localhost"]` |
| AI_ENABLED | false |

No subir estas variables a GitHub ni mostrarlas en capturas. La API y Alembic adaptan las URLs PostgreSQL de Neon a asyncpg y verifican el certificado TLS. Las migraciones iniciales crean users, patients y patient_members. No hay migraciones destructivas nuevas en este incremento.

## Comprobación después del despliegue

1. `/health`: confirma que el proceso responde.
2. `/ready`: debe responder 200; verifica una consulta real a PostgreSQL.
3. `/docs`: disponible en este entorno de desarrollo para probar registro, login y pacientes con datos ficticios.
4. Registrar cuenta ficticia, iniciar sesión y crear un paciente; comprobar que persiste tras otro inicio de sesión.
5. Probar que otra cuenta no puede leer ese paciente ni consultarlo a la IA.

## NVIDIA, después de comprobar la base

Configurar NVIDIA_API_KEY y AI_MODEL solamente en Render. Copiar el identificador exacto del modelo desde NVIDIA; no se fija un modelo ni se presume acceso gratuito. Tras comprobar disponibilidad y condiciones, cambiar AI_ENABLED a true.

Endpoint: `POST /api/v1/patients/{patient_id}/assistant/messages`, autenticado. Contexto limitado a condiciones y notas del perfil: no incluye mediciones ni historia clínica completa. Las notas y la pregunta pueden contener información identificativa: usar solo datos ficticios en este piloto. sources describe el contexto enviado; no constituye citas verificadas de cada afirmación. El modelo no recibe herramientas para modificar datos.

La espera total del proveedor es de 60 segundos por defecto, ajustable mediante AI_TIMEOUT_SECONDS (10–120). No hay reintentos automáticos. Una solicitud sin streaming puede tardar en entregar toda la respuesta: el cliente de la app deberá tener un plazo compatible y mostrar un estado de espera/cancelación.

Para `nvidia/nemotron-3.5-lightning-30b-a3b`, la petición incluye `chat_template_kwargs.enable_thinking=false`: el asistente organiza registros y necesita respuestas finales breves, no trazas de razonamiento. El límite de 600 tokens se mantiene. Nunca se reemplaza una respuesta vacía por el razonamiento interno. Una salida con finish_reason=length se rechaza como AI_OUTPUT_TRUNCATED; una respuesta 202 se identifica como AI_PROVIDER_PENDING.

Referencia del parámetro: https://docs.nvidia.com/nim/large-language-models/2.0.10/get-started/advanced/get-started-nemotron-3.5-lightning.html

Errores diagnósticos: AI_TIMEOUT (plazo vencido), AI_AUTHENTICATION_FAILED (401/403 del proveedor: revisar clave y permisos), AI_QUOTA_OR_RATE_LIMIT (402/429: revisar acceso/cuota), AI_INVALID_REQUEST (400/404/422: revisar modelo/petición), AI_INVALID_RESPONSE (sin contenido final válido), AI_UNAVAILABLE (otros fallos). El servidor registra solo categorías y códigos HTTP; nunca cuerpos del proveedor, claves ni expedientes.

Prueba auxiliar: `.venv/Scripts/python.exe scripts/probar_nvidia.py --model "identificador-exacto"`. Solicita la clave de forma oculta si no está en el entorno; no la guarda.

## Validación local de este incremento

15 pruebas unittest aprobadas usando base y proveedor simulados. Generación offline de las migraciones aprobada con URL de ejemplo que incluye contraseña escapada y parámetros de Neon. No se ha migrado ni probado la base real de Neon ni se ha llamado la API real de NVIDIA.

## Pendientes antes de uso real

- Recuperación y verificación del correo, invitaciones, refresh/logout con revocación y permisos de edición por rol.
- Conectar la interfaz completa al backend: chat, salud, calendario, documentos, medios, notificaciones y auditoría persistentes siguen pendientes.
- Rate limiting persistente para múltiples instancias; el actual es por IP/proceso en memoria.
- Pruebas de integración con PostgreSQL real y pruebas en Android.
- Revisión de privacidad y disponibilidad de los servicios gratuitos antes de usar datos reales.
