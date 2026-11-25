# Fotos privadas y urgencia del círculo

Revisión local del 24 de noviembre de 2026 sobre `codigo/backend` y `codigo/frontend`. La APK de referencia indicada en el inventario del proyecto es 1.0.0+5. El snapshot Flutter incluye cambios posteriores. Las pruebas se realizan con datos ficticios.

## Diagnóstico y correcciones

- **Galería y ciclo de vida.** Fotos ocupa la sección 5 de la ficha. La ficha invalidaba su proveedor al recibir `resumed`, mostraba el indicador de carga y desmontaba el panel. Si el selector devolvía entonces la imagen, el comprobador `mounted` descartaba el resultado. La sección conserva ahora el panel y revalida los permisos a través del listado de fotos al volver del selector, incluso al cancelar. El servidor vuelve a comprobar la membresía al leer o escribir.
- **JPEG válido rechazado.** Una prueba HTTP con un JPEG sintético de 1200 × 1200, inferior a 2 MiB, recibió 422 antes de la corrección. La codificación a calidad 78 aún excedía el máximo almacenado de 512 KiB. El normalizador compartido por galería y chat reduce el lado máximo a 900 y, si hace falta, a 640 píxeles. Conserva el límite de almacenamiento, la validación de formato, la orientación y la eliminación de metadatos.
- **Chat.** El código local ya incluía selector, borrador, carga de adjuntos y vista de fotos. Una actualización del historial con error de conexión podía ocultar el borrador o descartar la selección devuelta. El chat conserva el borrador ante ese error, bloquea el envío hasta revalidar y descarta la imagen al confirmar la pérdida de permiso. Los reintentos del mismo adjunto reutilizan su identificador. La miniatura del mensaje muestra carga, permite tocar para ampliar y ofrece un mensaje si falla la lectura.
- **Envío.** Ambos paneles muestran vista previa, cancelación, progreso de transmisión y confirmación del servidor. La galería exige la descripción del contrato y consentimiento explícito. Tras una respuesta incierta se pide revisar la galería antes de habilitar otro envío, ya que ese endpoint carece de identificador idempotente. El tiempo de envío de Dio para las fotos es de dos minutos.
- **Recreación de Android.** Antes de abrir el selector se conserva en el almacenamiento seguro existente solo el destino, con cuenta, ficha, sección y caducidad de 30 minutos. Al arrancar, `retrieveLostData()` consume el resultado. La misma cuenta puede recuperar la vista previa desde la misma sección con permiso vigente y debe confirmar el envío. Al cambiar de cuenta se descarta la referencia en memoria. Un resultado sin destino verificable genera una indicación para volver a seleccionar. El selector de avatar limpia el marcador para evitar confundir una imagen de perfil con una foto de círculo.

## Contrato y límites

| Flujo | Escritura autorizada por el servidor | Cuerpo JSON |
|---|---|---|
| Galería · `POST /api/v1/patients/{id}/photos` | `photos.write` para familiar y cuidador. El adulto mayor puede leer. | `caption`, `image_base64` |
| Chat · `POST /api/v1/patients/{id}/messages/attachments` | `chat.write` y, para imagen, `photos.read`. La combinación actual autoriza a familiar, cuidador y adulto mayor. | `client_id`, `kind=image`, `media_type`, `content_base64` |

El cliente solicita al selector un lado máximo de 1200 px y calidad 78. Valida la firma y el máximo de 2 MiB antes de enviar. El servidor verifica con Pillow JPEG, PNG o WebP estáticos, con un máximo de 12 megapíxeles de entrada. Si el dispositivo entrega HEIC sin convertirlo, la interfaz indica exportarlo a JPEG. Ambas rutas reciben JSON en base64. Los campos multipart, el nombre del archivo y CORS del navegador no intervienen en el envío nativo. En Android 13 y posteriores el selector del sistema da acceso al elemento elegido sin solicitar acceso general a las imágenes. [Documentación del plugin de Flutter](https://pub.dev/packages/image_picker).

## Urgencia y accesibilidad

El resumen, la agenda y la lista de tomas usan el calendario y reloj de `America/Santiago`, con actualización por minuto. Los registros pendientes anteriores al momento de consulta se muestran como **Atrasado**. A menos de una hora se muestran como **Pronto**. Para los posteriores se indica **Programado** con hora. Una actividad realizada o una toma administrada recibe **Hecho**. Una toma omitida conserva su estado y motivo. El control usa días de calendario para distinguir hoy o mañana, de dos a siete días y desde ocho días.

Cada indicador tiene icono y texto. La toma atrasada añade borde, mayor tamaño de icono y mayor peso tipográfico. El menor contraste de las cuatro parejas de texto y fondo es **7,26:1**, también cuando se invierten en tema oscuro. Las etiquetas expresan la proximidad al horario registrado y no constituyen una evaluación clínica.

## Archivos del incremento

| Carpeta | Archivos |
|---|---|
| `backend/app/features` | `shared_care.py` |
| `backend/tests` | `test_shared_care.py` |
| `backend/docs/modulos` | `fotos-y-controles.md`, `f1-fotos-colores.md` |
| `frontend/lib` | `main.dart`, `core/utils/photo_mime.dart`, `core/utils/care_urgency.dart` |
| `frontend/lib/features` | `photos/photos_panel.dart`, `photos/photo_recovery.dart`, `chat/data/chat_media_repository.dart`, `chat/presentation/chat_panel.dart` |
| `frontend/lib/features` | `patients/presentation/screens/patient_workspace_screen.dart`, `patients/presentation/screens/circle_overview.dart`, `routine/presentation/routine_panel.dart`, `medications/medications_panel.dart` |
| `frontend/test` | `photos_test.dart`, `chat_test.dart`, `marketplace_test.dart`, `photo_workspace_resume_test.dart`, `care_urgency_test.dart`, `circle_overview_test.dart` |
| `frontend/integration_test` | `mobile_photos_test.dart`, `mobile_medications_test.dart` (adaptación de la firma del selector falso) |

## Resultados del 24 de noviembre

| Verificación | Resultado observado |
|---|---|
| Flutter · análisis global sin actualizar dependencias | 64 observaciones en Noticias. Se desglosan en 58 errores, 1 advertencia y 5 avisos informativos. |
| Flutter · análisis de los 19 archivos Dart modificados o añadidos | 0 observaciones. |
| Flutter · suite completa sin actualizar dependencias | 158 pruebas aprobadas, 7 fallos reportados por el ejecutor. |
| Flutter · selección de ocho archivos de pruebas de fotos, chat, urgencia, resumen, agenda, medicamentos y compatibilidad del selector de avatar | 56 aprobadas, 0 fallidas. Este subconjunto está incluido en la suite global. |
| Backend · suite completa de `tests/` con la configuración ficticia indicada | 304 aprobadas, 0 fallidas, 1 omitida, 68 advertencias y 110 subpruebas aprobadas. Duración de 15 min 37 s. La omitida, en `tests/test_spike.py:513`, exige PostgreSQL 16 desechable con migraciones aplicadas. |
| Backend · pruebas HTTP focalizadas de galería, normalización y adjuntos | 7 aprobadas, 0 fallidas, 29 no seleccionadas por el filtro. |

**Riesgo crítico de entrega.** Una cadena sin cerrar en `frontend/lib/features/news/news_feed.dart`, línea 54, genera errores en cascada. Cinco archivos de pruebas que importan Noticias no compilaron: `elder_menu_test.dart`, `elder_pairing_flow_test.dart`, `more_screen_test.dart`, `news_screen_test.dart` y `photo_workspace_resume_test.dart`. Por ello queda pendiente ejecutar el recorrido de reanudación con la ficha completa. Las pruebas aisladas de selección, recuperación y revalidación sí se ejecutaron. Los otros dos fallos corresponden a ritmo de voz y orden de preferencia de voces en `jokes_narrator_test.dart`. La asignación del brief reserva Noticias y Entretenimiento a otros responsables.

## Alcance de QA

El backend usa la configuración ficticia del brief y bases de prueba aisladas. La verificación Flutter usa el motor de pruebas de widgets. No se compiló ni publicó una APK y no se probó en dispositivo Android, iPhone, iPad ni emulador. Quedan por verificar con hardware el proveedor de galería del fabricante, una fotografía real de alta resolución, la recreación nativa de la actividad y una subida con conexión móvil lenta.
