> Avance móvil 06/11/2026: ver [estado y límites](docs/continuidad-20261106/ESTADO_Y_ENTREGA.md), [manual técnico](docs/continuidad-20261106/MANUAL_TECNICO.md) y [QA](docs/continuidad-20261106/RESULTADOS_QA.md). La rama de revisión conserva la versión oficial y utiliza datos ficticios.

# AgeCare · API de coordinación del cuidado

Backend para coordinar a Familia, Cuidador, Médico y Adulto mayor mediante cuentas y círculos de cuidado con permisos por recurso.

**Tecnologías:** Python · FastAPI · SQLAlchemy asíncrono · PostgreSQL · Alembic. Despliegue del piloto en Render y base de datos en Neon.

## Funcionalidades integradas

- Registro e inicio de sesión, perfiles declarados y confirmación de correo mediante Brevo.
- Fichas básicas de personas mayores, membresías e invitaciones ligadas a destinatario y rol.
- Chat textual persistente entre integrantes del mismo círculo.
- Controles con fecha y notas, galería privada y actividades de rutina con horario de Santiago.
- Marketplace: publicación voluntaria de cuidadores y consultas privadas con respuesta y estados.
- Asistente mediante la API de NVIDIA: consulta ficha, controles y actividades autorizadas; no modifica registros.

Elegir un perfil al registrarse no concede acceso a una ficha. El servidor verifica la membresía y los permisos en cada recurso. Aceptar disponibilidad en el marketplace no crea una membresía ni un contrato.

## Estructura del repositorio

```text
app/
  api/           Rutas y dependencias de autenticación
  core/          Configuración, base de datos, seguridad y errores
  features/      Autenticación, fichas, círculo, fotos, marketplace y rutina
  models/        Modelo relacional
alembic/         Migraciones de PostgreSQL
tests/           Pruebas automatizadas de API y permisos
scripts/         Herramientas de comprobación local
docs/            Arquitectura, despliegue, módulos y antecedentes
```

## Documentación

- [Índice y alcance de las guías](docs/README.md)
- [Arquitectura y tecnologías](docs/arquitectura.md)
- [Estado, pruebas y pendientes](docs/estado-y-evidencia.md)
- [Instalación local](docs/desarrollo-local.md)
- [Despliegue en Render](docs/despliegue-render.md)

## Correcciones del 26/10/2026

[Detalle de permisos, sesiones, invitaciones, avisos, archivos y verificación](docs/correcciones-20261026.md). Esta guía actualiza el alcance de las referencias históricas siguientes.

## Estado de entrega

La línea publicada incorpora los módulos anteriores hasta la rutina compartida: [PR #9](https://github.com/waltZk8/AgeCare-Backend/pull/9). Las comprobaciones registradas incluyen pruebas automatizadas y recorridos locales entre cuentas ficticias; no certifican validación clínica, concurrencia real en PostgreSQL ni una APK.

Pulsera/Spike y la contenerización completa de API/base están propuestos en el [PR #10, en borrador](https://github.com/waltZk8/AgeCare-Backend/pull/10); no forman parte de esta entrega publicada. La base puede iniciarse localmente con el `docker-compose.yml` existente; eso no equivale a tener todo el proyecto validado en Docker.

El piloto utiliza información ficticia. Siguen pendientes medicación conectada, recuperación de contraseña y validación física Android/iOS. La corrección del 26/10 incorpora bandeja/push voluntario y sesiones revocables. Ver el [estado detallado](docs/estado-y-evidencia.md).

Frontend asociado: [AgeCare-Frontend](https://github.com/waltZk8/AgeCare-Frontend).
