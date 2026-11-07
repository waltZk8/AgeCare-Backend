# Fuentes y decisiones — índice de consulta selectiva

Corte 06/11/2026, Santiago. Las instrucciones actuales del propietario prevalecen sobre documentos anteriores. Los textos, personas y métricas de wireframes son ejemplos; no se usan como datos verificados.

| Fuente | Sección/tema | Uso y comprobación |
|---|---|---|
| `PLAN_MAESTRO_AGECARE_20261106.md` entregado por el propietario | Fases 0–8 y límites | Leído para este avance. Base de navegación, calendario, recuperación, avisos, seguridad, QA y entrega |
| Drive: `Documentacion_Seguridad_AgeCare.docx`, v1, 14/08/2026 | 2.1, 2.3, 3, 5–7 | Consultado de nuevo mediante Drive para recuperación, sesiones, almacenamiento y brechas. ID `1Knl0CJPVxCI0acrKNM4bDNwFME2B3WPe` |
| Drive: especificación de endpoints backend v1 | 3.5 y 3.6 | Consultado de nuevo: recuperación pública 202 sin cuerpo y reset público 204 con revocación de todas las sesiones. ID `11xC9hfX38L53TPMUB75bpgx3O8CVGthd` |
| Decisiones explícitas del propietario en este chat | Medicamentos, fotos y simulador | Familiar y Médico editan; Cuidador registra administración/omisión y comparte fotos; telemetría simulada identificada |
| Wireframes Suite/Familiar y revisión local 04/11 | Inicio, Más, calendario y cuidadoras | Referencia de experiencia y colores. No acreditan profesionales, contratos, pagos ni umbrales clínicos |
| `Cronograma AgeCare.xlsx` y documentos de desarrollo | Alcance histórico de módulos | Referenciados por el plan; no se afirma una nueva aceptación empresarial por implementar una actividad |
| GitHub `main` del backend `ec1fd10` y frontend `a89c020` | Estado publicado de código al iniciar integración | Consultados con Git; se creó una copia de revisión desde esas bases, conservando los originales |
| Código y pruebas ejecutadas este avance | Contrato real y permisos | Ver manual y evidencia. La implementación no se deduce solo de capturas o métricas históricas |

## Decisiones de implementación rutinarias

- Reutilizar Flutter, Dio, Riverpod, go_router y almacenamiento seguro existentes; sin nuevo proveedor para preferencias o diagnóstico móvil.
- Guardar solo tamaño/contraste en preferencias locales. No guardar allí datos clínicos, contraseñas o perfiles.
- Recuperación mediante código copiado del correo: evita inventar un deep link móvil no configurado. Token de un uso, 15 minutos, hash; se mantiene el proveedor de correo existente.
- Conectar avisos y marketplace a endpoints existentes; no crear un segundo sistema de contactos ni acreditar perfiles automáticamente.
- Resumen de inicio mediante consulta limitada del servidor, con capacidades de la membresía y registros almacenados, sin inferencias de salud.
- Entorno Python actualizado separado para validar parches de seguridad, preservando el anterior. PostgreSQL local nuevo para pruebas concurrentes; sin migrar Neon.
- Revisión final de GitHub en ramas independientes. No activar servicios de pago ni despliegues automáticos ajenos a la demostración.

## Referencias técnicas externas consultadas para parches/configuración

- [Pillow 13.0.0: notas de seguridad oficiales](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html).
- [pypdf 6.21.4: metadatos publicados en PyPI](https://pypi.org/project/pypdf/6.21.4/).
- [Vercel: git.deploymentEnabled](https://vercel.com/docs/project-configuration/git-configuration#git.deploymentenabled), para excluir únicamente la rama QA del despliegue automático.

## No resuelto por inferencia

No se aprobaron políticas legales, umbrales clínicos, contratación de profesionales, cuotas de pago, identificadores de tiendas, firma oficial ni un dispositivo wearable real. La conexión del conector Render no tenía un workspace seleccionado; no se eligió automáticamente uno. Si una de estas decisiones bloquea el trabajo, consultar el documento pertinente o al propietario cuando esté disponible, avanzando entre tanto en tareas independientes.
