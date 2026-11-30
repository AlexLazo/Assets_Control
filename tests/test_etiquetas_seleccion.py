import re

import pytest

from app import etiquetas, migraciones   # (importar app primero: agrega scripts/ al path)

import generar_etiquetas  # noqa: E402


@pytest.fixture()
def capturar(monkeypatch):
    """Anota qué equipos y con qué 'saltar' se pidió generar, además de dibujar el PDF de verdad."""
    llamadas = []
    original = generar_etiquetas.generar_pdf

    def espia(equipos, destino=None, saltar=0):
        llamadas.append({"ids": [e["id_interno"] for e in equipos], "saltar": saltar})
        return original(equipos, destino=destino, saltar=saltar)

    monkeypatch.setattr(generar_etiquetas, "generar_pdf", espia)
    return llamadas


def _impresa(sql, ids, valor="2026-01-01 08:00:00"):
    for i in ids:
        sql("UPDATE equipos SET etiqueta_impresa_en = ? WHERE id_interno = ?", (valor, i), commit=True)


def _estado(sql):
    return {f["id_interno"]: f["etiqueta_impresa_en"] for f in sql("SELECT id_interno, etiqueta_impresa_en FROM equipos")}


# ---------------------------------------------------------------- normalizar los IDs escritos

def test_normalizar_ids():
    assert etiquetas.normalizar_ids("tel-1, IMP 7;  imp-010\nTEL-001") == ["TEL-001", "IMP-007", "IMP-010"]
    assert etiquetas.normalizar_ids("  ") == [] and etiquetas.normalizar_ids(None) == []
    assert etiquetas.normalizar_ids("xyz TEL-1000") == ["XYZ", "TEL-1000"]      # lo raro se conserva para avisar que no existe
    assert len(etiquetas.normalizar_ids(" ".join(f"TEL-{i}" for i in range(5000)))) == etiquetas.MAX_IDS


# ---------------------------------------------------------------- varios equipos a la vez

def test_pdf_de_los_marcados_abre_en_el_navegador(admin, capturar):
    r = admin.post("/admin/etiquetas/pdf", data={"ids": ["TEL-002", "IMP-001", "TEL-001"]})
    assert r.status_code == 200 and r.mimetype == "application/pdf" and r.data.startswith(b"%PDF")
    assert r.headers["Content-Disposition"].startswith("inline;")
    assert capturar[0]["ids"] == ["IMP-001", "TEL-001", "TEL-002"]


def test_pdf_de_ids_pegados_con_varios_formatos(admin, capturar):
    r = admin.post("/admin/etiquetas/pdf", data={"ids_texto": "tel-1, tel-2\nimp 1;  TEL-001"})
    assert r.status_code == 200
    assert capturar[0]["ids"] == ["IMP-001", "TEL-001", "TEL-002"]      # sin repetir


def test_marcados_y_pegados_se_combinan_sin_repetir(admin, capturar):
    admin.post("/admin/etiquetas/pdf", data={"ids": ["TEL-001"], "ids_texto": "TEL-001 TEL-003"})
    assert capturar[0]["ids"] == ["TEL-001", "TEL-003"]


def test_si_algun_id_no_existe_no_se_genera_nada_y_se_conserva_lo_escrito(admin, capturar, sql):
    r = admin.post("/admin/etiquetas/pdf", data={"ids_texto": "TEL-001, TEL-777, IMP-999"})
    html = r.get_data(as_text=True)
    assert r.mimetype == "text/html" and "No existen estos equipos: TEL-777, IMP-999" in html
    assert "TEL-001, TEL-777, IMP-999" in html                           # el texto sigue en el cuadro para corregirlo
    assert capturar == [] and _estado(sql)["TEL-001"] is None            # y nada quedó marcado como generado


def test_sin_equipos_marcados_avisa(admin, capturar):
    r = admin.post("/admin/etiquetas/pdf", data={}, follow_redirects=True)
    assert "Marca al menos un equipo" in r.get_data(as_text=True) and capturar == []


def test_get_con_ids_para_el_boton_de_la_ficha(admin, capturar):
    assert admin.get("/admin/etiquetas/pdf?ids=tel-5").status_code == 200 and capturar[0]["ids"] == ["TEL-005"]
    r = admin.get("/admin/etiquetas/pdf?ids=TEL-777", follow_redirects=True)
    assert "No existe ningún equipo con esos IDs" in r.get_data(as_text=True)


# ---------------------------------------------------------------- nuevos y generados

def test_los_equipos_nuevos_quedan_sin_etiqueta_y_el_filtro_los_encuentra(admin, sql):
    _impresa(sql, ["TEL-001", "TEL-002", "TEL-003", "TEL-004", "IMP-001", "IMP-002"])      # quedan nuevos TEL-005 e IMP-003
    html = admin.get("/admin/etiquetas/?etiqueta=nuevas").get_data(as_text=True)
    en_tabla = re.findall(r"inventario/((?:TEL|IMP)-\d+)/ficha", html)
    assert "Equipos (2)" in html and sorted(en_tabla) == ["IMP-003", "TEL-005"]
    assert "2 equipo(s) nuevo(s) sin etiqueta" in html and "Solo los nuevos (2)" in html
    assert "Equipos (6)" in admin.get("/admin/etiquetas/?etiqueta=generadas").get_data(as_text=True)


def test_sin_nuevos_no_se_ofrece_el_boton(admin, sql):
    _impresa(sql, [f["id_interno"] for f in sql("SELECT id_interno FROM equipos")])
    html = admin.get("/admin/etiquetas/").get_data(as_text=True)
    assert "Solo los nuevos (" not in html and "sin etiqueta." not in html


def test_un_equipo_creado_despues_aparece_como_nuevo(admin, sql):
    _impresa(sql, [f["id_interno"] for f in sql("SELECT id_interno FROM equipos")])
    admin.post("/inventario/nuevo", data={"tipo": "telefono", "numero_telefono": "77123456", "estado": "activo"})
    html = admin.get("/admin/etiquetas/?etiqueta=nuevas").get_data(as_text=True)
    assert "Equipos (1)" in html and "TEL-006" in html


def test_generar_el_pdf_marca_esas_etiquetas_como_generadas(admin, sql, capturar):
    admin.post("/admin/etiquetas/pdf", data={"ids": ["TEL-001", "IMP-001"]})
    estado = _estado(sql)
    assert estado["TEL-001"] and estado["IMP-001"] and estado["TEL-002"] is None
    assert "etiquetas_pdf" in [f["accion"] for f in sql("SELECT accion FROM auditoria")]
    # el botón de «solo los nuevos» deja de contarlos, y solo los nuevos
    admin.get("/admin/etiquetas/pdf?etiqueta=nuevas")
    assert all(_estado(sql).values())


def test_solo_los_nuevos_genera_solo_los_nuevos(admin, sql, capturar):
    _impresa(sql, ["TEL-001", "TEL-002", "TEL-003", "TEL-004", "IMP-001", "IMP-002"])
    admin.get("/admin/etiquetas/pdf?etiqueta=nuevas")
    assert capturar[0]["ids"] == ["IMP-003", "TEL-005"]


def test_marcar_a_mano_como_sin_etiqueta_y_como_generada(admin, sql):
    _impresa(sql, ["TEL-001", "TEL-002"])
    admin.post("/admin/etiquetas/marcar", data={"ids": ["TEL-001"], "estado": "nuevas"})
    assert _estado(sql)["TEL-001"] is None and _estado(sql)["TEL-002"]
    admin.post("/admin/etiquetas/marcar", data={"ids": ["TEL-001"], "estado": "generadas"})
    assert _estado(sql)["TEL-001"]
    assert admin.post("/admin/etiquetas/marcar", data={"ids": ["TEL-001"], "estado": "raro"}, follow_redirects=True).status_code == 200
    assert [f["accion"] for f in sql("SELECT accion FROM auditoria WHERE accion = 'etiquetas_marcar'")] == ["etiquetas_marcar"] * 2


def test_marcar_vuelve_a_la_misma_lista_pero_nunca_a_otro_sitio(admin):
    r = admin.post("/admin/etiquetas/marcar", data={"ids": ["TEL-001"], "estado": "nuevas", "volver": "/admin/etiquetas/?etiqueta=nuevas"})
    assert r.location == "/admin/etiquetas/?etiqueta=nuevas"
    for malo in ("//evil.example.com", "https://evil.example.com"):
        assert admin.post("/admin/etiquetas/marcar", data={"ids": ["TEL-001"], "estado": "nuevas", "volver": malo}).location == "/admin/etiquetas/"


# ---------------------------------------------------------------- filtros de la lista

def test_filtros_de_la_lista(admin):
    def ids(url):
        import re
        return re.findall(r"inventario/((?:TEL|IMP)-\d+)/ficha", admin.get(url).get_data(as_text=True))

    assert sorted(ids("/admin/etiquetas/?tipo=impresora")) == ["IMP-001", "IMP-002", "IMP-003"]
    assert sorted(ids("/admin/etiquetas/?ruta=DS0003")) == ["IMP-002", "IMP-003", "TEL-004"]
    assert ids("/admin/etiquetas/?buscar=SER002") == ["IMP-002"]
    assert ids("/admin/etiquetas/?buscar=77000003") == ["TEL-003"]
    assert ids("/admin/etiquetas/?buscar=ds0002") == ["TEL-003"]
    assert ids("/admin/etiquetas/?etiqueta=rara&tipo=raro") == sorted(ids("/admin/etiquetas/"))     # valores raros se ignoran


def test_todos_los_que_coinciden_con_el_filtro(admin, capturar):
    admin.get("/admin/etiquetas/pdf?tipo=impresora&ruta=DS0003")
    assert capturar[0]["ids"] == ["IMP-002", "IMP-003"]


def test_la_lista_se_pagina(admin, sql):
    for i in range(6, 140):
        sql("INSERT INTO equipos (id_interno, tipo) VALUES (?, 'telefono')", (f"TEL-{i:03d}",), commit=True)
    assert "Mostrando 1–100 de 142" in admin.get("/admin/etiquetas/").get_data(as_text=True)
    assert "Mostrando 101–142 de 142" in admin.get("/admin/etiquetas/?pagina=2").get_data(as_text=True)


# ---------------------------------------------------------------- empezar en otra posición de la hoja

def test_empezar_en_la_posicion_se_pasa_al_generador(admin, capturar):
    admin.post("/admin/etiquetas/pdf", data={"ids": ["TEL-001"], "inicio": "7"})
    admin.post("/admin/etiquetas/pdf", data={"ids": ["TEL-001"], "inicio": "abc"})
    admin.post("/admin/etiquetas/pdf", data={"ids": ["TEL-001"], "inicio": "-4"})
    admin.get("/admin/etiquetas/pdf?ids=TEL-001&inicio=3")
    assert [c["saltar"] for c in capturar] == [6, 0, 0, 2]


def test_el_salto_mueve_las_etiquetas_dentro_de_la_hoja():
    ancho = [{"id_interno": f"TEL-{i:03d}", "tipo": "telefono", "serial_fabrica": None, "numero_telefono": None, "ruta": None}
             for i in range(1, 25)]            # 24 = una hoja completa de teléfonos
    import io
    import re

    def paginas(pdf: bytes) -> int:
        return len(re.findall(rb"/Type\s*/Page\b", pdf))

    sin = io.BytesIO(); generar_etiquetas.generar_pdf(ancho, destino=sin)
    con = io.BytesIO(); generar_etiquetas.generar_pdf(ancho, destino=con, saltar=1)
    assert paginas(sin.getvalue()) == 1 and paginas(con.getvalue()) == 2   # con un hueco, la última etiqueta pasa a la hoja siguiente
    asegurar = io.BytesIO(); generar_etiquetas.generar_pdf(ancho[:3], destino=asegurar, saltar=999)   # nunca más de una hoja de huecos
    assert paginas(asegurar.getvalue()) == 2      # 23 huecos + 3 etiquetas: 1 en la primera hoja, 2 en la segunda


def test_el_salto_se_aplica_por_tipo():
    mezcla = [{"id_interno": "TEL-001", "tipo": "telefono", "serial_fabrica": None, "numero_telefono": None, "ruta": None},
              {"id_interno": "IMP-001", "tipo": "impresora", "serial_fabrica": "S1", "numero_telefono": None, "ruta": None}]
    import io
    buf = io.BytesIO()
    generar_etiquetas.generar_pdf(mezcla, destino=buf, saltar=2)
    assert buf.getvalue().startswith(b"%PDF")


# ---------------------------------------------------------------- permisos, migración y enlaces

def test_solo_admins_ven_y_usan_las_etiquetas(sup, entrar):
    assert sup.get("/admin/etiquetas/").status_code == 403
    assert sup.post("/admin/etiquetas/pdf", data={"ids": ["TEL-001"]}).status_code == 403
    assert sup.post("/admin/etiquetas/marcar", data={"ids": ["TEL-001"], "estado": "nuevas"}).status_code == 403
    assert sup.get("/admin/etiquetas/pdf?ids=TEL-001").status_code == 403
    assert entrar("OscarAd").get("/admin/etiquetas/").status_code == 200


def test_la_migracion_da_por_etiquetados_los_equipos_existentes(tmp_path):
    import sqlite3
    from pathlib import Path
    ruta = tmp_path / "vieja.db"
    con = sqlite3.connect(ruta)
    con.executescript((Path(__file__).parent / "schema_v3.sql").read_text(encoding="utf-8"))
    con.execute("PRAGMA user_version = 3")
    con.execute("INSERT INTO equipos (id_interno, tipo) VALUES ('TEL-001', 'telefono')")
    con.commit(); con.close()
    migraciones.actualizar(ruta)
    con = sqlite3.connect(ruta)
    assert con.execute("SELECT etiqueta_impresa_en IS NOT NULL FROM equipos").fetchone()[0] == 1      # no salen 'nuevos' de golpe
    con.execute("INSERT INTO equipos (id_interno, tipo) VALUES ('TEL-002', 'telefono')")
    assert con.execute("SELECT etiqueta_impresa_en FROM equipos WHERE id_interno = 'TEL-002'").fetchone()[0] is None   # pero uno nuevo sí


def test_la_ficha_ofrece_imprimir_su_etiqueta(admin, sup):
    assert "/admin/etiquetas/pdf?ids=TEL-001" in admin.get("/inventario/TEL-001/ficha").get_data(as_text=True)
    assert "/admin/etiquetas/pdf" not in sup.get("/inventario/TEL-001/ficha").get_data(as_text=True)
