# Administración de Pro

Desde la carpeta backend, con las dependencias instaladas y `DATABASE_URL` definido en el entorno de administración, ejecuta:

```text
python scripts/plan_pro.py cuidadora@example.invalid ver
python scripts/plan_pro.py cuidadora@example.invalid activar
python scripts/plan_pro.py cuidadora@example.invalid desactivar
```

Comprueba primero el entorno de destino. Activa Pro solo tras confirmar el pago por el canal de soporte. `ver` no escribe. Las otras acciones reutilizan el servicio de planes y admiten repetir la misma orden. El script informa el plan actual y no imprime la cadena de conexión ni otras credenciales.
