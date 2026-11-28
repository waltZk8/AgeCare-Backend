# Estado y evidencia del backend

## Disponible

La API incluye cuentas, fichas, círculos, invitaciones, chat, fotos, agenda, medicación, consultas entre familia y cuidadores, y bandeja de avisos. El registro del proyecto confirma el despliegue de la Fase 2 del servidor, con el pedido de ayuda, el registro de dispositivos y las fechas para recordatorios. [Descripción y guías](../README.md)

## Implementado con verificación pendiente

El envío de FCM, el correo transaccional, la integración Spike y el asistente requieren configuración del proveedor. Las pruebas locales usan servicios sustituidos para comprobar contratos, permisos y fallos. La entrega en el teléfono, la vinculación con un wearable real y la recepción real de correo deben comprobarse en el entorno correspondiente.

Los procedimientos de [desarrollo y pruebas](desarrollo-local.md) y [despliegue](despliegue-render.md) indican cómo preparar cada entorno.
