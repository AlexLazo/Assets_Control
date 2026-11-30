from datetime import date, datetime, timedelta
from pathlib import Path

from app import alertas, respaldos


def _nombre(dia: date, hora="120000", motivo="auto") -> Path:
    return Path(f"{respaldos.PREFIJO}{dia:%Y%m%d}_{hora}_{motivo}.db")


HOY = date(2026, 11, 30)


def test_conserva_los_recientes_y_el_ultimo_de_cada_dia():
    # 4 respaldos por día durante 10 días (del más nuevo al más viejo)
    archivos = [_nombre(HOY - timedelta(days=d), f"{h:02d}0000") for d in range(10) for h in (18, 12, 6, 0)]
    quedan = respaldos.a_conservar(archivos, HOY, recientes=5, dias=90)
    assert set(archivos[:5]) <= quedan                                   # los 5 más nuevos
    por_dia = {}
    for a in quedan:
        por_dia.setdefault(respaldos.dia_de(a), []).append(a)
    assert len(por_dia) == 10                                            # siempre hay al menos uno de cada día
    assert _nombre(HOY - timedelta(days=9), "180000") in quedan          # el último de un día viejo
    assert _nombre(HOY - timedelta(days=9), "060000") not in quedan      # los demás de ese día se podan


def test_lo_que_pasa_de_la_ventana_se_borra_y_lo_de_seguridad_se_conserva():
    viejo = _nombre(HOY - timedelta(days=200))
    viejo_seguridad = _nombre(HOY - timedelta(days=200), motivo="antes_de_restaurar")
    seguridad_reciente = _nombre(HOY - timedelta(days=30), "090000", "antes_de_reiniciar")
    mismo_dia = _nombre(HOY - timedelta(days=30), "180000")
    archivos = [mismo_dia, seguridad_reciente, viejo, viejo_seguridad]
    quedan = respaldos.a_conservar(archivos, HOY, recientes=0, dias=90)
    assert mismo_dia in quedan and seguridad_reciente in quedan           # el de seguridad se queda aunque no sea el último del día
    assert viejo not in quedan and viejo_seguridad not in quedan          # fuera de los 90 días


def test_nunca_se_borra_lo_que_no_se_reconoce():
    raro = Path("notas_del_admin.db")
    assert raro in respaldos.a_conservar([raro], HOY, recientes=0, dias=1)


def test_podar_borra_de_verdad_solo_lo_que_toca(app):
    carpeta = respaldos.carpeta(app)
    hoy = date.today()
    nombres = [_nombre(hoy - timedelta(days=d), "120000").name for d in (0, 1, 120)] + [
        _nombre(hoy - timedelta(days=1), "060000").name,                  # mismo día que otro: se poda
        _nombre(hoy - timedelta(days=120), motivo="antes_de_restaurar").name,   # seguridad pero demasiado viejo
        "otro.db"]
    for n in nombres:
        (carpeta / n).write_bytes(b"x")
    import os
    os.environ["RESPALDOS_MAX"] = "1"
    try:
        respaldos._podar(app)
    finally:
        del os.environ["RESPALDOS_MAX"]
    restantes = {p.name for p in carpeta.iterdir()}
    assert _nombre(hoy, "120000").name in restantes                       # el más reciente
    assert _nombre(hoy - timedelta(days=1), "120000").name in restantes   # el último de ayer
    assert _nombre(hoy - timedelta(days=1), "060000").name not in restantes
    assert _nombre(hoy - timedelta(days=120), "120000").name not in restantes
    assert "otro.db" in restantes


def test_un_respaldo_real_se_puede_hacer_y_lleva_la_fecha_de_hoy(app):
    destino = respaldos.hacer_respaldo(app, "manual")
    assert destino.exists() and respaldos.dia_de(destino) == date.today()


# ---------------------------------------------------------------- aviso de "descarga un respaldo"

def _hace(dias):
    return (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S")


def test_alerta_de_respaldo_solo_para_el_super_admin(admin, entrar, sup):
    html = admin.get("/dashboard/").get_data(as_text=True)
    assert "Respaldo fuera del servidor" in html and "Todavía no has descargado" in html
    assert 'class="nav-globo"' in html
    for otro in (entrar("OscarAd"), sup):                                 # Admin y supervisor no ven este aviso
        assert "Respaldo fuera del servidor" not in otro.get("/dashboard/").get_data(as_text=True)


def test_descargar_un_respaldo_apaga_la_alerta_y_queda_auditado(admin, sql):
    assert admin.get("/admin/datos/respaldo/ahora").status_code == 200
    assert "Respaldo fuera del servidor" not in admin.get("/dashboard/").get_data(as_text=True)
    assert sql("SELECT COUNT(*) n FROM auditoria WHERE accion = 'datos_respaldo'")[0]["n"] == 1


def test_descargar_un_respaldo_existente_tambien_cuenta(admin, app, sql):
    nombre = respaldos.hacer_respaldo(app, "auto").name
    assert admin.get(f"/admin/datos/respaldo/{nombre}").status_code == 200
    assert sql("SELECT detalle FROM auditoria WHERE accion = 'datos_respaldo'")[0]["detalle"] == "Descargado a su equipo"
    assert admin.get("/admin/datos/respaldo/activos_inexistente.db").status_code == 404
    assert admin.get("/admin/datos/respaldo/..%2F..%2Fsecret_key.txt").status_code == 404


def test_la_alerta_aparece_al_pasar_el_umbral(admin, sql):
    sql("INSERT INTO auditoria (fecha, usuario_nombre, accion) VALUES (?, 'x', 'datos_respaldo')",
        (_hace(alertas.DIAS_RESPALDO - 2),), commit=True)
    assert "Respaldo fuera del servidor" not in admin.get("/dashboard/").get_data(as_text=True)
    sql("UPDATE auditoria SET fecha = ?", (_hace(alertas.DIAS_RESPALDO + 6),), commit=True)
    html = admin.get("/dashboard/").get_data(as_text=True)
    assert f"Hace {alertas.DIAS_RESPALDO + 6} días" in html


def test_sin_equipos_no_hay_nada_que_proteger(admin, sql):
    sql("DELETE FROM equipos", commit=True)
    assert "Respaldo fuera del servidor" not in admin.get("/dashboard/").get_data(as_text=True)
