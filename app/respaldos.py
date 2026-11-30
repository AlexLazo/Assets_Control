"""Respaldos de la base de datos.

Se usa la API de respaldo de SQLite (no copiar el archivo a mano): produce una
copia consistente aunque la app esté escribiendo, algo que un simple copy del
.db no garantiza con journal_mode=WAL.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

PREFIJO = "activos_"
CADA_SEGUNDOS = 6 * 3600
_iniciado = False


def carpeta(app) -> Path:
    c = Path(app.config["DATA_DIR"]) / "respaldos"
    c.mkdir(parents=True, exist_ok=True)
    return c


def copiar(origen: str | Path, destino: str | Path) -> None:
    src = sqlite3.connect(origen)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def listar(app) -> list[Path]:
    return sorted(carpeta(app).glob(f"{PREFIJO}*.db"), reverse=True)


def hacer_respaldo(app, motivo: str = "auto") -> Path:
    destino = carpeta(app) / f"{PREFIJO}{datetime.now():%Y%m%d_%H%M%S}_{motivo}.db"
    copiar(app.config["DATABASE"], destino)
    _podar(app)
    return destino


_FECHA = re.compile(r"^" + PREFIJO + r"(\d{8})_\d{6}")


def _entero(nombre: str, defecto: int) -> int:
    try:
        return max(1, int(os.environ.get(nombre, defecto)))
    except ValueError:
        return defecto


def dia_de(archivo: Path) -> date | None:
    """Día en que se hizo el respaldo, leído de su nombre (activos_AAAAMMDD_HHMMSS_motivo.db)."""
    m = _FECHA.match(archivo.name)
    try:
        return datetime.strptime(m.group(1), "%Y%m%d").date() if m else None
    except ValueError:
        return None


def a_conservar(archivos: list[Path], hoy: date, recientes: int, dias: int) -> set[Path]:
    """Qué respaldos se quedan (`archivos` va del más nuevo al más viejo):
    - los `recientes` más nuevos (para poder volver unas horas atrás);
    - el más nuevo de cada día de los últimos `dias` días (para poder volver semanas atrás);
    - todos los de seguridad (antes de restaurar / reiniciar) de esos últimos `dias` días;
    - cualquier archivo cuyo nombre no se entienda: nunca se borra lo que no se reconoce."""
    limite = hoy - timedelta(days=dias)
    quedan = set(archivos[:recientes])
    vistos: set[date] = set()
    for a in archivos:
        d = dia_de(a)
        if d is None:
            quedan.add(a)
        elif d >= limite:
            if d not in vistos:
                vistos.add(d)
                quedan.add(a)
            if "antes_de" in a.name:
                quedan.add(a)
    return quedan


def _podar(app) -> None:
    archivos = listar(app)
    quedan = a_conservar(archivos, date.today(), _entero("RESPALDOS_MAX", 30), _entero("RESPALDOS_DIAS", 90))
    for viejo in archivos:
        if viejo not in quedan:
            try:
                viejo.unlink()
            except OSError:
                pass


def _hay_datos(ruta: str) -> bool:
    try:
        con = sqlite3.connect(ruta)
        try:
            return con.execute("SELECT COUNT(*) FROM equipos").fetchone()[0] > 0
        finally:
            con.close()
    except sqlite3.Error:
        return False


def _ciclo(app) -> None:
    while True:
        try:
            ultimos = listar(app)
            vencido = not ultimos or (time.time() - ultimos[0].stat().st_mtime) > CADA_SEGUNDOS
            if vencido and _hay_datos(app.config["DATABASE"]):
                hacer_respaldo(app, "auto")
        except Exception as e:  # el respaldo nunca debe tumbar la app
            print(f"[respaldos] error: {e}")
        time.sleep(1800)


def iniciar(app) -> None:
    """Un hilo en segundo plano que respalda al arrancar y luego cada 6 h
    (solo si la base ya tiene equipos). Conserva los últimos RESPALDOS_MAX y el
    más nuevo de cada día durante RESPALDOS_DIAS días (ver `a_conservar`)."""
    global _iniciado
    if _iniciado or os.environ.get("RESPALDOS_AUTO", "1") == "0":
        return
    _iniciado = True
    threading.Thread(target=_ciclo, args=(app,), name="respaldos-auto", daemon=True).start()
