"""Cierre de día: marca como incidencia lo que salió a ruta y no regresó.

Dos formas, a elección de un Admin en Configuración:
- AUTOMÁTICO (por defecto): a las 5:00 AM del día siguiente el sistema cierra
  solo el día anterior. Si la app estaba apagada a esa hora, lo hace en cuanto
  arranca (siempre que ya pasen las 5:00).
- MANUAL: un Admin pulsa "Cerrar el día" en el Dashboard.
El botón manual sigue disponible en ambos modos.

El cierre automático nunca se ejecuta dos veces para el mismo día aunque haya
varios procesos: reclama el día con una sola sentencia atómica en la base.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import date, datetime, timedelta

from . import auditoria
from .db import get_db

MODOS = {"auto": "Automático (a las 5:00 AM del día siguiente)", "manual": "Manual (un Admin pulsa «Cerrar el día»)"}
SISTEMA = "Sistema"
_iniciado = False


def _hora() -> int:
    try:
        return min(23, max(0, int(os.environ.get("CIERRE_HORA", "5"))))
    except ValueError:
        return 5


HORA_CIERRE = _hora()


# ---------------------------------------------------------------- ajustes

def leer(db, clave: str, defecto: str | None = None) -> str | None:
    fila = db.execute("SELECT valor FROM configuracion WHERE clave = ?", (clave,)).fetchone()
    return fila["valor"] if fila else defecto


def modo(db) -> str:
    return "manual" if leer(db, "cierre_modo", "auto") == "manual" else "auto"


def fijar_modo(db, nuevo: str, hoy: date | None = None) -> None:
    """Cambia el modo. Al pasar a automático se da por cerrado hasta AYER: el
    primer cierre automático es el de la próxima madrugada, no uno retroactivo."""
    if nuevo not in MODOS:
        raise ValueError(nuevo)
    db.execute(
        "INSERT INTO configuracion (clave, valor) VALUES ('cierre_modo', ?) "
        "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
        (nuevo,),
    )
    if nuevo == "auto":
        ayer = ((hoy or date.today()) - timedelta(days=1)).isoformat()
        db.execute(
            "INSERT INTO configuracion (clave, valor) VALUES ('cierre_ultimo_dia', ?) "
            "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor WHERE configuracion.valor < excluded.valor",
            (ayer,),
        )


def ultimo_automatico(db):
    """El último cierre hecho por el sistema (fila de la auditoría) o None."""
    return db.execute(
        "SELECT fecha, objetivo, detalle FROM auditoria WHERE accion = 'dia_cerrar_auto' ORDER BY id DESC LIMIT 1"
    ).fetchone()


# ---------------------------------------------------------------- el cierre en sí

def cerrar_dia(db, fecha: str, *, hasta_fecha: str | None = None, operador_id: int | None = None) -> dict:
    """Crea una incidencia por cada equipo activo que sigue en ruta.

    - `hasta_fecha`: solo cuenta lo que salió ese día o antes (el cierre automático
      de las 5 AM no debe acusar a quien salió HOY, después del día que se cierra).
    - Un equipo que ya tiene una incidencia abierta no genera otra: el aviso sigue
      en pie hasta que regrese o se resuelva, sin apilar una por día.
    No hace commit: lo hace quien llama (así viaja en su misma transacción)."""
    filtro = "AND date(v.desde) <= ?" if hasta_fecha else ""
    parametros = [hasta_fecha] if hasta_fecha else []
    pendientes = db.execute(
        f"""SELECT v.equipo_id AS equipo_id, v.ruta_actual_id AS ruta_id,
                   (SELECT m.id FROM movimientos m WHERE m.equipo_id = v.equipo_id ORDER BY m.id DESC LIMIT 1) AS movimiento_id,
                   EXISTS (SELECT 1 FROM incidencias i WHERE i.equipo_id = v.equipo_id AND i.estado = 'abierta') AS ya_abierta
            FROM v_estado_actual v JOIN equipos e ON e.id = v.equipo_id
            WHERE v.ubicacion = 'en_ruta' AND e.estado = 'activo' {filtro}""",
        parametros,
    ).fetchall()

    nuevas = ya_abiertas = 0
    for f in pendientes:
        if f["ya_abierta"]:
            ya_abiertas += 1
            continue
        cur = db.execute(
            """INSERT OR IGNORE INTO incidencias (equipo_id, ruta_id, salida_movimiento_id, fecha, operador_cierre_id)
               VALUES (?, ?, ?, ?, ?)""",
            (f["equipo_id"], f["ruta_id"], f["movimiento_id"], fecha, operador_id),
        )
        nuevas += cur.rowcount
    return {"nuevas": nuevas, "ya_abiertas": ya_abiertas, "en_ruta": len(pendientes)}


def detalle(r: dict) -> str:
    texto = f"{r['nuevas']} incidencia(s) nueva(s); {r['en_ruta']} equipo(s) seguían en ruta"
    return texto + (f" ({r['ya_abiertas']} ya tenían una incidencia abierta)" if r["ya_abiertas"] else "")


def ejecutar_si_corresponde(app, ahora: datetime | None = None) -> dict | None:
    """Cierra el día anterior si el modo es automático, ya pasó la hora y todavía
    no se había cerrado. Devuelve el resultado, o None si no tocaba hacer nada."""
    ahora = ahora or datetime.now()
    with app.app_context():
        db = get_db()
        if modo(db) != "auto" or ahora.hour < HORA_CIERRE:
            return None
        objetivo = (ahora.date() - timedelta(days=1)).isoformat()
        try:
            # Reclamo atómico: solo UN proceso/hilo logra avanzar `cierre_ultimo_dia`.
            cur = db.execute(
                "INSERT INTO configuracion (clave, valor) VALUES ('cierre_ultimo_dia', ?) "
                "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor WHERE configuracion.valor < excluded.valor",
                (objetivo,),
            )
            if cur.rowcount == 0:
                db.rollback()
                return None
            r = cerrar_dia(db, objetivo, hasta_fecha=objetivo, operador_id=None)
            auditoria.registrar(db, "dia_cerrar_auto", objetivo, detalle(r), usuario_nombre=SISTEMA)
            db.commit()
        except Exception:
            db.rollback()   # el día queda sin reclamar y se reintenta en la siguiente vuelta
            raise
        return {"dia": objetivo, **r}


# ---------------------------------------------------------------- el reloj

def _ciclo(app) -> None:
    while True:
        try:
            r = ejecutar_si_corresponde(app)
            if r:
                print(f"[cierre] día {r['dia']} cerrado automáticamente: {r['nuevas']} incidencia(s) nueva(s)")
        except Exception as e:  # nunca debe tumbar la app; se reintenta en un minuto
            print(f"[cierre] error: {e}")
        time.sleep(60)


def iniciar(app) -> None:
    """Hilo en segundo plano que revisa cada minuto si toca el cierre automático."""
    global _iniciado
    if _iniciado or os.environ.get("CIERRE_AUTO_HILO", "1") == "0":
        return
    _iniciado = True
    threading.Thread(target=_ciclo, args=(app,), name="cierre-auto", daemon=True).start()
