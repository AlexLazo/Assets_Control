import re
import sqlite3

from app import lote, migraciones
from app.auth import error_password

from conftest import CLAVE


# ---------------------------------------------------------------- la lógica (pura)

def test_los_ejemplos_del_pedido():
    assert lote.sugerir_usuario("Carlos Rincan", set()) == "carlos.rincan"
    assert lote.sugerir_usuario("Carlos Antonio Rincan", set()) == "carlos.rincan"
    assert lote.sugerir_usuario("Juan Carlos Ramirez Sibrian", set()) == "juan.sibrian"      # primer nombre + último apellido


def test_usuario_sin_tildes_ni_simbolos_y_en_minusculas():
    assert lote.sugerir_usuario("María de los Ángeles Pérez", set()) == "maria.perez"
    assert lote.sugerir_usuario("JOSÉ PEÑA", set()) == "jose.pena"
    assert lote.sugerir_usuario("Ana-Lucía O'Brien", set()) == "analucia.obrien"
    assert lote.sugerir_usuario("Carlos", set()) == "carlos"                  # un solo nombre
    assert lote.sugerir_usuario("¿¿??", set()) == "usuario"


def test_si_el_usuario_ya_existe_se_agrega_un_numero():
    ocupados = {"carlos.rincan", "carlos.rincan2"}
    assert lote.sugerir_usuario("Carlos Rincan", ocupados) == "carlos.rincan3"
    assert ocupados == {"carlos.rincan", "carlos.rincan2"}                    # no modifica lo recibido


def test_usuario_nunca_pasa_de_30_caracteres_ni_con_sufijo():
    largo = "Maximiliano Alejandrocristobal Wolfeschlegelsteinhausenbergerdorff"
    u = lote.sugerir_usuario(largo, set())
    assert len(u) <= 30 and not u.endswith(".")
    u2 = lote.sugerir_usuario(largo, {u})
    assert len(u2) <= 30 and u2 != u and u2.endswith("2")


def test_nombres_se_normalizan():
    assert lote.normalizar_nombre("carlos antonio RINCAN") == "Carlos Antonio Rincan"
    assert lote.normalizar_nombre("maría DE LOS ángeles pérez") == "María de los Ángeles Pérez"
    assert lote.normalizar_nombre("ana-lucía  gómez") == "Ana-Lucía Gómez"


def test_partir_la_lista_pegada():
    texto = "  1. Carlos Rincan \r\n\n- Ana  Gómez;Luis Pérez\n   \n2) María López,\n"
    assert lote.partir_nombres(texto) == ["Carlos Rincan", "Ana Gómez", "Luis Pérez", "María López"]
    assert lote.partir_nombres("") == [] and lote.partir_nombres(None) == []


def test_contrasena_temporal_es_aleatoria_legible_y_valida():
    claves = {lote.generar_password() for _ in range(2000)}
    assert len(claves) == 2000                                              # no se repiten
    for c in list(claves)[:300]:
        assert len(c) == lote.LARGO_PASSWORD and error_password(c) is None
        assert not set(c) & set("0OoIl1")                                    # sin caracteres que se confundan
        assert any(x.isupper() for x in c) and any(x.islower() for x in c) and any(x.isdigit() for x in c)


# ---------------------------------------------------------------- la vista previa

def _previa(cliente, nombres, rol="supervisor"):
    return cliente.post("/admin/usuarios/lote", data={"nombres": nombres, "rol": rol})


def _campos(html: str) -> dict:
    """Lo que el navegador reenviaría al confirmar la vista previa (todas las filas marcadas)."""
    nombres = re.findall(r'name="nombre" value="([^"]*)"', html)
    usuarios = re.findall(r'name="usuario" value="([^"]*)"', html)
    roles = re.findall(r'<select name="rol".*?</select>', html, re.S)
    roles = [re.search(r'<option value="(\w+)" selected', r).group(1) for r in roles]
    marcadas = [m for m in re.findall(r'class="fila" name="incluir" value="(\d+)" (checked)?', html) if m[1]]
    return {"nombre": nombres, "usuario": usuarios, "rol": roles, "incluir": [m[0] for m in marcadas]}


def test_la_vista_previa_no_crea_nada_y_propone_usuarios(admin, sql):
    antes = sql("SELECT COUNT(*) n FROM usuarios")[0]["n"]
    html = _previa(admin, "carlos rincan\nCarlos Antonio Rincan\nMaría de los Ángeles Pérez").get_data(as_text=True)
    assert sql("SELECT COUNT(*) n FROM usuarios")[0]["n"] == antes
    c = _campos(html)
    assert c["nombre"] == ["Carlos Rincan", "Carlos Antonio Rincan", "María de los Ángeles Pérez"]
    assert c["usuario"] == ["carlos.rincan", "carlos.rincan2", "maria.perez"]       # el segundo Rincan no choca con el primero
    assert c["incluir"] == ["0", "1", "2"] and "Todavía <strong>no se ha creado nada</strong>" in html


def test_la_vista_previa_marca_los_problemas(admin):
    html = _previa(admin, "Brian Lazo\nAna Nueva\nana nueva\nOtro Brian Lazo").get_data(as_text=True)
    c = _campos(html)
    assert c["nombre"] == ["Brian Lazo", "Ana Nueva", "Ana Nueva", "Otro Brian Lazo"]
    assert c["incluir"] == ["1", "3"]                                              # 0: ya existe; 2: repetido en la lista
    assert "Ya existe una persona con ese nombre." in html and "Está repetido en tu lista." in html
    assert c["usuario"][3] == "otro.lazo"
    assert c["usuario"][0] == "brian.lazo"                                         # el usuario de Brian en la base es BrianSup


def test_la_vista_previa_evita_usuarios_ya_ocupados(admin):
    c = _campos(_previa(admin, "Oscar Ad").get_data(as_text=True))
    assert c["usuario"] == ["oscar.ad"]
    c = _campos(_previa(admin, "Admin").get_data(as_text=True))                     # 'admin' ya es el usuario del Super Admin
    assert c["usuario"] == ["admin2"]


def test_lista_vacia_y_exceso_de_nombres(admin):
    assert "Escribe al menos un nombre" in _previa(admin, "  \n \n").get_data(as_text=True)
    muchos = "\n".join(f"Persona Numero{chr(65 + i % 26)}{i}" for i in range(lote.LIMITE_POR_LOTE + 20))
    r = _previa(admin, muchos)
    assert f"se procesan los primeros {lote.LIMITE_POR_LOTE}" in r.get_data(as_text=True)
    assert len(_campos(r.get_data(as_text=True))["nombre"]) == lote.LIMITE_POR_LOTE


# ---------------------------------------------------------------- crear

def _crear(cliente, html_previa, **cambios):
    datos = _campos(html_previa)
    datos.update(cambios)
    return cliente.post("/admin/usuarios/lote/crear", data=datos)


def _claves(html: str) -> list[str]:
    return re.findall(r'<td class="clave">(\w+)</td>', html)


def test_crear_el_lote_completo(admin, app, sql):
    previa = _previa(admin, "Carlos Rincan\nCarlos Antonio Rincan\nMaría de los Ángeles Pérez").get_data(as_text=True)
    r = _crear(admin, previa)
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "3 usuario(s) creado(s)" in html
    claves = _claves(html)
    assert len(claves) == 3 and len(set(claves)) == 3

    filas = sql("SELECT nombre, usuario, rol, debe_cambiar_password d, activo FROM usuarios WHERE usuario IN ('carlos.rincan', 'carlos.rincan2', 'maria.perez') ORDER BY usuario")
    assert [(f["nombre"], f["usuario"], f["rol"], f["d"], f["activo"]) for f in filas] == [
        ("Carlos Rincan", "carlos.rincan", "supervisor", 1, 1),
        ("Carlos Antonio Rincan", "carlos.rincan2", "supervisor", 1, 1),
        ("María de los Ángeles Pérez", "maria.perez", "supervisor", 1, 1),
    ]
    # la contraseña que se mostró es la que sirve para entrar, y obliga a cambiarla
    for usuario, clave in zip(["carlos.rincan", "carlos.rincan2", "maria.perez"], claves):
        c = app.test_client()
        r = c.post("/login", data={"nombre": usuario, "password": clave})
        assert r.location.endswith("/cuenta"), usuario
        assert c.get("/dashboard/").location.endswith("/cuenta")


def test_las_contrasenas_se_muestran_una_vez_y_no_se_guardan(admin, app, sql):
    previa = _previa(admin, "Carlos Rincan\nAna Gómez").get_data(as_text=True)
    r = _crear(admin, previa)
    assert "no-store" in r.headers["Cache-Control"]                               # el navegador no las guarda
    claves = _claves(r.get_data(as_text=True))
    assert len(claves) == 2
    volcado = "\n".join(sqlite3.connect(app.config["DATABASE"]).iterdump())      # TODA la base, en texto
    for clave in claves:
        assert clave not in volcado
    assert "alta en lote" in sql("SELECT detalle FROM auditoria WHERE accion = 'usuario_crear' ORDER BY id DESC")[0]["detalle"]
    # y no hay forma de volver a verlas
    assert not _claves(admin.get("/admin/usuarios/").get_data(as_text=True))
    assert "no-store" not in admin.get("/admin/usuarios/").headers.get("Cache-Control", "")


def test_solo_se_crean_las_filas_marcadas(admin, sql):
    previa = _previa(admin, "Ana Uno\nBeto Dos\nCarla Tres").get_data(as_text=True)
    _crear(admin, previa, incluir=["0", "2"])
    nombres = {f["nombre"] for f in sql("SELECT nombre FROM usuarios")}
    assert "Ana Uno" in nombres and "Carla Tres" in nombres and "Beto Dos" not in nombres


def test_se_puede_corregir_el_usuario_y_el_rol_antes_de_crear(admin, sql):
    previa = _previa(admin, "Ana Uno\nBeto Dos").get_data(as_text=True)
    r = _crear(admin, previa, usuario=["AnaU", "beto.dos"], rol=["facturador", "supervisor"])
    assert "2 usuario(s) creado(s)" in r.get_data(as_text=True)
    assert sql("SELECT usuario, rol FROM usuarios WHERE nombre = 'Ana Uno'")[0] == {"usuario": "AnaU", "rol": "facturador"}


def test_una_fila_mala_no_impide_crear_las_demas(admin, sql):
    previa = _previa(admin, "Ana Uno\nBeto Dos\nCarla Tres\nDiego Cuatro").get_data(as_text=True)
    r = _crear(admin, previa, usuario=["ana uno", "brianSUP", "carla.tres", "ab"])      # espacio / ya existe / bien / muy corto
    html = r.get_data(as_text=True)
    assert "1 usuario(s) creado(s)" in html and "No se pudieron crear (3)" in html
    assert "no es v" in html and "ya lo usa" in html
    assert [f["nombre"] for f in sql("SELECT nombre FROM usuarios WHERE nombre IN ('Ana Uno','Beto Dos','Carla Tres','Diego Cuatro')")] == ["Carla Tres"]


def test_nombres_repetidos_en_el_mismo_envio_no_se_crean_dos_veces(admin, sql):
    r = admin.post("/admin/usuarios/lote/crear", data={
        "nombre": ["Ana Uno", "ana uno"], "usuario": ["ana.uno", "ana.uno2"], "rol": ["supervisor"] * 2, "incluir": ["0", "1"]})
    html = r.get_data(as_text=True)
    assert "1 usuario(s) creado(s)" in html and "Ya existe una persona con ese nombre." in html
    assert sql("SELECT COUNT(*) n FROM usuarios WHERE nombre LIKE 'Ana Uno' COLLATE NOCASE")[0]["n"] == 1


def test_el_mismo_usuario_dos_veces_en_el_mismo_envio(admin, sql):
    r = admin.post("/admin/usuarios/lote/crear", data={
        "nombre": ["Ana Uno", "Beto Dos"], "usuario": ["igual", "IGUAL"], "rol": ["supervisor"] * 2, "incluir": ["0", "1"]})
    html = r.get_data(as_text=True)
    assert "1 usuario(s) creado(s)" in html and "ya lo usa" in html


def test_cada_alta_queda_en_la_auditoria(admin, sql):
    _crear(admin, _previa(admin, "Ana Uno\nBeto Dos").get_data(as_text=True))
    a = sql("SELECT usuario_nombre, objetivo, detalle FROM auditoria WHERE accion = 'usuario_crear'")
    assert [f["objetivo"] for f in a] == ["ana.uno (Ana Uno)", "beto.dos (Beto Dos)"] and a[0]["usuario_nombre"] == "Admin Prueba"


def test_sin_marcar_nada_no_crea_nada(admin, sql):
    antes = sql("SELECT COUNT(*) n FROM usuarios")[0]["n"]
    r = _crear(admin, _previa(admin, "Ana Uno").get_data(as_text=True), incluir=[])
    assert "0 usuario(s) creado(s)" in r.get_data(as_text=True) and sql("SELECT COUNT(*) n FROM usuarios")[0]["n"] == antes


# ---------------------------------------------------------------- permisos y datos manipulados

def test_un_admin_solo_puede_crear_supervisores_y_facturadores(entrar, sql):
    oscar = entrar("OscarAd")
    html = _previa(oscar, "Ana Uno").get_data(as_text=True)
    assert 'value="admin"' not in html and 'value="super_admin"' not in html and 'value="facturador"' in html
    r = oscar.post("/admin/usuarios/lote/crear", data={"nombre": ["Ana Uno"], "usuario": ["ana.uno"], "rol": ["super_admin"], "incluir": ["0"]})
    assert "Tu rol no puede crear ese tipo de usuario." in r.get_data(as_text=True)
    assert sql("SELECT COUNT(*) n FROM usuarios WHERE usuario = 'ana.uno'")[0]["n"] == 0
    # pidiendo un rol que no puede en la vista previa, se cae al primero permitido
    assert 'selected' in _previa(oscar, "Ana Uno", rol="super_admin").get_data(as_text=True)


def test_el_super_admin_puede_elegir_cualquier_rol(admin, sql):
    r = admin.post("/admin/usuarios/lote/crear", data={"nombre": ["Ana Uno"], "usuario": ["ana.uno"], "rol": ["admin"], "incluir": ["0"]})
    assert "1 usuario(s) creado(s)" in r.get_data(as_text=True)
    assert sql("SELECT rol FROM usuarios WHERE usuario = 'ana.uno'")[0]["rol"] == "admin"


def test_un_supervisor_no_entra_al_modulo(sup, sql):
    assert sup.get("/admin/usuarios/lote").status_code == 403
    assert sup.post("/admin/usuarios/lote", data={"nombres": "Ana Uno"}).status_code == 403
    assert sup.post("/admin/usuarios/lote/crear", data={"nombre": ["Ana Uno"], "usuario": ["ana.uno"], "rol": ["supervisor"], "incluir": ["0"]}).status_code == 403
    assert sql("SELECT COUNT(*) n FROM usuarios WHERE usuario = 'ana.uno'")[0]["n"] == 0


def test_envios_manipulados_se_rechazan(admin):
    assert admin.post("/admin/usuarios/lote/crear", data={"nombre": ["A B"], "usuario": [], "rol": ["supervisor"]}).status_code == 400      # listas de distinto largo
    demasiados = lote.LIMITE_POR_LOTE + 1
    assert admin.post("/admin/usuarios/lote/crear", data={"nombre": ["A B"] * demasiados, "usuario": ["x"] * demasiados, "rol": ["supervisor"] * demasiados}).status_code == 400
    assert admin.post("/admin/usuarios/lote/crear", data={"nombre": ["Ana Uno"], "usuario": ["ana.uno"], "rol": ["supervisor"], "incluir": ["99", "x", "-1"]}).status_code == 200


def test_el_listado_ofrece_el_modulo_y_la_pantalla_carga(admin):
    assert "Crear varios a la vez" in admin.get("/admin/usuarios/").get_data(as_text=True)
    html = admin.get("/admin/usuarios/lote").get_data(as_text=True)
    assert "Ver vista previa" in html and "primer nombre + último apellido" in html


def test_un_nombre_con_html_se_muestra_como_texto(admin):
    previa = _previa(admin, "<script>alert(1)</script> Mala").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in previa
    r = admin.post("/admin/usuarios/lote/crear", data={"nombre": ["<b>X</b> Mala"], "usuario": ["x.mala"], "rol": ["supervisor"], "incluir": ["0"]})
    assert "<b>X</b>" not in r.get_data(as_text=True)
