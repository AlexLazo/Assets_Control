"""Altas de usuarios en lote: de una lista de nombres a usuario + contraseña temporal.

Funciones puras (sin base de datos ni Flask) para poder probarlas bien. Las rutas
que las usan están en usuarios.py.

Reglas:
- Nombre para mostrar: cada palabra con inicial mayúscula; las partículas
  («de», «del», «la», «los», «y»...) quedan en minúscula: «maría DE LOS ángeles pérez»
  -> «María de los Ángeles Pérez».
- Usuario de login: PRIMERA palabra + ÚLTIMA palabra, en minúsculas y sin tildes,
  separadas por punto: «Carlos Antonio Rincan» -> carlos.rincan. Si ya existe, se
  agrega un número (carlos.rincan2).
- Contraseña temporal: aleatoria, de 10 caracteres sin letras que se confundan
  (sin 0/O, 1/l/I). La persona debe cambiarla en su primer ingreso.
"""
from __future__ import annotations

import re
import secrets
import unicodedata

LIMITE_POR_LOTE = 100          # cifrar cada contraseña tarda ~0.1 s: 100 usuarios ~ 10 s
LARGO_USUARIO_MAX = 30
LARGO_PASSWORD = 10
PARTICULAS = {"de", "del", "la", "las", "los", "y", "e"}
# Sin 0/O/o, 1/l/I: la contraseña se dicta o se lee de un papel.
ALFABETO_MAYUS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
ALFABETO_MINUS = "abcdefghijkmnpqrstuvwxyz"
ALFABETO_DIGITOS = "23456789"


def partir_nombres(texto: str | None) -> list[str]:
    """Un nombre por renglón (también acepta «;»). Ignora renglones vacíos y quita
    numeración o viñetas de adelante («1. Carlos Rincan», «- Carlos Rincan»)."""
    nombres = []
    for linea in re.split(r"[\r\n;]+", texto or ""):
        linea = re.sub(r"^\s*(?:\d+\s*[.)\-:]|[-*•])\s*", "", linea)
        linea = re.sub(r"\s+", " ", linea).strip(" \t,")
        if linea:
            nombres.append(linea)
    return nombres


def _capitalizar(palabra: str) -> str:
    return "-".join(parte[:1].upper() + parte[1:].lower() for parte in palabra.split("-"))


def normalizar_nombre(nombre: str) -> str:
    palabras = nombre.split()
    return " ".join(
        p.lower() if (i > 0 and p.lower() in PARTICULAS) else _capitalizar(p) for i, p in enumerate(palabras)
    )


def _solo_letras(palabra: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", palabra).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", sin_tildes.lower())


def sugerir_usuario(nombre: str, ocupados: set[str]) -> str:
    """`ocupados`: usuarios que ya existen, en minúsculas. No lo modifica."""
    partes = [p for p in (_solo_letras(x) for x in nombre.split()) if p]
    if not partes:
        base = "usuario"
    elif len(partes) == 1:
        base = partes[0]
    else:
        base = f"{partes[0]}.{partes[-1]}"
    base = base[:LARGO_USUARIO_MAX].rstrip(".")
    candidato, n = base, 2
    while candidato.lower() in ocupados:
        sufijo = str(n)
        candidato = base[: LARGO_USUARIO_MAX - len(sufijo)] + sufijo
        n += 1
    return candidato


def generar_password() -> str:
    """Aleatoria (módulo `secrets`), con mayúscula, minúscula y número."""
    todos = ALFABETO_MAYUS + ALFABETO_MINUS + ALFABETO_DIGITOS
    while True:
        p = "".join(secrets.choice(todos) for _ in range(LARGO_PASSWORD))
        if (any(c in ALFABETO_MAYUS for c in p) and any(c in ALFABETO_MINUS for c in p)
                and any(c in ALFABETO_DIGITOS for c in p)):
            return p
