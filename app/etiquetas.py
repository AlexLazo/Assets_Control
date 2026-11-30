import io
import re
from datetime import datetime

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for

import generar_etiquetas

from . import auditoria
from .auth import destino_seguro, requiere_permiso
from .db import get_db
from .paginacion import paginar

bp = Blueprint("etiquetas", __name__, url_prefix="/admin/etiquetas")

MAX_IDS = 1000
DESDE = "FROM equipos e LEFT JOIN rutas r ON r.id = e.ruta_asignada_id"


def normalizar_ids(texto: str) -> list[str]:
    """'tel-1, IMP 7;  imp-010' -> ['TEL-001', 'IMP-007', 'IMP-010'] (sin repetir,
    en el orden escrito). Lo que no parezca un ID se deja tal cual para avisar
    que no existe."""
    vistos: dict[str, None] = {}
    texto = re.sub(r"\b(TEL|IMP)[\s_]+(\d)", r"\1-\2", texto or "", flags=re.IGNORECASE)   # 'imp 7' -> 'imp-7'
    for token in re.split(r"[\s,;]+", texto):
        token = token.strip().upper()
        if not token:
            continue
        m = re.fullmatch(r"(TEL|IMP)[-_ ]?(\d{1,5})", token)
        vistos[f"{m.group(1)}-{int(m.group(2)):03d}" if m else token] = None
    return list(vistos)[:MAX_IDS]


def _filtros():
    """Filtros de la URL -> (dict, WHERE, parámetros). Los valores siempre viajan
    como parámetros '?', nunca dentro del texto SQL."""
    a = request.args
    f = {
        "buscar": a.get("buscar", "").strip(),
        "tipo": a.get("tipo", "").strip(),
        "ruta": a.get("ruta", "").strip(),
        "etiqueta": a.get("etiqueta", "").strip(),
        "revision": a.get("revision") == "1",
    }
    cond, par = [], []
    if f["buscar"]:
        cond.append("(e.id_interno LIKE ? OR e.serial_fabrica LIKE ? OR e.numero_telefono LIKE ? OR r.codigo LIKE ?)")
        par += [f"%{f['buscar'].upper()}%"] * 4
    if f["tipo"] in ("telefono", "impresora"):
        cond.append("e.tipo = ?")
        par.append(f["tipo"])
    if f["ruta"]:
        cond.append("r.codigo LIKE ?")
        par.append(f"%{f['ruta'].upper()}%")
    if f["etiqueta"] == "nuevas":
        cond.append("e.etiqueta_impresa_en IS NULL")
    elif f["etiqueta"] == "generadas":
        cond.append("e.etiqueta_impresa_en IS NOT NULL")
    else:
        f["etiqueta"] = ""
    if f["revision"]:
        cond.append("e.requiere_revision = 1")
    return f, (f"WHERE {' AND '.join(cond)}" if cond else ""), par


def _contadores(db) -> dict:
    fila = db.execute(
        """SELECT COUNT(*) AS total,
                  SUM(tipo = 'telefono') AS telefonos, SUM(tipo = 'impresora') AS impresoras,
                  SUM(etiqueta_impresa_en IS NULL) AS nuevas
           FROM equipos"""
    ).fetchone()
    return {k: fila[k] or 0 for k in ("total", "telefonos", "impresoras", "nuevas")}


def _render_ver(db, ids_texto: str = ""):
    filtros, where, parametros = _filtros()
    filas, pag = paginar(
        db,
        f"SELECT COUNT(*) {DESDE} {where}",
        f"""SELECT e.id_interno, e.tipo, e.serial_fabrica, e.numero_telefono, e.estado, e.requiere_revision,
                   e.etiqueta_impresa_en, r.codigo AS ruta
            {DESDE} {where}
            ORDER BY e.etiqueta_impresa_en IS NOT NULL, e.id_interno""",
        parametros,
    )
    por_hoja = {
        "telefono": generar_etiquetas.TEL_COLUMNAS * generar_etiquetas.TEL_FILAS,
        "impresora": (lambda c, f: c * f)(*generar_etiquetas.formato_impresoras()),
    }
    return render_template(
        "etiquetas/ver.html", filas=filas, pag=pag, filtros=filtros, c=_contadores(db), ids_texto=ids_texto,
        volver=request.full_path.rstrip("?"), por_hoja=por_hoja,
        hay_filtro=any(v for v in filtros.values()),
    )


@bp.route("/")
@requiere_permiso("etiquetas")
def ver():
    return _render_ver(get_db())


# ------------------------------------------------------------------ generar el PDF

def _equipos_por_ids(db, ids: list[str]):
    marcadores = ",".join("?" * len(ids))
    return db.execute(
        f"{generar_etiquetas.EQUIPOS_SQL} WHERE e.id_interno IN ({marcadores}) ORDER BY e.id_interno", ids
    ).fetchall()


def _marcar_generadas(db, ids: list[str], valor_sql: str) -> None:
    for i in range(0, len(ids), 500):
        lote = ids[i:i + 500]
        db.execute(f"UPDATE equipos SET etiqueta_impresa_en = {valor_sql} WHERE id_interno IN ({','.join('?' * len(lote))})", lote)


def _entregar_pdf(db, equipos, saltar: int):
    """Arma el PDF en memoria, anota las etiquetas como generadas y lo abre en el
    navegador (desde ahí se imprime o se descarga)."""
    buffer = io.BytesIO()
    generar_etiquetas.generar_pdf(equipos, destino=buffer, saltar=saltar)
    ids = [e["id_interno"] for e in equipos]
    _marcar_generadas(db, ids, "datetime('now','localtime')")
    tel = sum(1 for e in equipos if e["tipo"] != "impresora")
    auditoria.registrar(
        db, "etiquetas_pdf", f"{len(ids)} etiqueta(s)",
        f"{tel} teléfono(s), {len(ids) - tel} impresora(s). " + ", ".join(ids[:15]) + ("…" if len(ids) > 15 else ""),
    )
    db.commit()
    return Response(
        buffer.getvalue(),
        mimetype="application/pdf",
        headers={"Content-Disposition": f'inline; filename="etiquetas_qr_{datetime.now():%Y%m%d_%H%M}.pdf"'},
    )


def _saltar(origen) -> int:
    """Posiciones a dejar vacías: el usuario escribe 'empezar en la posición N'."""
    return max(0, (origen.get("inicio", type=int) or 1) - 1)


@bp.route("/pdf", methods=["GET", "POST"])
@requiere_permiso("etiquetas")
def pdf():
    """GET: por filtros (los botones rápidos y «todos los que coinciden») o por ?ids=A,B.
    POST: los equipos marcados en la tabla y/o los IDs pegados en el cuadro de texto."""
    db = get_db()
    if request.method == "POST":
        pedidos = normalizar_ids(" ".join(request.form.getlist("ids"))) + normalizar_ids(request.form.get("ids_texto", ""))
        pedidos = list(dict.fromkeys(pedidos))[:MAX_IDS]
        if not pedidos:
            flash("Marca al menos un equipo o escribe sus IDs.", "error")
            return redirect(destino_seguro(request.form.get("volver"), url_for("etiquetas.ver")))
        equipos = _equipos_por_ids(db, pedidos)
        faltan = [i for i in pedidos if i not in {e["id_interno"] for e in equipos}]
        if faltan:
            flash("No existen estos equipos: " + ", ".join(faltan[:15]) + (" …" if len(faltan) > 15 else "")
                  + ". No se generó nada; corrige y vuelve a intentar.", "error")
            return _render_ver(db, ids_texto=request.form.get("ids_texto", ""))
        return _entregar_pdf(db, equipos, _saltar(request.form))

    if request.args.get("ids"):
        pedidos = normalizar_ids(request.args["ids"])
        equipos = _equipos_por_ids(db, pedidos)
        if not equipos:
            flash("No existe ningún equipo con esos IDs.", "error")
            return redirect(url_for("etiquetas.ver"))
    else:
        _, where, parametros = _filtros()
        equipos = db.execute(f"{generar_etiquetas.EQUIPOS_SQL} {where} ORDER BY e.id_interno", parametros).fetchall()
        if not equipos:
            flash("No hay equipos que coincidan con ese filtro; no se generó ningún PDF.", "error")
            return redirect(url_for("etiquetas.ver"))
    return _entregar_pdf(db, equipos, _saltar(request.args))


@bp.route("/marcar", methods=["POST"])
@requiere_permiso("etiquetas")
def marcar():
    """Cambia a mano si un equipo cuenta como 'nuevo' (sin etiqueta) o 'ya generada'."""
    db = get_db()
    ids = normalizar_ids(" ".join(request.form.getlist("ids")))
    nuevo = request.form.get("estado")
    volver = destino_seguro(request.form.get("volver"), url_for("etiquetas.ver"))
    if not ids or nuevo not in ("nuevas", "generadas"):
        flash("Marca al menos un equipo.", "error")
        return redirect(volver)
    _marcar_generadas(db, ids, "NULL" if nuevo == "nuevas" else "datetime('now','localtime')")
    auditoria.registrar(
        db, "etiquetas_marcar", f"{len(ids)} equipo(s)",
        ("Marcados como NUEVOS (sin etiqueta): " if nuevo == "nuevas" else "Marcados como etiqueta ya generada: ") + ", ".join(ids[:15]),
    )
    db.commit()
    flash(f"{len(ids)} equipo(s) marcados como " + ("nuevos (sin etiqueta)." if nuevo == "nuevas" else "con etiqueta ya generada."))
    return redirect(volver)


@bp.route("/<id_interno>.png")
@requiere_permiso("etiquetas")
def png(id_interno):
    db = get_db()
    equipo = db.execute("SELECT id_interno FROM equipos WHERE id_interno = ?", (id_interno,)).fetchone()
    if equipo is None:
        abort(404)
    datos_png = generar_etiquetas.generar_qr_png_bytes(equipo["id_interno"])
    return Response(datos_png, mimetype="image/png")
