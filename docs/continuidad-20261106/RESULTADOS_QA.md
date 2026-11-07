# Evidencia QA — corte 06/11/2026, Santiago

- Flutter: análisis sin observaciones; 90 pruebas aprobadas.
- Backend: 109 pruebas aprobadas con dependencias actualizadas.
- PostgreSQL 16 aislado: seis escenarios de concurrencia/permisos aprobados y migración hasta password_reset_20261106.
- Android API 36: dos recorridos nativos completos, con cuatro perfiles y datos ficticios. Inicio UTC 2026-11-07T00:19:44.363379Z; término UTC 2026-11-07T00:22:33.285915Z; passed=true.
- Auditoría del entorno QA actualizado: 58 dependencias analizadas, sin avisos conocidos reportados en ese corte. No es certificación de ausencia de vulnerabilidades.
- Código revisado para patrones conocidos de secretos: sin coincidencias en el análisis acotado registrado. No es prueba formal de ausencia de todo secreto.
- iOS y dispositivos físicos, selector real de fotos, correo real y FCM/APNs no certificados.

Los registros completos y hashes de APK están en la entrega local, directorio avance-20261106. No se exponen credenciales ni datos reales. La APK de integración es distinta de la APK normal de demostración.

Los intentos fallidos se conservaron: selector de regreso dependiente de idioma y compositor de mensajes con teclado abierto. Se corrigieron y se repitió la suite antes del resultado final. También se verificó el arranque del servidor QA reutilizable.

Esta rama no equivale a una publicación oficial. Se conserva main y se evita activar builds remotos con el commit de revisión. Los porcentajes de cobertura/Sonar históricos no se reutilizan como medición de esta versión.
