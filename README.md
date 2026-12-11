# FarmaPlus - versión corregida

## Estructura

- `pyproject.toml`: dependencias y configuración de Flet 1.1.4.
- `src/farmacia_app.py`: aplicación completa.
- `src/assets/datos_iniciales/admin.db`: acá debe ir tu base de datos original con el catálogo de medicamentos.

## Importante: base de datos de medicamentos

El archivo `admin.db` no estaba incluido en el archivo de código que recibí. Por eso no puedo incorporarlo al paquete. Si no lo copiás a `src/assets/datos_iniciales/admin.db`, la aplicación crea la estructura SQLite pero el catálogo comienza vacío.

La app copia esa base al almacenamiento privado del dispositivo la primera vez que se ejecuta. Después trabaja sobre la copia persistente, por lo que las ventas y el stock no modifican el archivo empaquetado.

## Instalar y ejecutar en PC

Desde la carpeta `FarmaPlus_corregido`:

```bash
python -m pip install -e .
flet run src/farmacia_app.py
```

Si ejecutás directamente el módulo:

```bash
python src/farmacia_app.py
```

## Compilar APK

Con Java 17 y Android SDK configurados (Flet puede instalar herramientas faltantes):

```bash
flet build apk
```

## Correo de recuperación

La recuperación por correo requiere configurar estas variables de entorno antes de iniciar/compilar la app:

- `FARMAPLUS_SMTP_USER`: cuenta de Gmail remitente.
- `FARMAPLUS_SMTP_PASS`: contraseña de aplicación de Gmail.
- Opcionales: `FARMAPLUS_SMTP_HOST` y `FARMAPLUS_SMTP_PORT`.

No escribas la contraseña de Gmail directamente en el código fuente.

## Cambios aplicados

- `FilePicker` se registra una sola vez en `page.services` y se reutiliza para exportar el PDF.
- `reportlab` queda declarado como dependencia.
- `admin.db` se busca en los assets empaquetados y se copia al almacenamiento escribible de Flet.
- Las contraseñas nuevas se guardan con PBKDF2-HMAC-SHA256 y sal aleatoria. Las cuentas antiguas con SHA-256 siguen pudiendo iniciar sesión y migran el hash al autenticarse.
- Los códigos de recuperación siguen usando hash SHA-256, ya que son códigos aleatorios de un solo uso y corta duración.
- Se escapan los datos dinámicos insertados en `Paragraph` de ReportLab.
- El número del comprobante incluye microsegundos para reducir colisiones.
- Se quitó `view=ft.AppView.WEB_BROWSER` para no forzar la ejecución en navegador al empaquetar Android.

La revisión realizada es estática: se comprobó la sintaxis del archivo. Aún hay que ejecutar la app y probar el APK en un dispositivo real.
