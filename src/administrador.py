import flet as ft
import sqlite3
import hmac
import re
import sys
import os
import unicodedata
from pathlib import Path


BASE = Path(__file__).resolve().parent / "admin.db"
# Debe apuntar al mismo usuarios.db que utiliza la aplicación de clientes.
DB_USUARIOS = Path(os.getenv("FARMAPLUS_DB_USUARIOS", str(Path(__file__).resolve().parent / "usuarios.db")))
CLAVE_UNICA = "medicina2026"

# Categorías disponibles al cargar medicamentos
CATEGORIAS = [
    "Analgésicos",
    "Antibióticos",
    "Antiinflamatorios",
    "Antialérgicos",
    "Vitaminas",
    "Otros",
]

# Palabras clave para clasificar automáticamente (el nombre del medicamento
# debe EMPEZAR con alguna de estas palabras). Agregá o cambiá las que quieras.
REGLAS = {
    "Antiinflamatorios": [
        "ibuprofeno", "ibupirac", "actron", "diclofenac", "voltaren",
        "naproxeno", "meloxicam", "nimesulida", "ketoprofeno", "piroxicam",
    ],
    "Analgésicos": [
        "paracetamol", "tafirol", "panadol", "dipirona", "novalgina",
        "tramadol", "ketorolac", "aspirina", "acido acetilsalicilico",
    ],
    "Antibióticos": [
        "amoxicilina", "azitromicina", "ciprofloxacina", "cefalexina",
        "claritromicina", "penicilina", "doxiciclina", "metronidazol",
        "ampicilina", "levofloxacina", "cefuroxima", "trimetoprima",
    ],
    "Antialérgicos": [
        "loratadina", "cetirizina", "desloratadina", "fexofenadina",
        "clorfeniramina", "difenhidramina", "ebastina", "bilastina",
    ],
    "Vitaminas": [
        "vitamina", "complejo b", "acido folico", "hierro", "calcio",
        "omega", "magnesio", "zinc", "multivitaminico", "redoxon",
    ],
}


def conectar():
    conn = sqlite3.connect(BASE)
    return conn, conn.cursor()


def crear_tablas():
    conn, cursor = conectar()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS medicos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT UNIQUE NOT NULL
        )
    """)

    cursor.execute("""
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
    columnas = [c[1] for c in cursor.execute("PRAGMA table_info(medicamentos)")]
    if "categoria" not in columnas:
        cursor.execute("ALTER TABLE medicamentos ADD COLUMN categoria TEXT DEFAULT 'Otros'")
    conn.commit()
    conn.close()


def validar_login(nombre, clave):
    if not hmac.compare_digest(clave.encode(), CLAVE_UNICA.encode()):
        return None
    conn, cursor = conectar()
    cursor.execute("INSERT OR IGNORE INTO medicos (nombre) VALUES (?)", (nombre,))
    conn.commit()
    conn.close()
    return nombre


def agregar_medicamento(medicamento, codigo_barra, laboratorio, stock, precio, categoria="Otros"):
    conn, cursor = conectar()
    try:
        cursor.execute(
            """
            INSERT INTO medicamentos (medicamento, codigo_barra, laboratorio, categoria, stock, precio)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (medicamento, codigo_barra or None, laboratorio or None, categoria, stock, precio),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def obtener_medicamentos():
    conn, cursor = conectar()
    cursor.execute("""
        SELECT id, medicamento, codigo_barra, laboratorio, stock, precio, categoria
        FROM medicamentos
        ORDER BY medicamento
    """)
    filas = cursor.fetchall()
    conn.close()
    return filas


def obtener_usuarios():
    """Lee las cuentas creadas por la app de clientes; nunca devuelve contraseñas.
    Devuelve: (id, usuario, nombre_completo, email, telefono, fecha_registro)."""
    if not DB_USUARIOS.exists():
        return []
    conn = sqlite3.connect(DB_USUARIOS)
    try:
        # Compatible con bases viejas que todavía no tienen las columnas nuevas
        existentes = {c[1] for c in conn.execute("PRAGMA table_info(registros)")}
        if not existentes:
            return []

        def col(nombre):
            return nombre if nombre in existentes else "NULL"

        return conn.execute(
            f"SELECT id, Usuario, {col('nombre_completo')}, {col('email')}, "
            f"{col('telefono')}, {col('fecha_registro')} "
            "FROM registros ORDER BY id DESC"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def actualizar_stock(medicamento_id, cantidad):
    if cantidad < 0:
        return False
    conn, cursor = conectar()
    cursor.execute(
        "UPDATE medicamentos SET stock = ? WHERE id = ?",
        (cantidad, medicamento_id),
    )
    conn.commit()
    ok = cursor.rowcount > 0
    conn.close()
    return ok


# Categorías: cambiar una a mano o clasificar automáticamente

def cambiar_categoria(medicamento_id, categoria):
    conn, cursor = conectar()
    cursor.execute(
        "UPDATE medicamentos SET categoria = ? WHERE id = ?",
        (categoria, medicamento_id),
    )
    conn.commit()
    ok = cursor.rowcount > 0
    conn.close()
    return ok


def _normalizar(texto):
    """'Ibuprofeno 400 mg' -> 'ibuprofeno 400 mg' (minúsculas y sin tildes)."""
    texto = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in texto if unicodedata.category(c) != "Mn").lower().strip()


def categoria_sugerida(nombre):
    """Devuelve la categoría que corresponde según el nombre, o None."""
    n = _normalizar(nombre)
    for categoria, palabras in REGLAS.items():
        for p in palabras:
            if re.match(rf"{re.escape(p)}\b", n) or re.match(rf"{re.escape(p)}", n):
                return categoria
    return None


def clasificar_automatico(solo_sin_categoria=True):
    """Asigna categoría a los medicamentos según su nombre.
    Por defecto solo toca los que están en 'Otros' (o sin categoría).
    Devuelve la lista de (nombre, categoría) que se movieron."""
    conn, cursor = conectar()
    filas = cursor.execute("SELECT id, medicamento, categoria FROM medicamentos").fetchall()
    movidos = []
    for id_, nombre, categoria in filas:
        if solo_sin_categoria and categoria not in (None, "", "Otros"):
            continue
        nueva = categoria_sugerida(nombre)
        if nueva and nueva != categoria:
            cursor.execute("UPDATE medicamentos SET categoria = ? WHERE id = ?", (nueva, id_))
            movidos.append((nombre, nueva))
    conn.commit()
    conn.close()
    return movidos



# Gestión de medicamentos desde la terminal
# Para usarla:  python admin.py terminal

def pedir_numero(texto, tipo=int, minimo=0):
    while True:
        valor = input(texto).strip().replace(",", ".")
        try:
            n = tipo(valor)
        except ValueError:
            print("  ✗ Ingresá un número válido.")
            continue
        if n < minimo:
            print(f"  ✗ Debe ser {minimo} o más.")
            continue
        return n


def elegir_categoria():
    print("Categoría:")
    for i, cat in enumerate(CATEGORIAS, 1):
        print(f"  {i}. {cat}")
    while True:
        op = input("Elegí un número: ").strip()
        if op.isdigit() and 1 <= int(op) <= len(CATEGORIAS):
            return CATEGORIAS[int(op) - 1]
        print("  ✗ Opción inválida.")


def terminal_agregar():
    print("\n--- Agregar medicamento (Enter vacío en el nombre para cancelar) ---")
    nombre = input("Nombre: ").strip()
    if not nombre:
        return
    codigo = input("Código de barra (opcional): ").strip()
    laboratorio = input("Laboratorio (opcional): ").strip()
    categoria = elegir_categoria()
    stock = pedir_numero("Stock: ", int)
    precio = pedir_numero("Precio: ", float)
    if agregar_medicamento(nombre, codigo, laboratorio, stock, precio, categoria):
        print(f"✓ '{nombre}' agregado.")
    else:
        print("✗ Ya existe un medicamento con ese nombre o código de barra.")


def terminal_listar():
    conn, cursor = conectar()
    filas = cursor.execute(
        "SELECT id, medicamento, categoria, laboratorio, stock, precio, codigo_barra "
        "FROM medicamentos ORDER BY categoria, medicamento"
    ).fetchall()
    conn.close()
    if not filas:
        print("\nNo hay medicamentos cargados.")
        return filas
    print(f"\n{'ID':<4} {'Medicamento':<26} {'Categoría':<18} {'Laboratorio':<16} {'Stock':>6} {'Precio':>10}  Código")
    print("-" * 100)
    for id_, nom, cat, lab, stock, precio, cod in filas:
        print(f"{id_:<4} {nom[:25]:<26} {(cat or 'Otros'):<18} {(lab or '-')[:15]:<16} {stock:>6} {precio:>10.2f}  {cod or '-'}")
    return filas


def terminal_actualizar(campo, etiqueta, tipo):
    if not terminal_listar():
        return
    id_ = pedir_numero("\nID del medicamento (0 para cancelar): ", int)
    if id_ == 0:
        return
    nuevo = pedir_numero(f"Nuevo {etiqueta}: ", tipo)
    conn, cursor = conectar()
    cursor.execute(f"UPDATE medicamentos SET {campo} = ? WHERE id = ?", (nuevo, id_))
    conn.commit()
    ok = cursor.rowcount
    conn.close()
    print("✓ Actualizado." if ok else "✗ No existe ese ID.")


def terminal_cambiar_categoria():
    if not terminal_listar():
        return
    id_ = pedir_numero("\nID del medicamento (0 para cancelar): ", int)
    if id_ == 0:
        return
    cat = elegir_categoria()
    print("✓ Actualizado." if cambiar_categoria(id_, cat) else "✗ No existe ese ID.")


def terminal_clasificar_auto():
    movidos = clasificar_automatico()
    if not movidos:
        print("\nNo había medicamentos para clasificar.")
        return
    print(f"\n✓ Se clasificaron {len(movidos)} medicamento(s):")
    for nombre, cat in movidos:
        print(f"  {nombre} → {cat}")


def terminal_eliminar():
    if not terminal_listar():
        return
    id_ = pedir_numero("\nID a eliminar (0 para cancelar): ", int)
    if id_ == 0:
        return
    if input("¿Seguro? (s/n): ").strip().lower() != "s":
        print("Cancelado.")
        return
    conn, cursor = conectar()
    cursor.execute("DELETE FROM medicamentos WHERE id = ?", (id_,))
    conn.commit()
    ok = cursor.rowcount
    conn.close()
    print("✓ Eliminado." if ok else "✗ No existe ese ID.")


def menu_terminal():
    while True:
        print("\n=== Medicamentos (terminal) ===")
        print("1. Agregar medicamento")
        print("2. Ver todos")
        print("3. Cambiar stock")
        print("4. Cambiar precio")
        print("5. Cambiar categoría")
        print("6. Eliminar medicamento")
        print("7. Clasificar automáticamente por nombre")
        print("0. Salir")
        op = input("Opción: ").strip()
        if op == "1":
            terminal_agregar()
        elif op == "2":
            terminal_listar()
        elif op == "3":
            terminal_actualizar("stock", "stock", int)
        elif op == "4":
            terminal_actualizar("precio", "precio", float)
        elif op == "5":
            terminal_cambiar_categoria()
        elif op == "6":
            terminal_eliminar()
        elif op == "7":
            terminal_clasificar_auto()
        elif op == "0":
            break
        else:
            print("Opción inválida.")


crear_tablas()

# ---------- Colores (mismos que la app de clientes) ----------
FONDO = "#EEF5F4"
TEAL = "#0B5D63"
TEAL_OSCURO = "#083F44"
TEAL_SUAVE = "#D5EBE8"
TEXTO = "#1F2D33"
TEXTO_SUAVE = "#5F7279"
BLANCO = "#FFFFFF"
SOMBRA = "#16000000"
VERDE = "#2E9E6B"


# ---------- Componentes reutilizables ----------
def boton(texto, on_click, color=TEAL, icono=None, ancho=None):
    return ft.Button(
        texto,
        icon=icono,
        on_click=on_click,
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
        text_style=ft.TextStyle(color=TEXTO),
        **kwargs,
    )


def desplegable_categoria(valor, on_cambio, ancho=190, label=None):
    """Lista desplegable con las categorías (compatible con distintas versiones de Flet)."""
    Opcion = getattr(ft, "DropdownOption", None) or ft.dropdown.Option
    comunes = dict(
        value=valor or "Otros",
        options=[Opcion(c) for c in CATEGORIAS],
        width=ancho,
        label=label,
        filled=True,
        bgcolor=BLANCO,
        border_radius=12,
        border_color="transparent",
        focused_border_color=TEAL,
        text_style=ft.TextStyle(color=TEXTO, size=13),
    )
    try:
        return ft.Dropdown(on_select=on_cambio, **comunes)
    except TypeError:
        return ft.Dropdown(on_change=on_cambio, **comunes)


def tarjeta_contenedor(contenido, ancho=None, padding=32):
    return ft.Container(
        content=contenido,
        width=ancho,
        padding=padding,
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


def encabezado(titulo, subtitulo, on_salir=None, on_volver=None):
    acciones = []
    if on_volver:
        acciones.append(
            ft.IconButton(
                icon=ft.Icons.ARROW_BACK,
                icon_color=BLANCO,
                tooltip="Volver",
                on_click=on_volver,
            )
        )
    acciones.append(ft.Icon(ft.Icons.LOCAL_PHARMACY, color=BLANCO, size=34))
    acciones.append(
        ft.Column(
            [
                ft.Text(titulo, size=24, weight=ft.FontWeight.BOLD, color=BLANCO),
                ft.Text(subtitulo, size=14, color="#CDE8E5"),
            ],
            spacing=0,
            expand=True,
        )
    )
    if on_salir:
        acciones.append(
            ft.IconButton(
                icon=ft.Icons.LOGOUT,
                icon_color=BLANCO,
                tooltip="Cerrar sesión",
                on_click=on_salir,
            )
        )
    return ft.Container(
        padding=ft.Padding.symmetric(horizontal=24, vertical=18),
        bgcolor=TEAL,
        border_radius=24,
        width=900,
        content=ft.Row(
            acciones,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=14,
        ),
    )


def mosaico(icono, titulo, descripcion, on_click=None):
    return ft.Container(
        width=270,
        padding=24,
        bgcolor=BLANCO,
        border_radius=20,
        shadow=ft.BoxShadow(blur_radius=18, color=SOMBRA, offset=ft.Offset(0, 6)),
        on_click=on_click,
        ink=on_click is not None,
        content=ft.Column(
            [
                ft.Container(
                    content=ft.Icon(icono, color=TEAL, size=28),
                    width=56,
                    height=56,
                    bgcolor=TEAL_SUAVE,
                    border_radius=16,
                    alignment=ft.Alignment(0, 0),
                ),
                ft.Text(titulo, size=18, weight=ft.FontWeight.BOLD, color=TEXTO),
                ft.Text(descripcion, size=13, color=TEXTO_SUAVE),
            ],
            spacing=10,
        ),
    )


def main(page: ft.Page):
    page.title = "Sistema de gestión administrador de farmacia"
    page.window.width = 1000
    page.window.height = 720
    page.bgcolor = FONDO
    page.padding = 24
    page.theme_mode = ft.ThemeMode.LIGHT
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER

    def aviso(texto):
        page.show_dialog(
            ft.AlertDialog(
                bgcolor=BLANCO,
                shape=ft.RoundedRectangleBorder(radius=20),
                title=ft.Text("Aviso", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO),
                content=ft.Text(texto, color=TEXTO),
                actions=[
                    ft.TextButton(
                        "Cerrar",
                        on_click=lambda e: page.pop_dialog(),
                        style=ft.ButtonStyle(color=TEAL),
                    )
                ],
            )
        )

    def pantalla_login():
        page.clean()
        page.vertical_alignment = ft.MainAxisAlignment.CENTER

        nombre = campo("Nombre del médico", ancho=320, prefix_icon=ft.Icons.PERSON_OUTLINE)
        clave = campo(
            "Clave de seguridad", ancho=320, prefix_icon=ft.Icons.LOCK_OUTLINE,
            password=True, can_reveal_password=True,
        )

        def ingresar(e):
            if not nombre.value.strip() or not clave.value:
                aviso("debes completar todos los campos para ingresar al sistema")
                return

            medico = validar_login(nombre.value.strip(), clave.value)
            if medico is None:
                aviso("Clave de seguridad incorrecta")
                return
            pantalla_home(medico)

        page.add(
            tarjeta_contenedor(
                ft.Column(
                    [
                        logo(),
                        ft.Text(
                            "Bienvenido al sistema de gestion",
                            size=26,
                            weight=ft.FontWeight.BOLD,
                            color=TEAL_OSCURO,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Text(
                            "Sistema de gestión de medicamentos",
                            size=15,
                            color=TEXTO_SUAVE,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        nombre,
                        clave,
                        boton("Ingresar", ingresar, ancho=320),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=14,
                ),
                ancho=440,
            )
        )

    def pantalla_home(medico):
        page.clean()
        page.vertical_alignment = ft.MainAxisAlignment.START

        page.add(
            ft.Column(
                [
                    encabezado(
                        "Farmacia gestion",
                        f"Bienvenido/a, Dr. {medico}",
                        on_salir=lambda e: pantalla_login(),
                    ),
                    ft.Text(
                        "Sistema de gestion de farmacia",
                        size=22,
                        weight=ft.FontWeight.BOLD,
                        color=TEAL_OSCURO,
                    ),
                    ft.Row(
                        [
                            mosaico(
                                ft.Icons.MEDICATION,
                                "Medicamentos",
                                "Ver y cargar productos",
                                on_click=lambda e: pantalla_medicamentos(medico),
                            ),
                            mosaico(ft.Icons.SHOPPING_CART, "Ventas", "Registro de ventas"),
                            mosaico(
                                ft.Icons.INVENTORY,
                                "Inventario y stock",
                                "Consultar existencias y actualizar cantidades",
                                on_click=lambda e: pantalla_stock(medico),
                            ),
                            mosaico(
                                ft.Icons.GROUP,
                                "Usuarios registrados",
                                "Consultar las cuentas de clientes",
                                on_click=lambda e: pantalla_usuarios(medico),
                            ),
                        ],
                        wrap=True,
                        spacing=16,
                        run_spacing=16,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=20,
            )
        )

    def pantalla_usuarios(medico):
        page.clean()
        page.vertical_alignment = ft.MainAxisAlignment.START

        filas = obtener_usuarios()

        def titulo(texto):
            return ft.DataColumn(ft.Text(texto, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO))

        tabla = ft.DataTable(
            columns=[
                titulo("ID"),
                titulo("Nombre y apellido"),
                titulo("Usuario"),
                titulo("Correo electrónico"),
                titulo("Teléfono"),
                titulo("Fecha de registro"),
            ],
            rows=[
                ft.DataRow(cells=[
                    ft.DataCell(ft.Text(str(id_), color=TEXTO)),
                    ft.DataCell(ft.Text(nombre or "-", color=TEXTO)),
                    ft.DataCell(ft.Text(usuario, color=TEXTO)),
                    ft.DataCell(ft.Text(correo or "-", color=TEXTO)),
                    ft.DataCell(ft.Text(telefono or "-", color=TEXTO)),
                    ft.DataCell(ft.Text(fecha or "-", color=TEXTO)),
                ])
                for id_, usuario, nombre, correo, telefono, fecha in filas
            ],
        )

        contenido = [
            encabezado(
                "Usuarios registrados",
                "Cuentas creadas en la aplicación de clientes",
                on_volver=lambda e: pantalla_home(medico),
            ),
            tarjeta_contenedor(
                ft.Column(
                    [
                        ft.Text(
                            f"Total de usuarios: {len(filas)}",
                            size=20,
                            weight=ft.FontWeight.BOLD,
                            color=TEAL_OSCURO,
                        ),
                        ft.Text(
                            "Por privacidad, las contraseñas no se muestran (se guardan encriptadas).",
                            size=13,
                            color=TEXTO_SUAVE,
                        ),
                        ft.Row([tabla], scroll=ft.ScrollMode.AUTO),
                    ],
                    spacing=14,
                ),
                ancho=900,
            ),
        ]

        if not DB_USUARIOS.exists():
            contenido.append(
                ft.Text(
                    f"No se encontró la base de usuarios: {DB_USUARIOS}. "
                    "Copiá usuarios.db desde la aplicación de clientes o configurá "
                    "FARMAPLUS_DB_USUARIOS con su ubicación.",
                    color="#B45309",
                    size=13,
                )
            )
        elif not filas:
            contenido.append(
                ft.Text(
                    "La base de datos existe, pero no hay usuarios registrados "
                    "o no contiene la tabla 'registros'.",
                    color=TEXTO_SUAVE,
                )
            )

        page.add(
            ft.Column(
                contenido,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=20,
                expand=True,
                scroll=ft.ScrollMode.AUTO,
            )
        )

    def pantalla_stock(medico):
        page.clean()
        page.vertical_alignment = ft.MainAxisAlignment.START

        busqueda = campo("Buscar medicamento", ancho=320, prefix_icon=ft.Icons.SEARCH)
        resumen = ft.Row(wrap=True, spacing=12, run_spacing=12)
        tabla = ft.DataTable(
            columns=[
                ft.DataColumn(ft.Text("Medicamento", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)),
                ft.DataColumn(ft.Text("Categoría", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)),
                ft.DataColumn(ft.Text("Stock", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)),
                ft.DataColumn(ft.Text("Precio", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)),
                ft.DataColumn(ft.Text("Estado", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)),
                ft.DataColumn(ft.Text("Acción", weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)),
            ],
            rows=[],
        )

        def actualizar_cantidad(med_id, nombre_med, stock_actual):
            entrada = campo("Nueva cantidad", ancho=220, value=str(stock_actual), keyboard_type=ft.KeyboardType.NUMBER)

            def confirmar(e):
                try:
                    nueva = int(entrada.value)
                    if nueva < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    aviso("Ingresá una cantidad entera igual o mayor a cero.")
                    return
                if actualizar_stock(med_id, nueva):
                    page.pop_dialog()
                    refrescar()
                    aviso(f"Stock de {nombre_med} actualizado a {nueva}.")
                else:
                    aviso("No se pudo actualizar el stock.")

            page.show_dialog(
                ft.AlertDialog(
                    modal=True,
                    bgcolor=BLANCO,
                    title=ft.Text(f"Actualizar: {nombre_med}", color=TEAL_OSCURO),
                    content=entrada,
                    actions=[
                        ft.TextButton("Cancelar", on_click=lambda e: page.pop_dialog()),
                        ft.TextButton("Guardar", on_click=confirmar),
                    ],
                )
            )

        def refrescar(e=None):
            medicamentos = obtener_medicamentos()
            total = len(medicamentos)
            sin_stock = sum(1 for m in medicamentos if m[4] == 0)
            bajo_stock = sum(1 for m in medicamentos if 0 < m[4] <= 5)
            unidades = sum(max(0, m[4]) for m in medicamentos)

            def indicador(titulo, valor, icono):
                return ft.Container(
                    padding=16,
                    bgcolor=BLANCO,
                    border_radius=16,
                    content=ft.Row(
                        [
                            ft.Icon(icono, color=TEAL, size=26),
                            ft.Column(
                                [
                                    ft.Text(titulo, size=12, color=TEXTO_SUAVE),
                                    ft.Text(str(valor), size=21, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO),
                                ],
                                spacing=2,
                            ),
                        ],
                        spacing=12,
                    ),
                )

            resumen.controls = [
                indicador("Productos", total, ft.Icons.MEDICATION),
                indicador("Unidades disponibles", unidades, ft.Icons.INVENTORY_2),
                indicador("Stock bajo (1 a 5)", bajo_stock, ft.Icons.WARNING_AMBER),
                indicador("Sin stock", sin_stock, ft.Icons.REPORT),
            ]

            termino = (busqueda.value or "").strip().lower()
            filas = []
            for med_id, nombre_med, codigo, laboratorio, stk, precio, categoria_med in medicamentos:
                if termino and termino not in nombre_med.lower() and termino not in str(codigo or "").lower():
                    continue
                if stk == 0:
                    estado = ft.Text("Sin stock", color="#C62828", weight=ft.FontWeight.BOLD)
                elif stk <= 5:
                    estado = ft.Text("Stock bajo", color="#B26A00", weight=ft.FontWeight.BOLD)
                else:
                    estado = ft.Text("Disponible", color=VERDE, weight=ft.FontWeight.BOLD)

                filas.append(
                    ft.DataRow(
                        cells=[
                            ft.DataCell(ft.Text(nombre_med, color=TEXTO)),
                            ft.DataCell(ft.Text(categoria_med or "Otros", color=TEXTO)),
                            ft.DataCell(ft.Text(str(stk), color=TEXTO, weight=ft.FontWeight.BOLD)),
                            ft.DataCell(ft.Text(f"${precio:.2f}", color=TEXTO)),
                            ft.DataCell(estado),
                            ft.DataCell(
                                ft.TextButton(
                                    "Actualizar",
                                    on_click=lambda e, mid=med_id, n=nombre_med, s=stk: actualizar_cantidad(mid, n, s),
                                )
                            ),
                        ]
                    )
                )
            tabla.rows = filas
            page.update()

        busqueda.on_change = refrescar

        page.add(
            ft.Column(
                [
                    encabezado(
                        "Inventario y stock",
                        "Control de existencias de medicamentos",
                        on_volver=lambda e: pantalla_home(medico),
                    ),
                    resumen,
                    tarjeta_contenedor(
                        ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text("Inventario de productos", size=18, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO, expand=True),
                                        ft.IconButton(icon=ft.Icons.REFRESH, tooltip="Actualizar listado", on_click=refrescar),
                                    ],
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                busqueda,
                                ft.Row([tabla], scroll=ft.ScrollMode.AUTO),
                                ft.Text(
                                    "Se considera stock bajo cuando quedan 5 unidades o menos. Las ventas de la aplicación de clientes descuentan unidades de esta misma tabla únicamente si ambas aplicaciones comparten la misma base admin.db.",
                                    size=12,
                                    color=TEXTO_SUAVE,
                                ),
                            ],
                            spacing=14,
                        ),
                        ancho=900,
                        padding=24,
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=20,
                expand=True,
                scroll=ft.ScrollMode.AUTO,
            )
        )
        refrescar()

    def pantalla_medicamentos(medico):
        nombre = campo("Medicamento", ancho=200)
        codigo = campo("Código de barra", ancho=200)
        laboratorio = campo("Laboratorio", ancho=200)
        stock = campo("Stock", ancho=120)
        precio = campo("Precio", ancho=120)
        categoria = desplegable_categoria("Otros", lambda e: None, ancho=200, label="Categoría")

        def titulo_columna(texto):
            return ft.DataColumn(
                ft.Text(texto, weight=ft.FontWeight.BOLD, color=TEAL_OSCURO)
            )

        tabla = ft.DataTable(
            columns=[
                titulo_columna("Medicamento"),
                titulo_columna("Código"),
                titulo_columna("Laboratorio"),
                titulo_columna("Categoría"),
                titulo_columna("Stock"),
                titulo_columna("Precio"),
            ],
            rows=[],
        )

        def al_cambiar_categoria(med_id):
            def handler(e):
                cambiar_categoria(med_id, e.control.value)
            return handler

        def cargar():
            filas = []
            for m in obtener_medicamentos():
                med_id, nom, cod, lab, stk, prec, cat = m
                filas.append(
                    ft.DataRow(
                        cells=[
                            ft.DataCell(ft.Text(nom, color=TEXTO)),
                            ft.DataCell(ft.Text(cod or "", color=TEXTO)),
                            ft.DataCell(ft.Text(lab or "", color=TEXTO)),
                            ft.DataCell(
                                desplegable_categoria(cat, al_cambiar_categoria(med_id))
                            ),
                            ft.DataCell(ft.Text(str(stk), color=TEXTO)),
                            ft.DataCell(ft.Text(f"${prec:.2f}", color=TEXTO)),
                        ]
                    )
                )
            tabla.rows = filas

        def guardar(e):
            if not nombre.value.strip():
                aviso("El nombre del medicamento es obligatorio")
                return
            try:
                cantidad = int(stock.value)
                valor = float(precio.value.replace(",", "."))
            except ValueError:
                aviso("Stock y precio deben ser números")
                return

            # Si no se eligió categoría, se intenta deducir por el nombre
            elegida = categoria.value or "Otros"
            if elegida == "Otros":
                elegida = categoria_sugerida(nombre.value) or "Otros"

            ok = agregar_medicamento(
                nombre.value.strip(),
                codigo.value.strip(),
                laboratorio.value.strip(),
                cantidad,
                valor,
                elegida,
            )
            if not ok:
                aviso("Ya existe ese medicamento o ese código de barra")
                return

            for campo_ in (nombre, codigo, laboratorio, stock, precio):
                campo_.value = ""
            categoria.value = "Otros"
            cargar()
            page.update()

        def clasificar(e):
            movidos = clasificar_automatico()
            cargar()
            page.update()
            if movidos:
                detalle = "\n".join(f"• {n} → {c}" for n, c in movidos)
                aviso(f"Se clasificaron {len(movidos)} medicamento(s):\n\n{detalle}")
            else:
                aviso("No había medicamentos para clasificar.")

        cargar()
        page.clean()
        page.vertical_alignment = ft.MainAxisAlignment.START
        page.add(
            ft.Column(
                [
                    encabezado(
                        "Medicamentos",
                        "Cargá y consultá los productos",
                        on_volver=lambda e: pantalla_home(medico),
                    ),
                    tarjeta_contenedor(
                        ft.Column(
                            [
                                ft.Text(
                                    "Nuevo medicamento",
                                    size=18,
                                    weight=ft.FontWeight.BOLD,
                                    color=TEAL_OSCURO,
                                ),
                                ft.Row(
                                    [nombre, codigo, laboratorio, categoria, stock, precio],
                                    wrap=True,
                                    spacing=12,
                                    run_spacing=12,
                                ),
                                boton("Guardar", guardar, icono=ft.Icons.SAVE, color=VERDE),
                            ],
                            spacing=16,
                        ),
                        ancho=900,
                        padding=24,
                    ),
                    tarjeta_contenedor(
                        ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text(
                                            "Listado",
                                            size=18,
                                            weight=ft.FontWeight.BOLD,
                                            color=TEAL_OSCURO,
                                            expand=True,
                                        ),
                                        boton(
                                            "Clasificar automáticamente",
                                            clasificar,
                                            icono=ft.Icons.AUTO_FIX_HIGH,
                                        ),
                                    ],
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(
                                    "Cambiá la categoría de cada medicamento con su lista desplegable.",
                                    size=12,
                                    color=TEXTO_SUAVE,
                                ),
                                ft.Row([tabla], scroll=ft.ScrollMode.AUTO),
                            ],
                            spacing=12,
                        ),
                        ancho=900,
                        padding=24,
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=20,
                expand=True,
                scroll=ft.ScrollMode.AUTO,
            )
        )

    pantalla_login()


if len(sys.argv) > 1 and sys.argv[1] == "terminal":
    menu_terminal()

else:
    ft.run(main, view=ft.AppView.WEB_BROWSER)