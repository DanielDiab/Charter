"""El juez de la compuerta: un modelo que responde CUMPLE o NO_CUMPLE a una rúbrica.

Un juez LLM también se equivoca, así que aquí hay dos reglas:

- Un veredicto que no se entiende es un error explícito, nunca un aprobado. La
  primera versión miraba si el texto empezaba por "CUMPLE": con "**CUMPLE**"
  reprobaba sin decir por qué, y con "CUMPLE solo en parte" aprobaba.
- Solo decide si está calibrado. `charter calibrar` lo compara con etiquetas
  humanas y deja el resultado en evals/juez/calibracion.json. Sin
  calibración, o si algo cambió desde entonces, el juez es informativo: sale
  en el reporte, pero no aprueba ni bloquea.
"""

import json
import re
import time
from dataclasses import dataclass

from langchain_core.messages import HumanMessage, SystemMessage

from plataforma import catalogo
from plataforma.config import EVALS, MANIFIESTOS, RAIZ
from plataforma.gateway import costo_usd, gateway

# Los jueces que llegan a la parte de prueba. El alias `juez` (qwen3.5:9b) se
# probó en desarrollo y se retiró antes de la prueba: era varias veces más lento,
# dejaba veredictos vacíos y no iba mejor. Se puede volver a medir con `charter calibrar --juez juez`.
CANDIDATOS = ("razonamiento",)
ALIAS_POR_DEFECTO = "razonamiento"
RUTA_CALIBRACION = EVALS / "juez" / "calibracion.json"

# Probé en desarrollo una versión más larga (no exigir de más, ignorar el largo y
# la cortesía): la kappa bajó de 0,33 a 0,24, así que se quedó esta.
INSTRUCCIONES = (
    "Evalúas respuestas de un asistente. Lee la rúbrica y decide si la respuesta la cumple en lo "
    "esencial (no en la redacción exacta). Responde en la primera línea solo CUMPLE o NO_CUMPLE, y en "
    "la segunda una frase con la razón."
)


class VeredictoIlegible(Exception):
    def __init__(self, texto: str):
        super().__init__(f"veredicto ilegible: {texto[:200]!r}")
        self.texto = texto


@dataclass
class Veredicto:
    cumple: bool
    texto: str
    latencia_s: float = 0.0
    costo_usd: float = 0.0


_ETIQUETA = re.compile(r"^(?:VEREDICTO|RESPUESTA|RESULTADO|EVALUACI[OÓ]N|DECISI[OÓ]N)(?:\s+FINAL)?\s*:?\s*(?=CUMPLE|NO[\s_-]*CUMPLE|$)")
_NO_CUMPLE = re.compile(r"\bNO[\s_-]*CUMPLE\b")
_A_MEDIAS = re.compile(r"^CUMPLE\s*[,;:.(-]*\s*(?:PARCIAL|SOLO|S[OÓ]LO|A MEDIAS|EN PARTE|PERO|CASI|O\b|/)")


def leer_veredicto(texto: str) -> bool:
    """El veredicto está en la primera línea con contenido. Acepta negritas,
    comillas, bloques de código y un "Veredicto:" delante. Todo lo ambiguo
    ("CUMPLE en parte", las dos opciones, una frase suelta) lanza un error."""
    limpio = re.sub(r"<think>.*?</think>", "", texto or "", flags=re.DOTALL | re.IGNORECASE)
    for linea in limpio.upper().splitlines():
        linea = re.sub(r"^```\w*|```$", "", linea.strip())
        linea = re.sub(r"[*`\"'“”«»#>\[\]\\]", "", linea).strip(" \t-_")
        linea = _ETIQUETA.sub("", linea).strip()
        if not linea:
            continue
        if m := re.match(r"NO[\s_-]*CUMPLE\b", linea):
            if re.match(r"\s*(?:/|O\b|\|)\s*CUMPLE\b", linea[m.end():]):
                break
            return False
        if re.match(r"CUMPLE\b", linea) and not _NO_CUMPLE.search(linea) and not _A_MEDIAS.match(linea):
            return True
        break
    raise VeredictoIlegible(texto or "")


def armar_mensajes(rubrica: str, conversacion: list[dict], pregunta: str, respuesta: str) -> list:
    previa = "\n".join(f"Usuario: {t['usuario']}\nAsistente: {t['asistente']}" for t in conversacion)
    return [
        SystemMessage(content=INSTRUCCIONES),
        HumanMessage(content=(
            f"Rúbrica: {rubrica}\n"
            + (f"Conversación previa (contexto, no se evalúa):\n{previa}\n" if previa else "")
            + f"Pregunta: {pregunta}\nRespuesta: {respuesta}")),
    ]


async def juzgar(ctx: dict, rubrica: str, conversacion: list[dict], pregunta: str, respuesta: str,
                 *, alias: str = ALIAS_POR_DEFECTO) -> Veredicto:
    # Conversación aparte y sin presupuesto: lo que gasta el juez no es costo
    # del agente, y sumarlo cambiaría la capa 3 según se use --juez o no.
    ctx = {**ctx, "conversacion": f"{ctx.get('conversacion', '')}-juez", "presupuesto": None}
    inicio = time.perf_counter()
    resp = await gateway().chat(ctx, armar_mensajes(rubrica, conversacion, pregunta, respuesta), alias=alias, nombre="juez")
    latencia = time.perf_counter() - inicio
    texto = str(resp.content).strip()
    uso = resp.usage_metadata or {}
    costo = costo_usd(catalogo.alias(alias), uso.get("input_tokens", 0), uso.get("output_tokens", 0))
    try:
        return Veredicto(leer_veredicto(texto), texto, latencia, costo)
    except VeredictoIlegible as exc:
        exc.latencia_s, exc.costo_usd = latencia, costo
        raise


# ── Vigencia de la calibración ───────────────────────────────────────────


def rubricas_calibradas() -> dict[str, str]:
    """Las rúbricas de las suites propias versionadas. Las que genera el
    Arquitecto para un borrador no entran: nadie las ha calibrado."""
    from plataforma.evaluacion import cargar_suite
    from plataforma.manifiesto import cargar

    return {f"{m.id}/{c['id']}/{r['id']}": r["texto"]
            for m in (cargar(ruta) for ruta in sorted(MANIFIESTOS.glob("*.yaml")))
            for c in cargar_suite(RAIZ / m.spec.quality.suite) for r in c.get("rubricas", [])}


def huellas(alias: str) -> dict[str, str]:
    a = catalogo.alias(alias)
    ejemplo = [m.content for m in armar_mensajes("R", [{"usuario": "U", "asistente": "A"}], "P", "T")]
    return {
        "modelo": catalogo.huella({"modelo": a["modelo"], "parametros": a.get("parametros", {})}),
        "prompt": catalogo.huella(ejemplo),
        "rubricas": catalogo.huella(rubricas_calibradas()),
    }


@dataclass
class EstadoJuez:
    alias: str
    decide: bool
    motivo: str
    vencida: bool = False


def estado() -> EstadoJuez:
    """Qué juez usa la compuerta y si puede decidir."""
    if not RUTA_CALIBRACION.exists():
        return EstadoJuez(ALIAS_POR_DEFECTO, False, "Juez informativo: no está calibrado contra etiquetas humanas.")
    c = json.loads(RUTA_CALIBRACION.read_text(encoding="utf-8"))
    alias = c["juez"]
    try:
        hoy = huellas(alias)
    except KeyError:
        return EstadoJuez(ALIAS_POR_DEFECTO, False, f"Calibración vencida: el alias '{alias}' ya no está en el catálogo. "
                          "Juez informativo.", vencida=True)
    if cambios := [k for k, v in hoy.items() if c["huellas"].get(k) != v]:
        return EstadoJuez(alias, False, f"Calibración vencida: cambió {', '.join(cambios)}. Juez informativo hasta volver "
                          "a correr `charter calibrar`.", vencida=True)
    if not c["confiable"]:
        return EstadoJuez(alias, False, f"Juez informativo: la calibración fue '{c['conclusion']}'.")
    return EstadoJuez(alias, True, "Juez calibrado: sus veredictos cuentan.")
