import flet as ft
import sqlite3
import hashlib
import hmac
import secrets
import smtplib
import shutil
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from xml.sax.saxutils import escape
import os
import re
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer


CARPETA = Path(__file__).resolve().parent
DATOS = Path(os.getenv("FLET_APP_STORAGE_DATA", str(CARPETA))).resolve()
DATOS.mkdir(parents=True, exist_ok=True)

CARPETA_FACTURAS = DATOS / "facturas"
CARPETA_FACTURAS.mkdir(parents=True, exist_ok=True)


def _copiar_inicial(nombre):
    """Copia la base de datos empaquetada al almacenamiento escribible, una sola vez."""
    destino = DATOS / nombre
    if destino.exists():
        return destino

    assets_dir = Path(os.getenv("FLET_ASSETS_DIR", str(CARPETA / "assets"))).resolve()
    posibles_origenes = (
        assets_dir / "datos_iniciales" / nombre,
        CARPETA / "datos_iniciales" / nombre,
    )
    for origen in posibles_origenes:
        if origen.is_file():
            shutil.copy2(origen, destino)
            break
    return destino


DB_ADMIN = _copiar_inicial("admin.db")   # con tus medicamentos
DB_USUARIOS = DATOS / "usuarios.db"      # empieza vacía

#Envio de correos
# Se configuran con variables de entorno para no dejar la clave escrita en el código:
#   FARMAPLUS_SMTP_USER = tucorreo@gmail.com
#   FARMAPLUS_SMTP_PASS = contraseña de aplicación de Gmail (16 letras)
SMTP_HOST = os.getenv("FARMAPLUS_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("FARMAPLUS_SMTP_PORT", "587"))
SMTP_USER = os.getenv("FARMAPLUS_SMTP_USER", "")
SMTP_PASS = os.getenv("FARMAPLUS_SMTP_PASS", "")

MINUTOS_VALIDEZ_CODIGO = 15
MAX_INTENTOS_CODIGO = 5
SEGUNDOS_ENTRE_ENVIOS = 60

# Categorías que se muestran como filtros (agregá o cambiá las que quieras)
CATEGORIAS = [
    "Analgésicos",
    "Antibióticos",
    "Antiinflamatorios",
    "Antialérgicos",
    "Vitaminas",
]

# colores
FONDO = "#EEF5F4"
TEAL = "#0B5D63"
TEAL_OSCURO = "#083F44"
TEAL_SUAVE = "#D5EBE8"
TEXTO = "#1F2D33"
TEXTO_SUAVE = "#5F7279"
BLANCO = "#FFFFFF"
SOMBRA = "#16000000"
ROJO = "#D64545"
NARANJA = "#E08A1E"
VERDE = "#2E9E6B"


# Base de datos
def crear_tablas():
    conn = sqlite3.connect(DB_USUARIOS)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS registros(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            Usuario VARCHAR UNIQUE NOT NULL,
            clave VARCHAR NOT NULL,
            nombre_completo TEXT,
            email TEXT,
            telefono TEXT,
            fecha_registro TEXT
        )
    """)
    # Migración segura: agrega los datos nuevos sin borrar cuentas existentes.
    columnas_registros = [c[1] for c in conn.execute("PRAGMA table_info(registros)")]
    for columna, tipo in (
        ("nombre_completo", "TEXT"),
        ("email", "TEXT"),
        ("telefono", "TEXT"),
        ("fecha_registro", "TEXT"),
    ):
        if columna not in columnas_registros:
            conn.execute(f"ALTER TABLE registros ADD COLUMN {columna} {tipo}")
    # El correo debe ser único cuando se informa; las cuentas anteriores pueden tenerlo vacío.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_registros_email
        ON registros(email) WHERE email IS NOT NULL AND email != ''
    """)
    # Códigos temporales para recuperar la cuenta
    conn.execute("""
        CREATE TABLE IF NOT EXISTS recuperaciones(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL,
            codigo TEXT NOT NULL,
            creado TEXT NOT NULL,
            expira TEXT NOT NULL,
            intentos INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()

    conn = sqlite3.connect(DB_ADMIN)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS medicamentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            medicamento TEXT UNIQUE NOT NULL,
            codigo_barra TEXT UNIQUE,
            laboratorio TEXT,
            categoria TEXT DEFAULT 'Otros',
            stock INTEGER NOT NULL,
            precio REAL NOT NULL
        )
    """)
    # Si la base ya existía sin la columna "categoria", se la agrega
    columnas = [c[1] for c in conn.execute("PRAGMA table_info(medicamentos)")]
    if "categoria" not in columnas:
        conn.execute("ALTER TABLE medicamentos ADD COLUMN categoria TEXT DEFAULT 'Otros'")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS ventas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario TEXT NOT NULL,
            medicamento_id INTEGER NOT NULL,
            medicamento TEXT NOT NULL,
            cantidad INTEGER NOT NULL,
            precio_unitario REAL NOT NULL,
            total REAL NOT NULL,
            fecha TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


ITERACIONES_PBKDF2 = 600_000
PREFIJO_HASH = "pbkdf2_sha256"


def hash_clave(clave: str) -> str:
    """Genera un hash PBKDF2-HMAC-SHA256 con sal aleatoria por contraseña."""
    sal = secrets.token_bytes(16)
    derivada = hashlib.pbkdf2_hmac(
        "sha256", clave.encode("utf-8"), sal, ITERACIONES_PBKDF2
    )
    return f"{PREFIJO_HASH}${ITERACIONES_PBKDF2}${sal.hex()}${derivada.hex()}"


def verificar_clave(clave: str, hash_guardado: str) -> bool:
    """Verifica hashes PBKDF2 nuevos y hashes SHA-256 antiguos."""
    if hash_guardado.startswith(PREFIJO_HASH + "$"):
        try:
            prefijo, iteraciones, sal_hex, hash_hex = hash_guardado.split("$", 3)
            if prefijo != PREFIJO_HASH:
                return False
            derivada = hashlib.pbkdf2_hmac(
                "sha256", clave.encode("utf-8"), bytes.fromhex(sal_hex), int(iteraciones)
            )
            return hmac.compare_digest(derivada.hex(), hash_hex)
        except (ValueError, TypeError):
            return False

    # Compatibilidad con cuentas creadas por versiones anteriores de FarmaPlus.
    hash_antiguo = hashlib.sha256(clave.encode("utf-8")).hexdigest()
    return hmac.compare_digest(hash_antiguo, hash_guardado)


def agregar_usuario(usuario: str, clave: str, nombre_completo: str, email: str, telefono: str) -> bool:
    conn = sqlite3.connect(DB_USUARIOS)
    try:
        conn.execute(
            """INSERT INTO registros
               (Usuario, clave, nombre_completo, email, telefono, fecha_registro)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                usuario,
                hash_clave(clave),
                nombre_completo,
                email.lower().strip(),
                telefono.strip(),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def validar_usuario(usuario: str, clave: str) -> bool:
    conn = sqlite3.connect(DB_USUARIOS)
    try:
        fila = conn.execute(
            "SELECT id, clave FROM registros WHERE Usuario = ?", (usuario,)
        ).fetchone()
        if fila is None:
            return False

        usuario_id, hash_guardado = fila
        if not verificar_clave(clave, hash_guardado):
            return False

        # Migra automáticamente el hash SHA-256 antiguo al primer inicio de sesión correcto.
        if not hash_guardado.startswith(PREFIJO_HASH + "$"):
            conn.execute(
                "UPDATE registros SET clave = ? WHERE id = ?",
                (hash_clave(clave), usuario_id),
            )
            conn.commit()
        return True
    finally:
        conn.close()


# ---------- Recuperación de usuario / contraseña ----------
FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"


def enviar_correo(destino: str, asunto: str, cuerpo: str):
    """Envía un correo de texto. Devuelve (True, '') o (False, motivo)."""
    if not SMTP_USER or not SMTP_PASS:
        return False, "El envío de correos no está configurado."
    mensaje = EmailMessage()
    mensaje["From"] = f"FarmaPlus <{SMTP_USER}>"
    mensaje["To"] = destino
    mensaje["Subject"] = asunto
    mensaje.set_content(cuerpo)
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as servidor:
            servidor.starttls()
            servidor.login(SMTP_USER, SMTP_PASS)
            servidor.send_message(mensaje)
        return True, ""
    except Exception as error:
        return False, f"No se pudo enviar el correo ({type(error).__name__})."


def crear_codigo_recuperacion(email: str):
    """Genera un código de 6 dígitos para el correo indicado.
    Devuelve ('ok', usuario, codigo), ('espera', None, None) o ('no_existe', None, None)."""
    email = email.strip().lower()
    conn = sqlite3.connect(DB_USUARIOS)
    try:
        fila = conn.execute(
            "SELECT Usuario FROM registros WHERE lower(email) = ?", (email,)
        ).fetchone()
        if fila is None:
            return "no_existe", None, None
        usuario = fila[0]

        ahora = datetime.now()
        previo = conn.execute(
            "SELECT creado FROM recuperaciones WHERE email = ? ORDER BY id DESC LIMIT 1",
            (email,),
        ).fetchone()
        if previo:
            creado = datetime.strptime(previo[0], FORMATO_FECHA)
            if (ahora - creado).total_seconds() < SEGUNDOS_ENTRE_ENVIOS:
                return "espera", None, None

        codigo = f"{secrets.randbelow(1_000_000):06d}"
        conn.execute("DELETE FROM recuperaciones WHERE email = ?", (email,))
        conn.execute(
            "INSERT INTO recuperaciones (email, codigo, creado, expira, intentos) "
            "VALUES (?, ?, ?, ?, 0)",
            (
                email,
                hashlib.sha256(codigo.encode("utf-8")).hexdigest(),
                ahora.strftime(FORMATO_FECHA),
                (ahora + timedelta(minutes=MINUTOS_VALIDEZ_CODIGO)).strftime(FORMATO_FECHA),
            ),
        )
        conn.commit()
        return "ok", usuario, codigo
    finally:
        conn.close()


def borrar_codigo_recuperacion(email: str):
    conn = sqlite3.connect(DB_USUARIOS)
    conn.execute("DELETE FROM recuperaciones WHERE email = ?", (email.strip().lower(),))
    conn.commit()
    conn.close()


def restablecer_clave(email: str, codigo: str, nueva_clave: str):
    """Cambia la clave si el código es correcto. Devuelve (True, '') o (False, motivo)."""
    email = email.strip().lower()
    conn = sqlite3.connect(DB_USUARIOS)
    try:
        fila = conn.execute(
            "SELECT id, codigo, expira, intentos FROM recuperaciones WHERE email = ?",
            (email,),
        ).fetchone()
        if fila is None:
            return False, "Código inválido o vencido. Pedí uno nuevo."

        rec_id, codigo_hash, expira, intentos = fila
        if datetime.now() > datetime.strptime(expira, FORMATO_FECHA) or intentos >= MAX_INTENTOS_CODIGO:
            conn.execute("DELETE FROM recuperaciones WHERE id = ?", (rec_id,))
            conn.commit()
            return False, "Código inválido o vencido. Pedí uno nuevo."

        if not hmac.compare_digest(
            codigo_hash, hashlib.sha256(codigo.strip().encode("utf-8")).hexdigest()
        ):
            conn.execute(
                "UPDATE recuperaciones SET intentos = intentos + 1 WHERE id = ?", (rec_id,)
            )
            conn.commit()
            return False, "El código no es correcto."

        conn.execute(
            "UPDATE registros SET clave = ? WHERE lower(email) = ?",
            (hash_clave(nueva_clave), email),
        )
        conn.execute("DELETE FROM recuperaciones WHERE email = ?", (email,))
        conn.commit()
        return True, ""
    finally:
        conn.close()


def obtener_medicamentos(busqueda: str = "", categoria: str = "Todos"):
    consulta = (
        "SELECT id, medicamento, codigo_barra, categoria, stock, precio "
        "FROM medicamentos WHERE 1=1"
    )
    parametros = []
    if busqueda:
        consulta += " AND (medicamento LIKE ? OR codigo_barra LIKE ?)"
        parametros += [f"%{busqueda}%", f"%{busqueda}%"]
    if categoria != "Todos":
        consulta += " AND categoria = ?"
        parametros.append(categoria)
    consulta += " ORDER BY medicamento"

    conn = sqlite3.connect(DB_ADMIN)
    filas = conn.execute(consulta, parametros).fetchall()
    conn.close()
    return filas


def comprar_carrito(items, usuario: str):
    """Compra todo el carrito en una sola operación.
    items: lista de (medicamento_id, cantidad).
    Si algún producto no tiene stock, no se compra nada.
    Devuelve (True, total) o (False, mensaje_de_error)."""
    conn = sqlite3.connect(DB_ADMIN)
    try:
        fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        total_general = 0.0

        for medicamento_id, cantidad in items:
            fila = conn.execute(
                "SELECT medicamento, precio, stock FROM medicamentos WHERE id = ?",
                (medicamento_id,),
            ).fetchone()
            if fila is None:
                conn.rollback()
                return False, "Un medicamento del carrito ya no está disponible"
            nombre, precio, stock = fila

            cursor = conn.execute(
                "UPDATE medicamentos SET stock = stock - ? WHERE id = ? AND stock >= ?",
                (cantidad, medicamento_id, cantidad),
            )
            if cursor.rowcount == 0:
                conn.rollback()
                return False, f"No hay stock suficiente de {nombre} (disponible: {stock})"

            total = precio * cantidad
            total_general += total
            conn.execute(
                "INSERT INTO ventas (usuario, medicamento_id, medicamento, cantidad, "
                "precio_unitario, total, fecha) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (usuario, medicamento_id, nombre, cantidad, precio, total, fecha),
            )

        conn.commit()
        return True, total_general
    except Exception:
        conn.rollback()
        return False, "Ocurrió un error al procesar la compra"
    finally:
        conn.close()


def formato_precio(valor: float) -> str:
    # 12345 -> $12.345
    return "$" + f"{valor:,.0f}".replace(",", ".")


# Comprobante en PDF
def crear_comprobante(usuario: str, detalle, total: float):
    """detalle: lista de (nombre, cantidad, precio_unitario).
    Devuelve (numero, ruta_pdf)."""
    ahora = datetime.now()
    numero = ahora.strftime("%Y%m%d%H%M%S%f")
    ruta = CARPETA_FACTURAS / f"comprobante_{numero}.pdf"

    doc = SimpleDocTemplate(str(ruta), pagesize=A4, title=f"Comprobante {numero}")
    estilos = getSampleStyleSheet()
    elementos = [
        Paragraph("FARMACIA", estilos["Title"]),
        Paragraph(f"Comprobante N° {numero}", estilos["Heading3"]),
        Paragraph(f"Fecha: {ahora.strftime('%d/%m/%Y %H:%M')}", estilos["Normal"]),
        Paragraph(f"Cliente: {escape(str(usuario))}", estilos["Normal"]),
        Spacer(1, 1 * cm),
    ]

    datos = [["Medicamento", "Cant.", "Precio", "Subtotal"]]
    for nombre, cantidad, precio in detalle:
        datos.append([
            Paragraph(escape(str(nombre)), estilos["Normal"]),  # permite saltos de línea sin interpretar etiquetas
            cantidad,
            formato_precio(precio),
            formato_precio(precio * cantidad),
        ])
    datos.append(["", "", "TOTAL", formato_precio(total)])

    tabla = Table(datos, colWidths=[8 * cm, 2 * cm, 3.5 * cm, 3.5 * cm])
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(TEAL)),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -2), 0.5, colors.grey),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (-2, -1), (-1, -1), "Helvetica-Bold"),
        ("LINEABOVE", (-2, -1), (-1, -1), 1, colors.black),
    ]))
    elementos.append(tabla)
    elementos.append(Spacer(1, 1 * cm))
    elementos.append(Paragraph("¡Gracias por su compra!", estilos["Normal"]))

    doc.build(elementos)
    return numero, ruta


# componentes reutilizables
def boton(texto, on_click, color=TEAL, icono=None, ancho=None, disabled=False):
    return ft.Button(
        texto,
        icon=icono,
        on_click=on_click,
        disabled=disabled,
        width=ancho,
        style=ft.ButtonStyle(
            bgcolor=color,
            color=BLANCO,
            shape=ft.RoundedRectangleBorder(radius=12),
            padding=16,
        ),
    )


def campo(label, ancho=None, **kwargs):
    return ft.TextField(
        label=label,
        width=ancho,
        filled=True,
        bgcolor=BLANCO,
        border_radius=12,
        border_color="transparent",
        focused_border_color=TEAL,
        label_style=ft.TextStyle(color=TEXTO_SUAVE),
        **kwargs,
    )


def tarjeta_contenedor(contenido, ancho=None):
    return ft.Container(
        content=contenido,
        width=ancho,
        padding=32,
        bgcolor=BLANCO,
        border_radius=24,
        shadow=ft.BoxShadow(blur_radius=30, color=SOMBRA, offset=ft.Offset(0, 10)),
    )


def logo(tamano=56):
    return ft.Container(
        content=ft.Icon(ft.Icons.LOCAL_PHARMACY, color=BLANCO, size=tamano * 0.55),
        width=tamano,
        height=tamano,
        bgcolor=TEAL,
        border_radius=tamano / 3,
        alignment=ft.Alignment(0, 0),
    )


# interfaz gráfica
def main(page: ft.Page):
    file_picker = ft.FilePicker()
    page.services.append(file_picker)

    page.title = "Farmacia 💊"
    page.window.width = 1000
    page.window.height = 720
    page.bgcolor = FONDO
    page.padding = 24
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER

    # Anchos adaptables (en el celular el ancho es ~360 px)
    es_movil = page.platform in (ft.PagePlatform.ANDROID, ft.PagePlatform.IOS)
    ancho_pagina = page.width or (360 if es_movil else 1000)
    ANCHO = min(950, ancho_pagina - 48)
    ANCHO_CARD = min(440, ANCHO)
    ANCHO_CAMPO = min(320, ANCHO_CARD - 64)
    ANCHO_DIALOGO = min(380, ANCHO)

    # Carrito: {id_medicamento: {"nombre", "precio", "stock", "cantidad"}}
    carrito = {}

    # home
    def pantalla_home(usuario: str):
        page.clean()
        page.scroll = ft.ScrollMode.AUTO
        page.vertical_alignment = ft.MainAxisAlignment.START
        page.bgcolor = FONDO

        estado = {"categoria": "Todos"}
        categorias = ["Todos"] + CATEGORIAS

        buscador = ft.TextField(
            hint_text="Buscar medicamento o código de barras...",
            prefix_icon=ft.Icons.SEARCH_ROUNDED,
            filled=True,
            bgcolor=BLANCO,
            border_radius=16,
            border_color="#DCE9E7",
            focused_border_color=TEAL,
            height=52,
            text_size=14,
            content_padding=16,
            on_change=lambda e: refrescar(),
            expand=True,
        )

        filtros = ft.Row(wrap=True, spacing=8, run_spacing=8)
        contador = ft.Text(size=12, color=TEXTO_SUAVE)
        grilla = ft.GridView(
            expand=True,
            max_extent=285,
            child_aspect_ratio=0.82,
            spacing=16,
            run_spacing=16,
        )

        texto_cantidad = ft.Text("0", size=11, weight=ft.FontWeight.BOLD, color=BLANCO)
        globito_carrito = ft.Container(
            content=texto_cantidad,
            bgcolor="#E08A1E",
            border_radius=20,
            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
            visible=False,
        )

        def actualizar_contador_carrito():
            unidades = sum(it["cantidad"] for it in carrito.values())
            texto_cantidad.value = str(unidades)
            globito_carrito.visible = unidades > 0

        def aviso(texto, color=TEAL_OSCURO):
            page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(texto, color=BLANCO),
                    bgcolor=color,
                    duration=1800,
                )
            )

        def agregar_al_carrito(med):
            med_id, nombre, codigo, categoria, stock, precio = med
            item = carrito.get(med_id)
            actual = item["cantidad"] if item else 0

            if actual + 1 > stock:
                aviso(f"No hay más stock de {nombre}", ROJO)
                return

            if item:
                item["cantidad"] += 1
                item["stock"] = stock
                item["precio"] = precio
            else:
                carrito[med_id] = {
                    "nombre": nombre,
                    "precio": precio,
                    "stock": stock,
                    "cantidad": 1,
                }

            actualizar_contador_carrito()
            aviso(f"{nombre} agregado al carrito", VERDE)
            page.update()

        def tarjeta(med):
            med_id, nombre, codigo, categoria, stock, precio = med

            if stock == 0:
                texto_stock, color_stock, fondo_stock = "AGOTADO", ROJO, "#FCE8E8"
            elif stock <= 5:
                texto_stock, color_stock, fondo_stock = f"ÚLTIMAS {stock} UNID.", NARANJA, "#FFF3DF"
            else:
                texto_stock, color_stock, fondo_stock = f"DISPONIBLE · {stock}", VERDE, "#E5F5ED"

            icono_categoria = {
                "Analgésicos": ft.Icons.HEALING_OUTLINED,
                "Antibióticos": ft.Icons.MEDICAL_SERVICES_OUTLINED,
                "Antiinflamatorios": ft.Icons.FAVORITE_BORDER_ROUNDED,
                "Antialérgicos": ft.Icons.AIR_ROUNDED,
                "Vitaminas": ft.Icons.WB_SUNNY_OUTLINED,
            }.get(categoria, ft.Icons.MEDICATION_OUTLINED)

            return ft.Container(
                padding=18,
                bgcolor=BLANCO,
                border=ft.Border.all(1, "#E5EFED"),
                border_radius=22,
                shadow=ft.BoxShadow(blur_radius=18, color="#10083F44", offset=ft.Offset(0, 6)),
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Container(
                                    content=ft.Icon(icono_categoria, color=TEAL, size=27),
                                    width=54,
                                    height=54,
                                    bgcolor="#E7F3F1",
                                    border_radius=17,
                                    alignment=ft.Alignment(0, 0),
                                ),
                                ft.Container(
                                    content=ft.Text(
                                        texto_stock,
                                        size=9,
                                        weight=ft.FontWeight.BOLD,
                                        color=color_stock,
                                    ),
                                    bgcolor=fondo_stock,
                                    border_radius=20,
                                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                                ),
                            ],
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                        ft.Column(
                            [
                                ft.Text(
                                    categoria or "Otros",
                                    size=11,
                                    color=TEAL,
                                    weight=ft.FontWeight.W_600,
                                    max_lines=1,
                                ),
                                ft.Text(
                                    nombre,
                                    size=16,
                                    weight=ft.FontWeight.BOLD,
                                    color=TEXTO,
                                    max_lines=2,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    f"Código: {codigo}" if codigo else "Producto de farmacia",
                                    size=10,
                                    color=TEXTO_SUAVE,
                                    max_lines=1,
                                ),
                            ],
                            spacing=5,
                            expand=True,
                        ),
                        ft.Divider(height=1, color="#EDF2F1"),
                        ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Text("PRECIO", size=9, color=TEXTO_SUAVE, weight=ft.FontWeight.BOLD),
                                        ft.Text(
                                            formato_precio(precio),
                                            size=22,
                                            weight=ft.FontWeight.BOLD,
                                            color=TEAL_OSCURO,
                                        ),
                                    ],
                                    spacing=1,
                                    expand=True,
                                ),
                                ft.Container(
                                    content=ft.Icon(ft.Icons.SHOPPING_BAG_OUTLINED, color=BLANCO, size=19),
                                    width=42,
                                    height=42,
                                    bgcolor=TEAL,
                                    border_radius=14,
                                    alignment=ft.Alignment(0, 0),
                                    on_click=lambda e, m=med: agregar_al_carrito(m),
                                    ink=True,
                                    tooltip="Agregar al carrito",
                                ),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=12,
                    expand=True,
                ),
            )

        # Carrito de compras
        def abrir_carrito(e=None):
            mensaje = ft.Text(color=ROJO, size=12)
            lista = ft.Column(tight=True, spacing=10, width=ANCHO_DIALOGO)
            total_texto = ft.Text(size=24, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)

            def cambiar_cantidad(med_id, delta):
                def handler(e):
                    item = carrito.get(med_id)
                    if item is None:
                        return
                    nueva = item["cantidad"] + delta
                    if nueva < 1:
                        del carrito[med_id]
                        mensaje.value = ""
                    elif nueva > item["stock"]:
                        mensaje.value = f"Stock máximo: {item['stock']} unidades"
                    else:
                        item["cantidad"] = nueva
                        mensaje.value = ""
                    construir()
                return handler

            def quitar(med_id):
                def handler(e):
                    carrito.pop(med_id, None)
                    mensaje.value = ""
                    construir()
                return handler

            def vaciar(e):
                carrito.clear()
                mensaje.value = ""
                construir()

            def fila_producto(med_id, item):
                subtotal = item["precio"] * item["cantidad"]
                return ft.Container(
                    padding=13,
                    bgcolor="#F4F8F7",
                    border=ft.Border.all(1, "#E5EFED"),
                    border_radius=16,
                    content=ft.Row(
                        [
                            ft.Container(
                                content=ft.Icon(ft.Icons.MEDICATION_OUTLINED, color=TEAL, size=22),
                                width=42,
                                height=42,
                                bgcolor="#E1EFEC",
                                border_radius=13,
                                alignment=ft.Alignment(0, 0),
                            ),
                            ft.Column(
                                [
                                    ft.Text(item["nombre"], size=13, weight=ft.FontWeight.BOLD, color=TEXTO, max_lines=2),
                                    ft.Text(f"{formato_precio(item['precio'])} c/u", size=11, color=TEXTO_SUAVE),
                                    ft.Row(
                                        [
                                            ft.IconButton(icon=ft.Icons.REMOVE_CIRCLE_OUTLINE, icon_color=TEAL, icon_size=20, on_click=cambiar_cantidad(med_id, -1)),
                                            ft.Text(str(item["cantidad"]), size=14, weight=ft.FontWeight.BOLD, color=TEXTO),
                                            ft.IconButton(icon=ft.Icons.ADD_CIRCLE_OUTLINE, icon_color=TEAL, icon_size=20, on_click=cambiar_cantidad(med_id, 1)),
                                        ],
                                        spacing=0,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                            ft.Column(
                                [
                                    ft.Text(formato_precio(subtotal), size=13, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO),
                                    ft.IconButton(icon=ft.Icons.DELETE_OUTLINE_ROUNDED, icon_color=ROJO, icon_size=19, tooltip="Quitar producto", on_click=quitar(med_id)),
                                ],
                                horizontal_alignment=ft.CrossAxisAlignment.END,
                                spacing=2,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )

            def construir():
                lista.controls.clear()
                if not carrito:
                    lista.controls.append(
                        ft.Container(
                            padding=25,
                            content=ft.Column(
                                [
                                    ft.Icon(ft.Icons.SHOPPING_CART_OUTLINED, size=42, color="#9ABAB5"),
                                    ft.Text("Tu carrito está vacío", color=TEXTO, weight=ft.FontWeight.BOLD, size=15),
                                    ft.Text("Agregá medicamentos del catálogo para comenzar.", color=TEXTO_SUAVE, size=12, text_align=ft.TextAlign.CENTER),
                                ],
                                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                spacing=8,
                            ),
                        )
                    )
                else:
                    for med_id, item in carrito.items():
                        lista.controls.append(fila_producto(med_id, item))

                total = sum(it["precio"] * it["cantidad"] for it in carrito.values())
                total_texto.value = formato_precio(total)
                boton_confirmar.disabled = not carrito
                boton_vaciar.disabled = not carrito
                actualizar_contador_carrito()
                page.update()

            def finalizar(e):
                if not carrito:
                    return

                items = [(med_id, it["cantidad"]) for med_id, it in carrito.items()]
                detalle = [(it["nombre"], it["cantidad"], it["precio"]) for it in carrito.values()]
                resumen = "\n".join(f"{it['cantidad']} x {it['nombre']}" for it in carrito.values())

                ok, resultado = comprar_carrito(items, usuario)
                if not ok:
                    mensaje.value = resultado
                    refrescar()
                    page.update()
                    return

                numero, ruta_pdf = crear_comprobante(usuario, detalle, resultado)

                async def guardar_como(ev):
                    await file_picker.save_file(
                        dialog_title="Guardar comprobante de compra",
                        file_name=f"comprobante_{numero}.pdf",
                        file_type=ft.FilePickerFileType.CUSTOM,
                        allowed_extensions=["pdf"],
                        src_bytes=ruta_pdf.read_bytes(),
                    )

                carrito.clear()
                dialogo.title = ft.Text("¡Compra realizada!", weight=ft.FontWeight.BOLD, color=VERDE)
                dialogo.content = ft.Column(
                    [
                        ft.Container(
                            content=ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, color=VERDE, size=48),
                            alignment=ft.Alignment(0, 0),
                        ),
                        ft.Text("Tu compra se procesó correctamente.", color=TEXTO_SUAVE, size=13),
                        ft.Text(resumen, color=TEXTO, size=13),
                        ft.Container(
                            padding=15,
                            bgcolor="#E7F3F1",
                            border_radius=14,
                            content=ft.Column(
                                [
                                    ft.Text("TOTAL PAGADO", size=10, color=TEXTO_SUAVE, weight=ft.FontWeight.BOLD),
                                    ft.Text(formato_precio(resultado), size=25, color=TEAL_OSCURO, weight=ft.FontWeight.BOLD),
                                ],
                                spacing=3,
                            ),
                        ),
                        ft.Text(f"Comprobante N° {numero}", size=11, color=TEXTO_SUAVE),
                    ],
                    tight=True,
                    spacing=10,
                    width=ANCHO_DIALOGO,
                )
                dialogo.actions = [
                    ft.TextButton("Guardar comprobante PDF", icon=ft.Icons.PICTURE_AS_PDF, on_click=guardar_como, style=ft.ButtonStyle(color=TEAL)),
                    ft.TextButton("Cerrar", on_click=lambda e: page.pop_dialog(), style=ft.ButtonStyle(color=TEAL)),
                ]
                actualizar_contador_carrito()
                refrescar()
                page.update()

            boton_confirmar = boton("Confirmar compra", finalizar, color=VERDE, icono=ft.Icons.CHECK_CIRCLE_OUTLINE)
            boton_vaciar = ft.TextButton("Vaciar carrito", on_click=vaciar, style=ft.ButtonStyle(color=ROJO))

            dialogo = ft.AlertDialog(
                modal=True,
                scrollable=True,
                bgcolor=BLANCO,
                shape=ft.RoundedRectangleBorder(radius=22),
                title=ft.Row(
                    [
                        ft.Icon(ft.Icons.SHOPPING_CART_ROUNDED, color=TEAL, size=23),
                        ft.Text("Mi carrito", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO, size=19),
                    ],
                    spacing=9,
                ),
                content=ft.Column(
                    [
                        lista,
                        ft.Divider(color="#E5EFED"),
                        ft.Row(
                            [
                                ft.Text("Total de la compra", size=13, color=TEXTO_SUAVE, expand=True),
                                total_texto,
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        mensaje,
                    ],
                    tight=True,
                    spacing=12,
                    width=ANCHO_DIALOGO,
                ),
                actions=[
                    boton_vaciar,
                    ft.TextButton("Seguir comprando", on_click=lambda e: page.pop_dialog(), style=ft.ButtonStyle(color=TEAL)),
                    boton_confirmar,
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            page.show_dialog(dialogo)
            construir()

        def seleccionar_categoria(cat):
            def handler(e):
                estado["categoria"] = cat
                refrescar()
            return handler

        def chip(cat):
            activo = cat == estado["categoria"]
            return ft.Container(
                content=ft.Text(
                    cat,
                    size=12,
                    weight=ft.FontWeight.W_600,
                    color=BLANCO if activo else TEAL_OSCURO,
                ),
                padding=ft.Padding.symmetric(horizontal=15, vertical=9),
                border_radius=22,
                bgcolor=TEAL if activo else BLANCO,
                border=None if activo else ft.Border.all(1, "#DCE9E7"),
                on_click=seleccionar_categoria(cat),
                ink=True,
            )

        def refrescar():
            medicamentos = obtener_medicamentos(
                (buscador.value or "").strip(), estado["categoria"]
            )
            grilla.controls = [tarjeta(m) for m in medicamentos]
            contador.value = f"{len(medicamentos)} medicamentos encontrados"
            if not medicamentos:
                grilla.controls = [
                    ft.Container(
                        padding=30,
                        content=ft.Column(
                            [
                                ft.Icon(ft.Icons.SEARCH_OFF_ROUNDED, size=42, color="#9ABAB5"),
                                ft.Text("No encontramos medicamentos", color=TEXTO, weight=ft.FontWeight.BOLD),
                                ft.Text("Probá con otro nombre o categoría.", color=TEXTO_SUAVE, size=12),
                            ],
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=8,
                        ),
                    )
                ]
            filtros.controls = [chip(cat) for cat in categorias]
            actualizar_contador_carrito()
            page.update()

        def cerrar_sesion(e=None):
            carrito.clear()
            mostrar_login()

        encabezado = ft.Container(
            padding=ft.Padding.symmetric(horizontal=22, vertical=17),
            bgcolor=TEAL_OSCURO,
            border_radius=22,
            width=ANCHO,
            content=ft.Row(
                [
                    ft.Container(
                        content=ft.Icon(ft.Icons.LOCAL_PHARMACY_ROUNDED, color=TEAL_OSCURO, size=27),
                        width=49,
                        height=49,
                        bgcolor="#D5EBE8",
                        border_radius=16,
                        alignment=ft.Alignment(0, 0),
                    ),
                    ft.Column(
                        [
                            ft.Text("FarmaPlus", size=21, weight=ft.FontWeight.BOLD, color=BLANCO),
                            ft.Text(f"Hola, {usuario} · Tu farmacia de confianza", size=11, color="#CDE8E5"),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Icon(ft.Icons.SHOPPING_BAG_OUTLINED, color=BLANCO, size=19),
                                globito_carrito,
                            ],
                            spacing=5,
                        ),
                        padding=8,
                        border_radius=13,
                        on_click=abrir_carrito,
                        ink=True,
                        tooltip="Abrir carrito",
                    ),
                    ft.IconButton(
                        icon=ft.Icons.LOGOUT_ROUNDED,
                        icon_color="#D7ECE9",
                        tooltip="Cerrar sesión",
                        on_click=cerrar_sesion,
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
            ),
        )

        bienvenida = ft.Container(
            width=ANCHO,
            padding=ft.Padding.symmetric(horizontal=22, vertical=20),
            border_radius=20,
            bgcolor="#DCEFEB",
            content=ft.Row(
                [
                    ft.Column(
                        [
                            ft.Text("Cuidarte es nuestra prioridad", size=19, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO),
                            ft.Text("Encontrá tus productos de salud de forma rápida y sencilla.", size=12, color=TEXTO_SUAVE),
                        ],
                        spacing=5,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.FAVORITE_ROUNDED, color=TEAL, size=38),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        titulo_catalogo = ft.Row(
            [
                ft.Column(
                    [
                        ft.Text("Catálogo de medicamentos", size=20, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO),
                        ft.Text("Explorá, elegí y agregá al carrito", size=11, color=TEXTO_SUAVE),
                    ],
                    spacing=2,
                    expand=True,
                ),
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.SHOPPING_CART_CHECKOUT_ROUNDED, color=TEAL, size=17),
                            ft.Text("Ver carrito", color=TEAL_OSCURO, size=11, weight=ft.FontWeight.BOLD),
                        ],
                        spacing=5,
                    ),
                    padding=ft.Padding.symmetric(horizontal=11, vertical=9),
                    bgcolor="#E4F1EF",
                    border_radius=13,
                    on_click=abrir_carrito,
                    ink=True,
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        page.add(
            ft.Container(
                width=ANCHO,
                content=ft.Column(
                    [
                        encabezado,
                        bienvenida,
                        titulo_catalogo,
                        buscador,
                        ft.Text("CATEGORÍAS", size=10, weight=ft.FontWeight.BOLD, color=TEXTO_SUAVE),
                        filtros,
                        ft.Row(
                            [
                                ft.Icon(ft.Icons.INVENTORY_2_OUTLINED, size=15, color=TEAL),
                                contador,
                            ],
                            spacing=6,
                        ),
                        ft.Container(content=grilla, width=ANCHO, height=ANCHO * 0.78),
                        ft.Container(
                            padding=12,
                            content=ft.Text(
                                "Los medicamentos deben utilizarse siguiendo las indicaciones de un profesional de la salud.",
                                size=10,
                                color=TEXTO_SUAVE,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ),
                    ],
                    spacing=15,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            )
        )
        refrescar()

    # Login
    def mostrar_login(e=None):
        page.clean()
        page.scroll = ft.ScrollMode.AUTO
        page.vertical_alignment = ft.MainAxisAlignment.CENTER

        usuario = campo("Usuario", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.PERSON_OUTLINE, color="black")
        clave = campo(
            "Clave", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.LOCK_OUTLINE,
            password=True, can_reveal_password=True, color="black")

        mensaje = ft.Text(size=13, text_align=ft.TextAlign.CENTER)

        def login(e):
            if not usuario.value or not clave.value:
                mensaje.value = "Campos incompletos, por favor completa los campos"
                mensaje.color = ROJO
                page.update()
            elif validar_usuario(usuario.value.strip(), clave.value):
                pantalla_home(usuario.value.strip())
            else:
                mensaje.value = "Credenciales incorrectas"
                mensaje.color = ROJO
                page.update()

        page.add(
            tarjeta_contenedor(
                ft.Column(
                    [
                        logo(),
                        ft.Text(
                            "Bienvenido/a",
                            weight=ft.FontWeight.BOLD,
                            color=TEAL_OSCURO,
                            size=26,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Text(
                            "Iniciá sesión para ver nuestros productos",
                            size=15,
                            color=TEXTO_SUAVE,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        usuario,
                        clave,
                        boton("Ingresar", login, ancho=ANCHO_CAMPO),
                        mensaje,
                        ft.TextButton(
                            "¿Olvidaste tu usuario o contraseña?",
                            on_click=mostrar_recuperar,
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                        ft.TextButton(
                            "¿No tenés cuenta? Registrate",
                            on_click=mostrar_registro,
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=14,
                ),
                ancho=ANCHO_CARD,
            )
        )

    # Recuperar usuario / contraseña (paso 1: pedir el correo)
    def mostrar_recuperar(e=None):
        page.clean()
        page.scroll = ft.ScrollMode.AUTO
        page.vertical_alignment = ft.MainAxisAlignment.CENTER

        correo = campo(
            "Correo electrónico", ancho=ANCHO_CAMPO,
            prefix_icon=ft.Icons.EMAIL_OUTLINED, color="black",
        )
        mensaje = ft.Text(size=13, text_align=ft.TextAlign.CENTER)
        boton_enviar = boton("Enviar código", None, ancho=ANCHO_CAMPO, icono=ft.Icons.SEND_ROUNDED)

        def enviar(e):
            email = (correo.value or "").strip().lower()
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                mensaje.value = "Ingresá un correo electrónico válido."
                mensaje.color = ROJO
                page.update()
                return

            boton_enviar.disabled = True
            mensaje.value = "Enviando..."
            mensaje.color = TEXTO_SUAVE
            page.update()

            estado_codigo, usuario_encontrado, codigo = crear_codigo_recuperacion(email)

            if estado_codigo == "espera":
                boton_enviar.disabled = False
                mensaje.value = f"Esperá {SEGUNDOS_ENTRE_ENVIOS} segundos antes de pedir otro código."
                mensaje.color = ROJO
                page.update()
                return

            if estado_codigo == "ok":
                cuerpo = (
                    "Hola,\n\n"
                    "Recibimos un pedido para recuperar tu cuenta de FarmaPlus.\n\n"
                    f"Tu nombre de usuario es: {usuario_encontrado}\n"
                    f"Tu código para crear una clave nueva es: {codigo}\n\n"
                    f"El código vence en {MINUTOS_VALIDEZ_CODIGO} minutos.\n"
                    "Si no lo pediste vos, ignorá este mensaje: tu clave actual sigue siendo la misma.\n\n"
                    "FarmaPlus"
                )
                enviado, motivo = enviar_correo(email, "Recuperá tu cuenta de FarmaPlus", cuerpo)
                if not enviado:
                    borrar_codigo_recuperacion(email)
                    boton_enviar.disabled = False
                    mensaje.value = motivo
                    mensaje.color = ROJO
                    page.update()
                    return

            # Mismo mensaje exista o no el correo, para no revelar qué correos están registrados
            mostrar_restablecer(
                email,
                "Si el correo está registrado, te enviamos tu usuario y un código. "
                "Revisá también la carpeta de spam.",
            )

        boton_enviar.on_click = enviar

        page.add(
            tarjeta_contenedor(
                ft.Column(
                    [
                        logo(),
                        ft.Text(
                            "Recuperar cuenta",
                            weight=ft.FontWeight.BOLD,
                            color=TEAL_OSCURO,
                            size=26,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Text(
                            "Ingresá el correo con el que te registraste. Te enviamos tu "
                            "usuario y un código para crear una clave nueva.",
                            size=13,
                            color=TEXTO_SUAVE,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        correo,
                        boton_enviar,
                        mensaje,
                        ft.TextButton(
                            "Ya tengo un código",
                            on_click=lambda ev: mostrar_restablecer((correo.value or "").strip().lower()),
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                        ft.TextButton(
                            "← Volver al inicio de sesión",
                            on_click=mostrar_login,
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=14,
                ),
                ancho=ANCHO_CARD,
            )
        )

    # Recuperar contraseña (paso 2: código + clave nueva)
    def mostrar_restablecer(email_inicial: str = "", aviso_inicial: str = ""):
        page.clean()
        page.scroll = ft.ScrollMode.AUTO
        page.vertical_alignment = ft.MainAxisAlignment.CENTER

        correo = campo(
            "Correo electrónico", ancho=ANCHO_CAMPO,
            prefix_icon=ft.Icons.EMAIL_OUTLINED, color="black", value=email_inicial,
        )
        codigo = campo(
            "Código de 6 dígitos", ancho=ANCHO_CAMPO,
            prefix_icon=ft.Icons.PIN_OUTLINED, color="black", max_length=6,
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        nueva_clave = campo(
            "Nueva clave", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.LOCK_OUTLINE,
            password=True, can_reveal_password=True, color="black")
        confirmar_clave = campo(
            "Repetí tu clave", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.LOCK_OUTLINE,
            password=True, can_reveal_password=True, color="black")
        mensaje = ft.Text(
            aviso_inicial, size=13, text_align=ft.TextAlign.CENTER,
            color=VERDE if aviso_inicial else None, width=ANCHO_CAMPO,
        )

        def cambiar(e):
            email = (correo.value or "").strip().lower()
            cod = (codigo.value or "").strip()
            clave = nueva_clave.value or ""
            confirmacion = confirmar_clave.value or ""

            if not all([email, cod, clave, confirmacion]):
                mensaje.value = "Completá todos los campos."
                mensaje.color = ROJO
            elif not re.fullmatch(r"\d{6}", cod):
                mensaje.value = "El código tiene 6 dígitos."
                mensaje.color = ROJO
            elif len(clave) < 6:
                mensaje.value = "La clave debe tener al menos 6 caracteres."
                mensaje.color = ROJO
            elif clave != confirmacion:
                mensaje.value = "Las claves no coinciden."
                mensaje.color = ROJO
            else:
                ok, motivo = restablecer_clave(email, cod, clave)
                if ok:
                    mostrar_login()
                    page.show_dialog(
                        ft.SnackBar(
                            content=ft.Text("¡Clave actualizada! Ya podés iniciar sesión.", color=BLANCO),
                            bgcolor=VERDE,
                            duration=3500,
                        )
                    )
                    return
                mensaje.value = motivo
                mensaje.color = ROJO

            page.update()

        page.add(
            tarjeta_contenedor(
                ft.Column(
                    [
                        logo(),
                        ft.Text(
                            "Crear clave nueva",
                            weight=ft.FontWeight.BOLD,
                            color=TEAL_OSCURO,
                            size=26,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Text(
                            "Ingresá el código que te llegó por correo y elegí tu clave nueva.",
                            size=13,
                            color=TEXTO_SUAVE,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        correo,
                        codigo,
                        nueva_clave,
                        confirmar_clave,
                        boton("Cambiar clave", cambiar, color=VERDE, ancho=ANCHO_CAMPO),
                        mensaje,
                        ft.TextButton(
                            "Pedir un código nuevo",
                            on_click=mostrar_recuperar,
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                        ft.TextButton(
                            "← Volver al inicio de sesión",
                            on_click=mostrar_login,
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=12,
                ),
                ancho=ANCHO_CARD,
            )
        )

    # registro
    def mostrar_registro(e=None):
        page.clean()
        page.scroll = ft.ScrollMode.AUTO
        page.vertical_alignment = ft.MainAxisAlignment.CENTER

        nombre_completo = campo("Nombre y apellido", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.BADGE_OUTLINED, color="black")
        nuevo_usuario = campo("Nombre de usuario", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.PERSON_OUTLINE, color="black")
        email = campo("Correo electrónico (Gmail)", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.EMAIL_OUTLINED, color="black")
        telefono = campo("Número de teléfono", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.PHONE_OUTLINED, color="black", hint_text="Ej.: +54 9 11 1234-5678")
        nueva_clave = campo(
            "Nueva clave", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.LOCK_OUTLINE,
            password=True, can_reveal_password=True, color="black")
        confirmar_clave = campo(
            "Repetí tu clave", ancho=ANCHO_CAMPO, prefix_icon=ft.Icons.LOCK_OUTLINE,
            password=True, can_reveal_password=True, color="black"
        )
        mensaje = ft.Text(size=13, text_align=ft.TextAlign.CENTER)

        def registrar(e):
            nombre = (nombre_completo.value or "").strip()
            usuario = (nuevo_usuario.value or "").strip()
            correo = (email.value or "").strip().lower()
            numero = (telefono.value or "").strip()
            clave = nueva_clave.value or ""
            confirmacion = confirmar_clave.value or ""

            if not all([nombre, usuario, correo, numero, clave, confirmacion]):
                mensaje.value = "Completá todos los campos para crear tu cuenta."
                mensaje.color = ROJO
            elif not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo):
                mensaje.value = "Ingresá un correo electrónico válido."
                mensaje.color = ROJO
            elif not re.fullmatch(r"[+0-9()\s.-]{8,20}", numero) or sum(c.isdigit() for c in numero) < 8:
                mensaje.value = "Ingresá un número de teléfono válido (mínimo 8 dígitos)."
                mensaje.color = ROJO
            elif len(clave) < 6:
                mensaje.value = "La clave debe tener al menos 6 caracteres."
                mensaje.color = ROJO
            elif clave != confirmacion:
                mensaje.value = "Las claves no coinciden."
                mensaje.color = ROJO
            elif agregar_usuario(usuario, clave, nombre, correo, numero):
                mensaje.value = "¡Cuenta creada! Ya podés iniciar sesión."
                mensaje.color = VERDE
                for control in (nombre_completo, nuevo_usuario, email, telefono, nueva_clave, confirmar_clave):
                    control.value = ""
            else:
                mensaje.value = "Ese usuario o correo ya está registrado."
                mensaje.color = ROJO

            page.update()

        page.add(
            tarjeta_contenedor(
                ft.Column(
                    [
                        logo(),
                        ft.Text(
                            "Crear cuenta",
                            weight=ft.FontWeight.BOLD,
                            color=TEAL_OSCURO,
                            size=28,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Text(
                            "Completá tus datos para registrarte",
                            size=14,
                            color=TEXTO_SUAVE,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        nombre_completo,
                        nuevo_usuario,
                        email,
                        telefono,
                        nueva_clave,
                        confirmar_clave,
                        boton("Registrar usuario", registrar, color=VERDE, ancho=ANCHO_CAMPO),
                        mensaje,
                        ft.Text(
                            "No solicitamos DNI ni datos de documentos.",
                            size=11,
                            color=TEXTO_SUAVE,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.TextButton(
                            "← Volver al inicio de sesión",
                            on_click=mostrar_login,
                            style=ft.ButtonStyle(color=TEAL),
                        ),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=12,
                ),
                ancho=ANCHO_CARD,
            )
        )

    mostrar_login()


crear_tablas()

ft.run(main, view=ft.AppView.WEB_BROWSER)