# Estado y evidencia del backend

## Disponible

La API incluye cuentas con sesión única, fichas, círculos, invitaciones, chat, fotos, agenda, medicación, perfil médico con documentos clínicos, planes Gratis y Pro, Marketplace, consultas entre familia y cuidadores, bandeja de avisos, asistente aislado por círculo y perfil, y la integración Spike con panel de signos, sueño y oxígeno. El registro del proyecto confirma el despliegue de la Fase 2 del servidor, con el pedido de ayuda, el registro de dispositivos y las fechas para recordatorios. [Descripción y guías](../README.md)

## Implementado con verificación pendiente

El envío de FCM, el correo transaccional, la integración Spike y el asistente requieren configuración del proveedor. Las pruebas locales usan servicios sustituidos para comprobar contratos, permisos y fallos. La entrega de FCM a teléfonos reales se probó y funcionó. La vinculación con un reloj físico y la recepción real de correo deben comprobarse en el entorno correspondiente. Spike se probó de punta a punta con un emulador y Health Connect Toolbox. El cifrado de archivos existe pero depende de definir `FILE_ENCRYPTION_KEY`.

Los procedimientos de [desarrollo y pruebas](desarrollo-local.md) y [despliegue](despliegue-render.md) indican cómo preparar cada entorno.
