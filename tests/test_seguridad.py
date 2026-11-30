import html as html_lib
import re


def _confirms(pagina: str) -> list[str]:
    """Los atributos onsubmit tal como los interpreta el navegador (ya sin entidades HTML)."""
    return [html_lib.unescape(m) for m in re.findall(r"""onsubmit=(?:'([^']*)'|"([^"]*)")""", pagina) for m in m if m]


def test_un_nombre_con_comillas_no_puede_inyectar_javascript_en_usuarios(admin, entrar):
    carga = "x');alert(document.cookie);('"
    r = entrar("OscarAd").post("/admin/usuarios/nuevo", data={
        "usuario": "Malo1", "nombre": carga, "rol": "supervisor", "password": "temporal123", "confirmar": "temporal123"})
    assert r.status_code == 302
    pagina = admin.get("/admin/usuarios/").get_data(as_text=True)
    confirmaciones = [c for c in _confirms(pagina) if "Eliminar a" in c]
    assert confirmaciones, "no se encontró el confirm del usuario"
    for c in confirmaciones:
        # la comilla del nombre queda DENTRO de una cadena JS (escapada), no como código
        assert re.fullmatch(r'return confirm\("(?:[^"\\]|\\.)*"\);', c), c
    mala = [c for c in confirmaciones if "alert" in c][0]
    assert "\\u0027" in mala                       # la comilla viaja escapada


def test_un_codigo_de_ruta_con_comillas_no_inyecta_javascript(admin, sql):
    admin.post("/inventario/rutas/nueva", data={"codigo": "R');alert(1);('", "supervisor": "X"})
    pagina = admin.get("/inventario/rutas").get_data(as_text=True)
    for c in _confirms(pagina):
        if "alert" in c:
            assert re.fullmatch(r'return confirm\("(?:[^"\\]|\\.)*"\);', c), c


def test_etiquetas_html_en_un_nombre_se_muestran_como_texto(admin, entrar):
    entrar("OscarAd").post("/admin/usuarios/nuevo", data={
        "usuario": "Malo2", "nombre": "<script>alert(1)</script>", "rol": "supervisor", "password": "temporal123", "confirmar": "temporal123"})
    pagina = admin.get("/admin/usuarios/").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in pagina
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pagina


# ---------------------------------------------------------------- baja de equipos

def _enviar_a_mantenimiento(cliente, sql, equipo="TEL-001"):
    cliente.post("/mantenimiento/enviar", data={"id_interno": equipo, "motivo": "prueba"})
    return sql("SELECT id FROM mantenimientos WHERE estado = 'en_reparacion' ORDER BY id DESC")[0]["id"]


def test_un_supervisor_no_puede_dar_de_baja(sup, sql):
    mid = _enviar_a_mantenimiento(sup, sql)
    r = sup.post(f"/mantenimiento/{mid}/regreso", data={"nuevo_estado": "baja"}, follow_redirects=True)
    assert "Solo un Admin" in r.get_data(as_text=True)
    assert sql("SELECT estado FROM equipos WHERE id_interno = 'TEL-001'")[0]["estado"] == "reparacion"       # sigue igual
    assert sql("SELECT estado FROM mantenimientos WHERE id = ?", (mid,))[0]["estado"] == "en_reparacion"    # no se cerró
    assert 'value="baja"' not in sup.get("/mantenimiento/").get_data(as_text=True)                            # ni se le ofrece


def test_un_supervisor_si_puede_regresar_un_equipo_activo(sup, sql):
    mid = _enviar_a_mantenimiento(sup, sql)
    sup.post(f"/mantenimiento/{mid}/regreso", data={"nuevo_estado": "activo", "resultado": "reparado"})
    assert sql("SELECT estado FROM equipos WHERE id_interno = 'TEL-001'")[0]["estado"] == "activo"


def test_admin_y_super_admin_si_pueden_dar_de_baja(admin, entrar, sql):
    for quien, equipo in ((admin, "TEL-001"), (entrar("OscarAd"), "TEL-002")):
        mid = _enviar_a_mantenimiento(quien, sql, equipo)
        assert 'value="baja"' in quien.get("/mantenimiento/").get_data(as_text=True)
        quien.post(f"/mantenimiento/{mid}/regreso", data={"nuevo_estado": "baja"})
        assert sql("SELECT estado FROM equipos WHERE id_interno = ?", (equipo,))[0]["estado"] == "baja"
    assert sql("SELECT COUNT(*) n FROM auditoria WHERE accion = 'mantenimiento_regreso' AND detalle LIKE 'Se da de baja%'")[0]["n"] == 2
