import sqlite3
from datetime import date, datetime, time, timedelta

import pytest

from app import cierre

HOY = date.today()
AYER = HOY - timedelta(days=1)


def a_las(hora, minuto=0, dia=None):
    return datetime.combine(dia or HOY, time(hora, minuto))


@pytest.fixture()
def listo(sql):
    """La base de pruebas nace con 'último cierre = ayer' (como una instalación nueva).
    Aquí se retrasa para que haya un día pendiente de cerrar."""
    sql("UPDATE configuracion SET valor = ? WHERE clave = 'cierre_ultimo_dia'", ((HOY - timedelta(days=5)).isoformat(),), commit=True)


def sacar(cliente, sql, equipo, dia, hora="10:00:00"):
    cliente.post("/salida", data={"id_interno": equipo})
    sql("UPDATE movimientos SET timestamp = ? WHERE tipo = 'salida' AND equipo_id = (SELECT id FROM equipos WHERE id_interno = ?)",
        (f"{dia} {hora}", equipo), commit=True)


def incidencias(sql):
    return sql("""SELECT e.id_interno, i.fecha, i.estado, i.operador_cierre_id FROM incidencias i
                  JOIN equipos e ON e.id = i.equipo_id ORDER BY e.id_interno, i.fecha""")


# ---------------------------------------------------------------- el reloj

def test_antes_de_las_5_no_hace_nada(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER)
    assert cierre.ejecutar_si_corresponde(app, a_las(4, 59)) is None
    assert incidencias(sql) == []
    assert sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_ultimo_dia'")[0]["v"] != AYER.isoformat()


def test_a_las_5_cierra_el_dia_anterior(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER)                     # salió ayer y no regresó -> incidencia de AYER
    sacar(admin, sql, "TEL-002", HOY, "03:00:00")          # salió hoy de madrugada: NO es del día que se cierra
    sacar(admin, sql, "TEL-003", AYER)
    admin.post("/retorno", data={"id_interno": "TEL-003"})  # este sí regresó
    r = cierre.ejecutar_si_corresponde(app, a_las(5, 0))
    assert r["dia"] == AYER.isoformat() and r["nuevas"] == 1 and r["en_ruta"] == 1
    assert incidencias(sql) == [{"id_interno": "TEL-001", "fecha": AYER.isoformat(), "estado": "abierta", "operador_cierre_id": None}]


def test_queda_a_nombre_del_sistema_en_la_auditoria(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER)
    cierre.ejecutar_si_corresponde(app, a_las(5, 0))
    a = sql("SELECT usuario_id, usuario_nombre, accion, objetivo, detalle FROM auditoria WHERE accion = 'dia_cerrar_auto'")
    assert len(a) == 1 and a[0]["usuario_id"] is None and a[0]["usuario_nombre"] == "Sistema"
    assert a[0]["objetivo"] == AYER.isoformat() and "1 incidencia(s) nueva(s)" in a[0]["detalle"]


def test_no_se_repite_el_mismo_dia_pero_si_al_dia_siguiente(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER)
    assert cierre.ejecutar_si_corresponde(app, a_las(5, 0)) is not None
    assert cierre.ejecutar_si_corresponde(app, a_las(5, 1)) is None
    assert cierre.ejecutar_si_corresponde(app, a_las(23, 59)) is None
    assert sql("SELECT COUNT(*) n FROM auditoria WHERE accion = 'dia_cerrar_auto'")[0]["n"] == 1
    sacar(admin, sql, "TEL-004", HOY)                       # mañana a las 5 se cierra HOY
    manana = cierre.ejecutar_si_corresponde(app, a_las(5, 0, HOY + timedelta(days=1)))
    assert manana["dia"] == HOY.isoformat() and manana["nuevas"] == 1       # TEL-001 ya tenía una abierta: no se apila otra
    assert [f["id_interno"] for f in incidencias(sql)] == ["TEL-001", "TEL-004"]


def test_si_la_app_estaba_apagada_se_pone_al_dia_al_arrancar(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER)
    r = cierre.ejecutar_si_corresponde(app, a_las(14, 30))   # arrancó a las 2:30 PM, no a las 5
    assert r is not None and r["nuevas"] == 1
    # ...y no acusa a quien salió esta mañana, después del día cerrado
    sacar(admin, sql, "TEL-002", HOY, "08:00:00")
    assert [f["id_interno"] for f in incidencias(sql)] == ["TEL-001"]


def test_en_modo_manual_no_hace_nada_y_no_reclama_el_dia(app, admin, sql, listo):
    sql("UPDATE configuracion SET valor = 'manual' WHERE clave = 'cierre_modo'", commit=True)
    sacar(admin, sql, "TEL-001", AYER)
    antes = sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_ultimo_dia'")[0]["v"]
    assert cierre.ejecutar_si_corresponde(app, a_las(6, 0)) is None
    assert incidencias(sql) == []
    assert sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_ultimo_dia'")[0]["v"] == antes


def test_un_equipo_con_incidencia_abierta_no_genera_otra(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER - timedelta(days=3))
    sql("UPDATE configuracion SET valor = ? WHERE clave = 'cierre_ultimo_dia'", ((AYER - timedelta(days=4)).isoformat(),), commit=True)
    cierre.ejecutar_si_corresponde(app, a_las(5, 0, AYER - timedelta(days=2)))     # cierra el día en que salió: 1 incidencia
    abiertas = len(incidencias(sql))
    cierre.ejecutar_si_corresponde(app, a_las(5, 0))                                # cierra ayer: sigue fuera, pero ya está avisado
    assert len(incidencias(sql)) == abiertas == 1


def test_un_equipo_en_reparacion_o_de_baja_no_cuenta(app, admin, sql, listo):
    sacar(admin, sql, "TEL-001", AYER)
    admin.post("/mantenimiento/enviar", data={"id_interno": "TEL-001", "motivo": "x"})   # se le registra el retorno automático
    r = cierre.ejecutar_si_corresponde(app, a_las(5, 0))
    assert r["nuevas"] == 0 and incidencias(sql) == []


def test_si_algo_falla_el_dia_no_queda_reclamado_y_se_reintenta(app, admin, sql, listo, monkeypatch):
    sacar(admin, sql, "TEL-001", AYER)
    original = cierre.cerrar_dia
    monkeypatch.setattr(cierre, "cerrar_dia", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("falla simulada")))
    with pytest.raises(RuntimeError):
        cierre.ejecutar_si_corresponde(app, a_las(5, 0))
    assert incidencias(sql) == [] and sql("SELECT COUNT(*) n FROM auditoria WHERE accion = 'dia_cerrar_auto'")[0]["n"] == 0
    monkeypatch.setattr(cierre, "cerrar_dia", original)
    assert cierre.ejecutar_si_corresponde(app, a_las(5, 1))["nuevas"] == 1          # la siguiente vuelta lo logra


def test_dos_procesos_a_la_vez_solo_uno_cierra(app, admin, sql, listo):
    """Simula dos procesos que llegan juntos: el segundo ve el día ya reclamado."""
    sacar(admin, sql, "TEL-001", AYER)
    resultados = [cierre.ejecutar_si_corresponde(app, a_las(5, 0)) for _ in range(3)]
    assert [r is not None for r in resultados] == [True, False, False]
    assert len(incidencias(sql)) == 1


def test_el_reloj_se_puede_apagar_por_entorno(app):
    cierre._iniciado = False
    cierre.iniciar(app)                          # conftest fija CIERRE_AUTO_HILO=0
    assert cierre._iniciado is False


# ---------------------------------------------------------------- pantalla de configuración

def test_configuracion_solo_para_admins(sup, entrar):
    assert sup.get("/admin/configuracion/").status_code == 403
    assert sup.post("/admin/configuracion/", data={"cierre_modo": "manual"}).status_code == 403
    assert entrar("OscarAd").get("/admin/configuracion/").status_code == 200


def test_el_enlace_del_menu_solo_lo_ven_los_admins(admin, sup):
    assert "/admin/configuracion/" in admin.get("/dashboard/").get_data(as_text=True)
    assert "/admin/configuracion/" not in sup.get("/dashboard/").get_data(as_text=True)


def test_pasar_a_manual_y_volver_a_automatico(admin, sql):
    html = admin.get("/admin/configuracion/").get_data(as_text=True)
    assert 'value="auto" checked' in html                                   # por defecto: automático
    admin.post("/admin/configuracion/", data={"cierre_modo": "manual"})
    assert sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_modo'")[0]["v"] == "manual"
    assert 'value="manual" checked' in admin.get("/admin/configuracion/").get_data(as_text=True)
    admin.post("/admin/configuracion/", data={"cierre_modo": "auto"})
    assert sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_modo'")[0]["v"] == "auto"
    cambios = sql("SELECT detalle FROM auditoria WHERE accion = 'config_cierre' ORDER BY id")
    assert len(cambios) == 2 and "Manual" in cambios[0]["detalle"] and "Automático" in cambios[1]["detalle"]


def test_valores_invalidos_o_sin_cambio_no_tocan_nada(admin, sql):
    admin.post("/admin/configuracion/", data={"cierre_modo": "cuando-quiera"})
    admin.post("/admin/configuracion/", data={"cierre_modo": "auto"})       # ya estaba en auto
    assert sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_modo'")[0]["v"] == "auto"
    assert sql("SELECT COUNT(*) n FROM auditoria WHERE accion = 'config_cierre'")[0]["n"] == 0


def test_activar_automatico_no_hace_un_cierre_retroactivo(app, admin, sql, listo):
    admin.post("/admin/configuracion/", data={"cierre_modo": "manual"})
    sacar(admin, sql, "TEL-001", AYER)
    admin.post("/admin/configuracion/", data={"cierre_modo": "auto"})       # se activa a media jornada
    assert cierre.ejecutar_si_corresponde(app, a_las(15, 0)) is None         # no cierra "ayer" de golpe
    assert incidencias(sql) == []
    r = cierre.ejecutar_si_corresponde(app, a_las(5, 0, HOY + timedelta(days=1)))   # el primero es el de la próxima madrugada
    assert r["dia"] == HOY.isoformat() and r["nuevas"] == 1


def test_el_dashboard_dice_en_que_modo_esta(admin, app, sql, listo):
    assert "Automático" in admin.get("/dashboard/").get_data(as_text=True)
    sacar(admin, sql, "TEL-001", AYER)
    cierre.ejecutar_si_corresponde(app, a_las(5, 0))
    html = admin.get("/dashboard/").get_data(as_text=True)
    assert f"Último: día {AYER.isoformat()}" in html
    admin.post("/admin/configuracion/", data={"cierre_modo": "manual"})
    html = admin.get("/dashboard/").get_data(as_text=True)
    assert "Manual" in html and "Nadie cierra el día por ti" in html
    assert "Último automático" not in html


def test_la_pantalla_de_configuracion_muestra_el_ultimo_cierre(admin, app, sql, listo):
    assert "Todavía no se ha hecho ningún cierre automático" in admin.get("/admin/configuracion/").get_data(as_text=True)
    sacar(admin, sql, "TEL-001", AYER)
    cierre.ejecutar_si_corresponde(app, a_las(5, 0))
    assert AYER.isoformat() in admin.get("/admin/configuracion/").get_data(as_text=True)


# ---------------------------------------------------------------- el botón manual sigue funcionando

def test_el_boton_manual_cierra_hoy_sin_filtro_de_fecha(admin, sql):
    sacar(admin, sql, "TEL-001", HOY)
    admin.post("/dashboard/cerrar-dia")
    assert [(f["id_interno"], f["fecha"]) for f in incidencias(sql)] == [("TEL-001", HOY.isoformat())]


def test_el_boton_manual_tampoco_apila_incidencias(admin, sql):
    sacar(admin, sql, "TEL-001", HOY)
    admin.post("/dashboard/cerrar-dia")
    r = admin.post("/dashboard/cerrar-dia", follow_redirects=True)
    assert "ya tienen una incidencia abierta" in r.get_data(as_text=True)
    assert len(incidencias(sql)) == 1


def test_el_boton_manual_funciona_tambien_en_modo_automatico(admin, sql):
    assert sql("SELECT valor v FROM configuracion WHERE clave = 'cierre_modo'")[0]["v"] == "auto"
    sacar(admin, sql, "TEL-001", HOY)
    assert admin.post("/dashboard/cerrar-dia").status_code == 302
    assert len(incidencias(sql)) == 1 and sql("SELECT usuario_nombre u FROM auditoria WHERE accion = 'dia_cerrar'")[0]["u"] == "Admin Prueba"
