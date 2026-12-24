"""Etiquetado humano de los ejemplos del juez (`charter etiquetar`).

Las etiquetas las pone una persona. Este módulo no las sugiere, no las
completa y no muestra nada que las pueda sesgar: ni el modelo, ni la
temperatura, ni los checks, ni el veredicto de un juez.

El archivo es un registro que solo crece: cada respuesta agrega una línea en
el momento, y si se corrige con "atrás" manda la última. Retomar es leer el
archivo y seguir donde faltan.

Son dos rondas. La primera recorre todos los ejemplos en un orden aleatorio
fijo. La segunda repite 20 al azar, sin decir qué se respondió antes, para
medir qué tan consistente es la persona consigo misma: ningún juez puede
coincidir con ella más de lo que ella coincide consigo.
"""

import json
import random
import time
from pathlib import Path

from plataforma.config import EVALS
from plataforma.ejemplos import huella_ejemplo, leer_jsonl

RUTA_ETIQUETAS = EVALS / "juez" / "etiquetas.jsonl"
REPETICIONES = 20
# Hubo un primer etiquetado completo, que está en etiquetas-ronda-descartada.jsonl.
# Se descartó antes de correr ningún juez porque la persona no fue consistente
# consigo misma (15 de 20 repeticiones, kappa -0,09, ningún "no cumple"
# repetido). Se repite entero, y con otro orden para que no guíe la memoria.
SEMILLA_ORDEN = 20261223
TECLAS = {"c": "CUMPLE", "n": "NO_CUMPLE", "d": "DUDOSO"}


class EtiquetasDesactualizadas(Exception):
    pass


def leer_etiquetas(ejemplos: list[dict], ruta: Path = RUTA_ETIQUETAS) -> dict[int, dict[str, str]]:
    """{ronda: {id del ejemplo: etiqueta}}. Falla si un ejemplo cambió después
    de etiquetarlo: esa etiqueta es sobre un texto que ya no existe."""
    huellas = {e["id"]: huella_ejemplo(e) for e in ejemplos}
    rondas: dict[int, dict[str, str]] = {1: {}, 2: {}}
    for x in leer_jsonl(ruta):
        if huellas.get(x["ejemplo"]) != x["huella"]:
            raise EtiquetasDesactualizadas(
                f"El ejemplo {x['ejemplo']} cambió o ya no existe, pero tiene una etiqueta en {ruta}.")
        rondas[x["ronda"]][x["ejemplo"]] = x["etiqueta"]
    return rondas


def orden(ejemplos: list[dict], ronda: int) -> list[dict]:
    """El mismo orden en cada sesión, para poder retomar. No depende del orden del archivo."""
    porid = {e["id"]: e for e in ejemplos if not e["excluido"]}
    ids = sorted(porid)
    azar = random.Random(SEMILLA_ORDEN * 10 + ronda)
    ids = azar.sample(ids, min(REPETICIONES, len(ids))) if ronda == 2 else azar.sample(ids, len(ids))
    return [porid[i] for i in ids]


def _guardar(ruta: Path, e: dict, ronda: int, etiqueta: str) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fila = {"ejemplo": e["id"], "ronda": ronda, "etiqueta": etiqueta, "huella": huella_ejemplo(e),
            "fecha": time.strftime("%Y-%m-%d %H:%M:%S")}
    with ruta.open("a", encoding="utf-8") as f:
        f.write(json.dumps(fila, ensure_ascii=False) + "\n")


def etiquetar(ejemplos: list[dict], mostrar, leer_tecla, al_empezar_ronda=lambda ronda: None,
              ruta: Path = RUTA_ETIQUETAS) -> bool:
    """Recorre lo que falta. `mostrar(ejemplo, posición, total, ronda)` dibuja y
    `leer_tecla()` devuelve una letra. Devuelve True si no quedó nada pendiente."""
    for ronda in (1, 2):
        cola = orden(ejemplos, ronda)
        hechas = leer_etiquetas(ejemplos, ruta)[ronda]
        i = next((k for k, e in enumerate(cola) if e["id"] not in hechas), len(cola))
        if i == len(cola):
            continue
        al_empezar_ronda(ronda)
        while i < len(cola):
            mostrar(cola[i], i + 1, len(cola), ronda)
            while (tecla := leer_tecla().lower()) not in {*TECLAS, "a", "s"}:
                pass
            if tecla == "s":
                return False
            if tecla == "a":
                i = max(0, i - 1)
                continue
            _guardar(ruta, cola[i], ronda, TECLAS[tecla])
            i += 1
    return True
