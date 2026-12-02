-- Permisos de lectura de la consola sobre las vistas de app_reportes.
--
-- La migración admin_report_views_20261201 los otorga sola si el rol
-- agecare_admin_jobs ya existe. Si el rol se crea después, ejecutar este
-- archivo una vez con el usuario dueño de la base. Repetirlo no cambia nada.
--
-- El rol se crea con SQL (por ejemplo, en el SQL Editor de Neon). No usar el
-- botón de roles de la consola de Neon ni su API: esos roles entran en
-- neon_superuser y pueden leer y modificar todas las tablas.
--
--     CREATE ROLE agecare_admin_jobs LOGIN PASSWORD '<la define quien administra>';
--
-- La contraseña no se guarda en este archivo ni en el repositorio.

GRANT USAGE ON SCHEMA app_reportes TO agecare_admin_jobs;
GRANT SELECT ON app_reportes.admin_usuarios, app_reportes.admin_suscripciones TO agecare_admin_jobs;
