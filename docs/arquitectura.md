# Arquitectura del backend

```mermaid
flowchart LR
    A[App móvil Flutter] --> B[API FastAPI]
    B --> C[(PostgreSQL)]
    B --> D[Brevo]
    B --> E[NVIDIA]
    B --> F[FCM]
    B --> G[Spike]
    G -->|Lecturas consultadas| B
    G -.->|Webhook firmado opcional| B
    B --> H[Ingesta de noticias]
    H --> I[Fuentes RSS]
    H --> J[Gemini]
    H --> C
```

| Componente | Responsabilidad |
| --- | --- |
| API FastAPI y Uvicorn | Rutas de negocio en la API v1. PostgreSQL se usa mediante SQLAlchemy y asyncpg. Alembic versiona el esquema. [Router](../app/api/router.py) |
| Autenticación | JWT de acceso mediante Bearer. Las sesiones con familia verifican que siga activa y pueden renovar o revocar su registro. [Dependencia de usuario](../app/api/deps.py) · [Sesiones](../app/features/auth/sessions.py) |
| Autorización | Cada recurso del círculo comprueba membresía. Las capacidades dependen del rol en la ficha y, donde corresponde, del responsable del círculo. [Capacidades](../app/core/capabilities.py) |
| Fotos y adjuntos | Binarios privados en PostgreSQL. La API valida y normaliza fotos y audio, verifica acceso al recuperar archivos y limita espacio. La galería admite imágenes de hasta 2 MiB en entrada y las reduce a un máximo de 512 KiB al guardar. En chat, la entrada admite fotos de hasta 2 MiB y audio de hasta 3 MiB y 60 segundos. [Galería](../app/features/shared_care.py) · [Adjuntos](../app/features/chat_attachments.py) |
| Límites de solicitudes | Límites en memoria por proceso. Las rutas que usan la dependencia común aplican límites por método, ruta e IP. El asistente aplica 40 consultas por hora por usuario. [Limitador](../app/core/rate_limit.py) · [Asistente](../app/features/assistant_router.py) |
| Brevo | Envía confirmación, invitación y recuperación mediante la API HTTPS cuando se configura el correo. [Correo](modulos/circulo-y-correo.md) |
| NVIDIA | Genera respuestas del asistente cuando la consulta requiere el modelo y el proveedor está configurado. [Asistente](modulos/asistente.md) |
| Gemini y RSS | La ingesta opcional lee fuentes RSS y usa Gemini para la evaluación editorial y el procesamiento de noticias. [Noticias](news_gemini.md) |
| FCM | Envía avisos genéricos a dispositivos Android registrados cuando el servidor tiene una cuenta de servicio válida. [Avisos](modulos/avisos.md) |
| Spike | Gestiona vinculación, consentimiento e ingesta por consulta. Los webhooks firmados son opcionales. [Spike](spike.md) |

El asistente consulta el círculo autorizado. Puede responder algunas preguntas directamente con registros. Cuando usa NVIDIA, prepara un contexto acotado con datos de ficha, hasta diez controles próximos y diez pasados, y hasta veinte actividades si el rol permite leer rutina. Según la consulta y los datos disponibles, incluye una proyección de miembros, planes, tomas, ánimo y signos. La ayuda de uso de la app emplea un contexto sin datos de la ficha. El asistente carece de herramientas para escribir registros y su respuesta no sustituye una evaluación clínica. [Selección de contexto](../app/features/assistant_router.py) · [Proyección del círculo](../app/features/assistant_context.py)

CORS, las sesiones por cookie y Web Push se conservan como mecanismos de compatibilidad. Web Push requiere un sujeto VAPID configurado en `PUSH_SUBJECT`. [Configuración](../app/core/config.py)
