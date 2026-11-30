"""Las etiquetas QR dependen de Pillow, reportlab y qrcode: estas pruebas protegen
las actualizaciones de esas librerías (si algo cambia, aquí se nota)."""
import io

from PIL import Image


def test_png_de_un_equipo_es_una_imagen_valida(admin):
    r = admin.get("/admin/etiquetas/TEL-001.png")
    assert r.status_code == 200 and r.mimetype == "image/png"
    imagen = Image.open(io.BytesIO(r.data))
    imagen.load()
    assert imagen.width > 50 and imagen.height > 50


def test_pdf_de_etiquetas_se_genera(admin):
    r = admin.get("/admin/etiquetas/pdf")
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    assert r.data.startswith(b"%PDF") and len(r.data) > 1000
    assert admin.get("/admin/etiquetas/pdf?tipo=impresora").data.startswith(b"%PDF")


def test_etiquetas_inexistentes_y_permisos(admin, sup):
    assert admin.get("/admin/etiquetas/NOEXISTE.png").status_code == 404
    r = admin.get("/admin/etiquetas/pdf?revision=1", follow_redirects=True)      # ningún equipo coincide: aviso, no una página 404
    assert "No hay equipos que coincidan" in r.get_data(as_text=True)
    assert sup.get("/admin/etiquetas/pdf").status_code == 403
    assert sup.get("/admin/etiquetas/TEL-001.png").status_code == 403
