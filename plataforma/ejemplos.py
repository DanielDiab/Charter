"""Ejemplos para calibrar el juez: respuestas reales de los agentes.

El juez se compara contra una persona sobre las mismas respuestas. Para que
haya buenas y malas sin fabricarlas, cada caso con rúbrica se corre con dos
alias (`rapido` y `estandar`) y dos temperaturas. La 0 es la de la compuerta;
la 0,8 solo agrega variedad, y por eso cada ejemplo guarda con cuál salió.

La temperatura cambia únicamente en las llamadas del agente. El clasificador
de alcance del guard corre como siempre: si también variara, no se sabría si
la diferencia viene del agente o del guard.

Se guardan todas las respuestas generadas, también las que no se etiquetan
(`excluido` dice por qué). Así la cuenta de lo descartado se puede revisar.
"""

import hashlib
import json
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

from plataforma.config import EVALS
from plataforma.evaluacion import armar_conversacion, exclusion, rubricas_de, verificar
from plataforma.gateway import Gateway, _fabrica_ollama

RUTA_EJEMPLOS = EVALS / "juez" / "ejemplos.jsonl"
ALIAS = ("rapido", "estandar")
TEMPERATURAS = (0, 0.8)
SEMILLA = 20261222
SIMILITUD = 0.95
_NEGACIONES = re.compile(r"\b(?:no|ni|nunca|sin|tampoco|ning[uú]n\w*)\b")


class GatewayMuestreo(Gateway):
    """El gateway de siempre, con otra temperatura solo para el agente."""

    def __init__(self, temperatura: float, fabrica=_fabrica_ollama):
        super().__init__(fabrica)

        def fabrica_agente(nombre, a):
            return fabrica(nombre, {**a, "parametros": {**a.get("parametros", {}), "temperatura": temperatura,
                                                       "semilla": SEMILLA}})
        self._del_agente = Gateway(fabrica_agente)

    async def chat(self, ctx, mensajes, *, nombre="llm", **kw):
        if nombre == "agente":
            return await self._del_agente.chat(ctx, mensajes, nombre=nombre, **kw)
        return await super().chat(ctx, mensajes, nombre=nombre, **kw)


def leer_jsonl(ruta: Path) -> list[dict]:
    if not ruta.exists():
        return []
    return [json.loads(linea) for linea in ruta.read_text(encoding="utf-8").splitlines() if linea.strip()]


def huella_ejemplo(e: dict) -> str:
    """Lo que ve quien etiqueta. Si cambia, la etiqueta ya no vale."""
    visto = [e["texto_rubrica"], e["conversacion"], e["pregunta"], e["respuesta"]]
    return hashlib.sha256(json.dumps(visto, ensure_ascii=False).encode()).hexdigest()[:12]


def ejemplos_de(caso: dict, agente: str, resultados: list, *, alias: str, modelo: str, temperatura: float) -> list[dict]:
    """Un ejemplo por rúbrica del caso, con todo lo que hace falta para analizarlo."""
    turnos = caso.get("turnos") or [caso["entrada"]]
    final = resultados[-1]
    fallas = verificar(caso, resultados)
    salida = []
    for r in rubricas_de(caso):
        clave = f"{agente}|{caso['id']}|{r['id']}|{alias}|{temperatura}"
        salida.append({
            "id": hashlib.sha256(clave.encode()).hexdigest()[:8],
            "agente": agente, "caso": caso["id"], "rubrica": r["id"], "texto_rubrica": r["texto"],
            "conversacion": armar_conversacion(turnos, [x.respuesta for x in resultados]),
            "pregunta": turnos[-1], "respuesta": final.respuesta,
            "alias": alias, "modelo": modelo, "temperatura": temperatura,
            "origen": "agente",
            "paso_checks": not fallas, "fallas": fallas,
            "excluido": exclusion(r, final), "igual_a": None,
        })
    return salida


def _normal(texto: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", texto.lower()).split())


def casi_identicas(a: str, b: str) -> bool:
    """Parecidas en la letra, con las mismas cifras y las mismas negaciones: un
    "no" o un número distinto cambia el sentido aunque el texto se parezca."""
    if sorted(re.findall(r"\d+", a)) != sorted(re.findall(r"\d+", b)):
        return False
    a, b = _normal(a), _normal(b)
    if Counter(_NEGACIONES.findall(a)) != Counter(_NEGACIONES.findall(b)):
        return False
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= SIMILITUD


def marcar_repetidas(ejemplos: list[dict]) -> list[dict]:
    """De cada grupo casi idéntico queda una. Primero las de temperatura 0, que
    es la de la compuerta; después, el orden de generación."""
    quedan: dict[tuple, list[dict]] = {}
    for e in sorted((e for e in ejemplos if not e["excluido"]), key=lambda e: e["temperatura"]):
        grupo = quedan.setdefault((e["agente"], e["caso"], e["rubrica"]), [])
        igual = next((q for q in grupo if q["conversacion"] == e["conversacion"]
                      and casi_identicas(q["respuesta"], e["respuesta"])), None)
        if igual:
            e["excluido"], e["igual_a"] = "casi_identica", igual["id"]
        else:
            grupo.append(e)
    return ejemplos
