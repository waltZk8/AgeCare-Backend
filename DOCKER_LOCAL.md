# AgeCare en Docker: backend y PostgreSQL

La contenerización conserva Python/FastAPI y PostgreSQL. La web y una futura APK consumen la misma API; Docker no convierte la aplicación en un ejecutable Windows ni crea la APK.

## Preparación local

Se requiere Docker Engine con Compose v2. No se necesita un servicio de nube ni cuenta de Spike.

1. Generar dos cadenas aleatorias hexadecimales de 64 caracteres con `python -c "import secrets; print(secrets.token_hex(32))"` (ejecutar dos veces).
2. Asignarlas en la terminal local a `AGECARE_DOCKER_DB_PASSWORD` y `AGECARE_DOCKER_JWT_SECRET`. En PowerShell: `$env:AGECARE_DOCKER_DB_PASSWORD='valor_generado'` y `$env:AGECARE_DOCKER_JWT_SECRET='otro_valor_generado'`. No incorporarlas a Git.
3. Comprobar la configuración: `docker compose -f compose.local.yml config --quiet`.
4. Iniciar: `docker compose -f compose.local.yml up --build -d`.
5. Revisar: `docker compose -f compose.local.yml ps` y `docker compose -f compose.local.yml logs api`.
6. Abrir `http://127.0.0.1:8000/docs` y `http://127.0.0.1:8000/ready`. Las migraciones se ejecutan antes de iniciar la API.
7. Detener conservando los datos: `docker compose -f compose.local.yml down`.

La base solo es accesible por la red interna de Compose. La API se publica exclusivamente en localhost. No se cargan las variables de producción. Correo, IA externa y Spike permanecen desactivados; simulación local habilitada.

El registro local crea cuentas con correo pendiente porque el envío está desactivado. No se omite la confirmación en producción ni se incorpora una puerta de acceso local a la API. Las pruebas automáticas usan cuentas ficticias confirmadas en una base efímera.

## Alcance y comprobación

Esta configuración contiene backend y base de datos. La imagen del frontend y el empaquetado Android son entregas separadas. Se mantienen las versiones mayores actuales; para una entrega reproducible definitiva deben fijarse los digest de las imágenes y la totalidad de dependencias transitivas.

En el entorno de esta entrega no está instalado Docker. La configuración se revisa estáticamente; **la construcción y ejecución de estos contenedores quedan sin verificar**. No presentar Docker como probado hasta ejecutar los pasos anteriores.
