# AgeCare — entrega del avance móvil

Corte: 6 de noviembre de 2026, America/Santiago. Algunas evidencias tienen fecha 7 de noviembre en UTC. Este archivo describe un prototipo QA, no una certificación de producción ni aprobación clínica.

## Resultado y acceso

La aplicación es Flutter para móvil. La APK de demostración se genera desde `lib/main.dart`, separada del ejecutable de pruebas. Paquete QA: `com.example.agecare_frontend.qa`. Se conecta al servidor local `http://10.0.2.2:8741`; requiere el emulador oficial de Android y el servidor QA en este PC. No es una APK autónoma sin backend ni un instalador para iPhone.

El directorio `backend` y el directorio `frontend` de esta entrega son worktrees basados en las últimas ramas `main` consultadas de GitHub. Los directorios de trabajo anteriores y sus datos se conservan. Rama preparada en ambos: `codex/agecare-maestro-20261106`. Consultar el registro de publicación para distinguir un commit local de una rama efectivamente subida. No se fusionó a `main` ni se migró la base real como parte de esta entrega.

## Matriz de avance del plan maestro

| Bloque | Implementado en este avance | Estado y límite |
|---|---|---|
| Fuentes y trazabilidad | Índice selectivo de fuentes, decisiones y registro de pruebas | Preparado; conservar actualizado por cambios materiales |
| Inicio | Resumen del círculo: actividades pendientes, dosis almacenadas y próximo control; estados vacíos/error | Implementado y probado. No interpreta datos clínicos |
| Más y cuenta | Mi cuenta, círculos, avisos, cuidadoras, accesibilidad y Acerca de | Implementado; destinos reales |
| Accesibilidad | Texto 100/125/150/200 %, respeto del tamaño mayor del sistema y contraste reforzado; preferencias locales | Pruebas de pantallas concretas. Falta evaluación integral con lectores de pantalla y usuarios |
| Teléfono/tablet | Límites de ancho en pantallas nuevas; menú amplio de Adulto mayor previo | Parcial: revisión física de teléfono y tablet pendiente |
| Agenda | Calendario mensual y detalle diario mediante las operaciones existentes | Implementado; prueba del cambio de día y retiro de datos anteriores |
| Recuperación | Código de 15 minutos, hash, un uso, límites y revocación de sesiones; UI móvil | Implementado. Correo sustituido en QA; falta prueba real de entrega con configuración aprobada |
| Seguridad de sesión | Permisos existentes conservados; códigos de recuperación, revocación de sesiones antiguas y concurrentes | Pruebas negativas y PostgreSQL aislado. No equivale a un pentest externo |
| Medicamentos | Familiar/Médico editan; Cuidador registra tomas; consulta por perfiles autorizados | Regresión Android y concurrencia PG aprobadas. No calcular dosis |
| Fotografías | Cuidador comparte en su círculo; normalización de imágenes y control de acceso previos | Recorrido con imagen de prueba y selector sustituido. Falta selector real/dispositivo físico |
| Telemetría | Simulador rotulado y lecturas trazables existentes | Prototipo simulado; no conexión real a Spike ni alarmas clínicas |
| Avisos dentro de app | Bandeja del servidor, estados leído/sin leer y navegación interna autorizada | Implementado; se actualiza al abrir/actualizar. No garantiza entrega remota |
| Push nativo | Recordatorios locales previos, separados de bandeja y web push | FCM/APNs nativos pendientes de configuración y pruebas en dispositivos |
| Asistente | Pantalla por círculo, validación de acceso, cancelación de respuestas antiguas y error de proveedor no configurado | Implementado. No se hicieron llamadas pagadas ni se certificó calidad clínica del modelo |
| Cuidadoras/cuidadores | Catálogo, búsqueda, perfil publicado voluntariamente, consultas, respuestas, cierre/reapertura y aceptación | Implementado núcleo móvil. Avatares/certificados profesionales del backend aún no tienen interfaz móvil completa |
| Registros | Metadatos operativos, ID de correlación validado, exclusión de excepciones con valores sensibles, diagnóstico móvil limitado | Implementado. Pendientes retención/acceso operativo formal, alertas externas y auditoría clínica conforme a política aprobada |
| Dependencias | Pillow 13.0.0 y pypdf 6.21.4; entorno QA actualizado y auditado | Sin avisos conocidos en el entorno analizado al corte; no garantiza ausencia de vulnerabilidades futuras |
| PostgreSQL | Migración completa hasta `password_reset_20261106`; seis escenarios concurrentes/negativos | Validado en PostgreSQL 16 local separado. No ejecutado en Neon real |
| Android | Compilación, dos recorridos nativos y APK QA de demostración | Ver evidencias y hash del artefacto final. Falta un Android físico |
| iPhone/iPad | Código común Flutter y configuración de nombre/permisos conservada | Sin compilación ni QA iOS: requiere macOS/Xcode y firma/distribución Apple |
| Distribución oficial | Se eliminó la firma release con clave debug por defecto y se añadió bloqueo sin firma/identificador oficial | Pendiente configuración oficial; no subir la APK QA a tiendas |
| Continuidad | Manual técnico, contrato OpenAPI generado y fuentes | Verificado en el entorno local indicado; mantener al cambiar código o infraestructura |

## Evidencia de este avance

En `../../avance-20261106` desde cualquiera de los repos de esta entrega:

- `review-analyze.log`: análisis estático del frontend de entrega.
- `review-flutter-tests.log`: 90 pruebas Flutter aprobadas tras la corrección del compositor y de la captura de pruebas.
- `review-backend-tests.log`: 109 pruebas backend aprobadas en el entorno actualizado.
- `postgres-result.json` y `postgres-check-secure.log`: seis comprobaciones reales contra PostgreSQL, incluyendo carreras de creación/edición y uso único de recuperación.
- `native-launch.json` y `native-result-final.json`: APK de pruebas identificada por hash y resultado posterior a su instalación. Dos recorridos completos, sin fallos en la ejecución final.
- `dependency-audit.json`: análisis inicial con hallazgos; `dependency-audit-secure.json`: análisis del entorno corregido. No confundir entradas repetidas de avisos con exploits demostrados.
- `native-first-attempt.json` y `native-second-attempt.json`: fallos conservados para trazabilidad, corregidos antes del resultado final.
- `demo-build.log`: compilación de la app normal QA. La ubicación y hash de la APK entregada se registran en `artefacto-final.json`.

Estas pruebas no miden cobertura de código. Los porcentajes históricos de pytest/c8/Sonar no certifican esta versión y no deben reutilizarse como métricas actuales.

## Pendientes antes de un piloto real

1. Revisar el entorno objetivo y aplicar las migraciones con respaldo y reversión comprobados; no ejecutar comandos de esta guía apuntando a producción por accidente.
2. Verificar recuperación por correo real, entrega y manejo del código sin revelar cuentas.
3. Configurar y probar FCM/APNs si se requieren avisos nativos remotos. Ningún recordatorio del prototipo debe venderse como alarma clínica o emergencia garantizada.
4. Compilar y probar en iPhone/iPad y Android físico, incluidos fotos, permisos, segundo plano, reinicio y accesibilidad.
5. Completar imágenes/documentos profesionales en móvil si entran en la demostración acordada; el perfil autodeclarado no acredita a un profesional.
6. Acordar consentimiento y tratamiento de datos de salud, retención, auditoría clínica, roles operativos y respuesta a incidentes antes de datos reales. No se inventó una política legal ni una aprobación empresarial.
7. Definir identificadores oficiales, firma y canal de distribución. Verificar cuotas gratuitas antes de cualquier compilación en la nube.
8. Finalizar comparación visual con los wireframes, lector de pantalla y pruebas con usuarios. Esta entrega mejora la experiencia, pero no acredita conformidad integral WCAG ni paridad completa con la web.

## Cambios de infraestructura y límites de publicación

Se creó un contenedor Docker PostgreSQL local de QA y un volumen nuevo; se conservaron registros y archivos anteriores. No se crearon servicios pagados. La base local permite probar las migraciones reales; SQLite sigue sirviendo los datos ficticios de la demo móvil. La app y el backend no se han convertido por ello en un despliegue completo dentro de Docker.

La autorización posterior del propietario permite publicar mejoras validadas. Para esta entrega se prepara la rama revisable, sin fusionar `main`. La rama móvil lleva desactivado su despliegue automático de Vercel para evitar compilaciones ajenas al objetivo móvil y consumo de cuotas. Render no tenía un workspace seleccionado en el conector; no se eligió uno por inferencia ni se inició un despliegue de producción.
