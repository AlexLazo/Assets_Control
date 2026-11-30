"""Alertas del sistema: cosas que llevan demasiado tiempo así y alguien debe mirar.

Los umbrales se pueden ajustar sin tocar el código con variables de entorno:
  ALERTA_DIAS_MANTENIMIENTO  días en reparación antes de alertar (por defecto 30)
  ALERTA_DIAS_FUERA          días en ruta sin retorno antes de alertar (por defecto 2)
  ALERTA_DIAS_RESPALDO       días sin descargar un respaldo a tu equipo antes de avisar (por defecto 14)
"""
from __future__ import annotations

import os

from flask import g
from flask_login import current_user


def _entero(nombre: str, defecto: int) -> int:
    try:
        return max(1, int(os.environ.get(nombre, defecto)))
    except ValueError:
        return defecto


DIAS_MANTENIMIENTO = _entero("ALERTA_DIAS_MANTENIMIENTO", 30)
DIAS_FUERA = _entero("ALERTA_DIAS_FUERA", 2)
DIAS_RESPALDO = _entero("ALERTA_DIAS_RESPALDO", 14)

# Mismos "días" que muestra la pantalla de Mantenimiento: tiempo transcurrido
# desde el envío, en días completos.
_DIAS = "CAST(julianday('now','localtime') - julianday({col}) AS INTEGER)"


def _alerta_respaldo(db) -> dict | None:
    """Los respaldos automáticos viven en el mismo volumen que la base: si el
    volumen falla, se pierden juntos. Esta alerta recuerda guardar una copia
    FUERA del servidor (la descarga queda anotada en la auditoría)."""
    if not db.execute("SELECT 1 FROM equipos LIMIT 1").fetchone():
        return None   # base vacía: nada que proteger todavía
    fila = db.execute(
        f"""SELECT MAX(fecha) AS ultimo, {_DIAS.format(col='MAX(fecha)')} AS dias
            FROM auditoria WHERE accion = 'datos_respaldo'"""
    ).fetchone()
    if fila["ultimo"] is None:
        return {"dias": None, "ultimo": None}
    return {"dias": fila["dias"], "ultimo": fila["ultimo"]} if fila["dias"] >= DIAS_RESPALDO else None


def calcular(db, incluir_respaldo: bool = False) -> dict:
    mantenimiento = db.execute(
        f"""SELECT * FROM (
                SELECT e.id_interno, e.tipo, m.fecha_envio, m.motivo, {_DIAS.format(col='m.fecha_envio')} AS dias
                FROM mantenimientos m JOIN equipos e ON e.id = m.equipo_id
                WHERE m.estado = 'en_reparacion')
            WHERE dias >= ? ORDER BY dias DESC, id_interno""",
        (DIAS_MANTENIMIENTO,),
    ).fetchall()

    fuera = db.execute(
        f"""SELECT * FROM (
                SELECT e.id_interno, e.tipo, r.codigo AS ruta, r.supervisor, v.desde,
                       {_DIAS.format(col='v.desde')} AS dias
                FROM v_estado_actual v
                JOIN equipos e ON e.id = v.equipo_id
                JOIN rutas r ON r.id = v.ruta_actual_id
                WHERE v.ubicacion = 'en_ruta' AND e.estado = 'activo')
            WHERE dias >= ? ORDER BY dias DESC, id_interno""",
        (DIAS_FUERA,),
    ).fetchall()

    respaldo = _alerta_respaldo(db) if incluir_respaldo else None
    return {
        "mantenimiento": mantenimiento,
        "fuera": fuera,
        "respaldo": respaldo,
        "total": len(mantenimiento) + len(fuera) + (1 if respaldo else 0),
        "dias_mantenimiento": DIAS_MANTENIMIENTO,
        "dias_fuera": DIAS_FUERA,
        "dias_respaldo": DIAS_RESPALDO,
    }


def total_para_menu() -> int:
    """Número que se muestra como globo rojo en el menú. Se calcula una vez por
    petición y solo para quien ya inició sesión."""
    if not (current_user and current_user.is_authenticated):
        return 0
    if "alertas_total" not in g:
        from .db import get_db

        try:
            from .auth import puede

            g.alertas_total = calcular(get_db(), incluir_respaldo=puede("datos"))["total"]
        except Exception:  # el menú nunca debe tumbar una pantalla
            g.alertas_total = 0
    return g.alertas_total
