def test_las_tarjetas_se_desplazan_en_vez_de_ensanchar_la_pagina(admin):
    """En el teléfono una tabla ancha debe desplazarse dentro de su tarjeta (antes
    11 de 16 pantallas obligaban a arrastrar toda la página hacia los lados)."""
    css = admin.get("/inventario/").get_data(as_text=True)
    bloque = css.split(".tarjeta {", 1)[1].split("}", 1)[0]
    assert "overflow-x: auto" in bloque
