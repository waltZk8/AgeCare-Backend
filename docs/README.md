# Documentación del backend

Revisión documental: 17 de octubre de 2026. Las guías vigentes describen la línea publicada hasta el incremento de rutina; cada prueba y despliegue conserva su alcance y fecha.

## Guías vigentes

- [Arquitectura y tecnologías](arquitectura.md)
- [Estado y evidencia](estado-y-evidencia.md)
- [Desarrollo local](desarrollo-local.md)
- [Despliegue en Render](despliegue-render.md)

## Contratos y módulos

- [Cuentas, correo, invitaciones y chat](modulos/circulo-y-correo.md)
- [Fotos y controles](modulos/fotos-y-controles.md)
- [Marketplace Familia–Cuidador](modulos/marketplace.md)
- [Rutina compartida](modulos/rutina.md)

## Antecedentes

[Backend del primer hito](historico/backend-hito1.md) conserva el documento anterior. Sus referencias a Azure y pendientes corresponden a aquella versión; no describen la infraestructura desplegada actual.

[Primer despliegue en Render](historico/despliegue-render-20261013.md) conserva las instrucciones y resultados iniciales; la guía vigente incorpora los módulos posteriores.

## Cambios propuestos

[PR #10](https://github.com/waltZk8/AgeCare-Backend/pull/10): ingesta y simulación de pulsera, conector Spike desactivado y Docker para API/base. Permanece en borrador, con migración PostgreSQL y arranque Docker pendientes de comprobar. No habilitarlo a partir de esta reorganización documental.
