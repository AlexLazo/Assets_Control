from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import auditoria, cierre
from .auth import requiere_permiso
from .db import get_db

bp = Blueprint("configuracion", __name__, url_prefix="/admin/configuracion")


@bp.route("/", methods=["GET", "POST"])
@requiere_permiso("configuracion")
def ver():
    db = get_db()
    if request.method == "POST":
        nuevo = request.form.get("cierre_modo", "")
        if nuevo not in cierre.MODOS:
            flash("Elige una opción válida.", "error")
            return redirect(url_for("configuracion.ver"))
        actual = cierre.modo(db)
        if nuevo != actual:
            cierre.fijar_modo(db, nuevo)
            auditoria.registrar(db, "config_cierre", "Cierre de día", f"{cierre.MODOS[actual]} → {cierre.MODOS[nuevo]}")
            db.commit()
            flash("Cierre de día automático activado: el primero será el de la próxima madrugada." if nuevo == "auto"
                  else "Cierre de día en modo manual: un Admin debe pulsar «Cerrar el día» en el Dashboard.")
        else:
            flash("No hubo cambios.")
        return redirect(url_for("configuracion.ver"))

    return render_template(
        "configuracion/ver.html", modos=cierre.MODOS, modo=cierre.modo(db), hora=cierre.HORA_CIERRE,
        ultimo=cierre.ultimo_automatico(db), ultimo_dia=cierre.leer(db, "cierre_ultimo_dia"),
    )
