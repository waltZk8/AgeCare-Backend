# Arquitectura del backend

## Componentes actuales

```mermaid
flowchart LR
    U[Usuario en teléfono o tablet] --> W[Web adaptable · Vercel]
    W -->|API del mismo origen| A[FastAPI y Uvicorn · Render]
    A -->|SQLAlchemy async y asyncpg · TLS| D[(PostgreSQL · Neon)]
    A -->|Confirmación de correo · HTTPS| B[Brevo]
    A -->|Consulta contextual · HTTPS| N[NVIDIA · modelo configurado en servidor]
```

La web publicada usa HTML, CSS y JavaScript. El repositorio frontend conserva además una base Flutter independiente; sus pantallas no incluyen automáticamente los incrementos de la web. La entrega Android requiere integración, compilación y validación propias.

## Tecnologías y responsabilidades

| Componente | Implementación |
|---|---|
| API y validación | Python, FastAPI y Pydantic |
| Servidor ASGI | Uvicorn |
| Persistencia | PostgreSQL en Neon; SQLAlchemy asíncrono y asyncpg |
| Evolución del esquema | Alembic, antes de iniciar el servidor |
| Autenticación | Contraseñas Argon2 y tokens JWT |
| Autorización | Membresía por paciente, rol y propiedad del recurso |
| Correo | API HTTPS de Brevo; remitente y claves privados |
| IA | API de NVIDIA; modelo elegido mediante configuración del backend |
| Pruebas | unittest, httpx y SQLite efímero; proveedor externo sustituido cuando corresponde |

## Datos y permisos

`users`, `patients` y `patient_members` sostienen cuentas, fichas y acceso al círculo. Los módulos añaden confirmaciones, invitaciones, mensajes, controles, fotos, perfiles de cuidadores, consultas y actividades de rutina. Ver los contratos en [módulos](README.md#contratos-y-módulos).

Las fotos del piloto son JPEG normalizados almacenados en PostgreSQL con cuotas. No existe almacenamiento público de fotos ni un servicio de objetos integrado en esta entrega.

Los tokens del cliente web permanecen en memoria. El cierre de sesión limpia el cliente, pero no implementa revocación persistente del JWT en servidor. Los límites de solicitudes son por IP/proceso en memoria; no constituyen un limitador distribuido.

## Alcance del asistente

Solo después de autorizar al usuario se consulta la ficha y se construye contexto con condiciones, notas, hasta 20 controles y hasta 20 actividades de los próximos siete días. No se incluyen fotos, mensajes del chat ni medicación. No tiene herramientas de escritura ni memoria conversacional. Los textos escritos por usuarios podrían contener identificadores: el piloto debe usar información ficticia.

## Arquitectura pendiente

Medicación/administración, avisos y push, recuperación/revocación de sesiones, almacenamiento de fotos a mayor escala y Android requieren incrementos propios. Spike y el Docker de API/base continúan en el PR #10 en borrador. Azure se conserva únicamente como antecedente de planificación, no como servicio usado en el piloto actual.
