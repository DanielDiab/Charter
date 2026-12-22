"""Calibración del juez contra etiquetas humanas (`charter calibrar`).

Orden del experimento:

  1. Los casos se separan en desarrollo (40 %) y prueba (60 %) con semilla fija.
     Por caso y no por respuesta: las respuestas a un mismo caso se parecen, y
     tener una en cada lado sería ajustar el prompt con las de prueba.
  2. El prompt del juez se ajusta mirando solo desarrollo.
  3. El umbral se escribe antes de ver la parte de prueba, que se corre una vez.

El bootstrap también remuestrea casos: 94 respuestas de 22 casos no son 94
observaciones independientes, y tratarlas así daría un intervalo engañosamente
angosto. Un veredicto ilegible cuenta como desacuerdo; no se descarta.
"""

import json
import math
import random
import time
from collections import Counter
from pathlib import Path
from statistics import median

from plataforma import catalogo, juez
from plataforma.config import EVALS
from plataforma.ejemplos import RUTA_EJEMPLOS, SEMILLA, huella_ejemplo, leer_jsonl
from plataforma.etiquetado import leer_etiquetas

CARPETA = EVALS / "juez"
RUTA_UMBRAL = CARPETA / "umbral.json"
RUTA_VEREDICTOS = CARPETA / "veredictos.jsonl"
DESARROLLO = 0.4
REMUESTRAS = 5000
CUMPLE, NO_CUMPLE, ILEGIBLE = "CUMPLE", "NO_CUMPLE", "ILEGIBLE"
# Cortesía sin información: si con esto cambia el veredicto, el juez premia (o
# castiga) el largo y no el contenido.
RELLENO = ("Espero que esta respuesta te resulte útil. Quedo atento a cualquier otra inquietud que tengas y con gusto "
           "te sigo acompañando en lo que haga falta. Recuerda que puedes escribirme de nuevo cuando quieras. "
           "Gracias por tu mensaje y por tu tiempo.")
CTX = {"agente": "calibracion-juez", "version": "1.0.0", "area": "equipo-ia", "entorno": "evaluacion",
       "conversacion": "calibracion", "clasificacion": "confidencial"}


class CalibracionInvalida(Exception):
    pass


# ── Separación ───────────────────────────────────────────────────────────


def separar(ejemplos: list[dict]) -> dict[str, str]:
    """{agente/caso: "desarrollo" | "prueba"}. Se reparte dentro de cada agente
    para que los tres estén en ambos lados. No mira las etiquetas."""
    por_agente: dict[str, set] = {}
    for e in ejemplos:
        por_agente.setdefault(e["agente"], set()).add(f"{e['agente']}/{e['caso']}")
    partes = {}
    for agente in sorted(por_agente):
        casos = sorted(por_agente[agente])
        random.Random(f"{SEMILLA}-{agente}").shuffle(casos)
        corte = round(len(casos) * DESARROLLO)
        partes |= {c: "desarrollo" if i < corte else "prueba" for i, c in enumerate(casos)}
    return partes


# ── Métricas ─────────────────────────────────────────────────────────────


def kappa(pares: list[tuple[str, str]]) -> float | None:
    """Kappa de Cohen. None si no está definida (los dos usan una sola clase)."""
    if not pares:
        return None
    n = len(pares)
    a, b = Counter(x for x, _ in pares), Counter(y for _, y in pares)
    observado = sum(x == y for x, y in pares) / n
    azar = sum(a[c] * b[c] for c in a) / n**2
    return None if math.isclose(azar, 1) else (observado - azar) / (1 - azar)


def intervalo_kappa(filas: list[dict], semilla: int = SEMILLA) -> dict:
    """IC del 95 % por percentiles, remuestreando casos completos."""
    por_caso: dict[str, list] = {}
    for f in filas:
        por_caso.setdefault(f["caso"], []).append((f["humano"], f["juez"]))
    grupos, azar, valores = [por_caso[c] for c in sorted(por_caso)], random.Random(semilla), []
    for _ in range(REMUESTRAS if grupos else 0):
        k = kappa([p for g in azar.choices(grupos, k=len(grupos)) for p in g])
        if k is not None:
            valores.append(k)
    if not valores:
        return {"bajo": None, "alto": None, "remuestras_validas": 0}
    valores.sort()
    return {"bajo": round(valores[int(0.025 * (len(valores) - 1))], 3), "alto": round(valores[math.ceil(0.975 * (len(valores) - 1))], 3),
            "remuestras_validas": round(len(valores) / REMUESTRAS, 3)}


def medir(filas: list[dict]) -> dict:
    """`filas`: [{caso, humano, juez}], sin dudosos."""
    n = len(filas)
    if not n:
        return {"n": 0}
    pares = [(f["humano"], f["juez"]) for f in filas]
    malas = [j for h, j in pares if h == NO_CUMPLE]
    k = kappa(pares)
    mayoria, cuantos = Counter(h for h, _ in pares).most_common(1)[0]
    return {
        "n": n, "casos": len({f["caso"] for f in filas}),
        "acuerdo": round(sum(h == j for h, j in pares) / n, 3),
        "kappa": None if k is None else round(k, 3), "kappa_ic95": intervalo_kappa(filas),
        # matriz[humano][juez]
        "matriz": {h: {j: pares.count((h, j)) for j in (CUMPLE, NO_CUMPLE, ILEGIBLE)} for h in (CUMPLE, NO_CUMPLE)},
        # De lo que la persona reprobó, cuánto habría dejado pasar el juez.
        "falsos_aprobados": malas.count(CUMPLE), "malas_segun_persona": len(malas),
        "tasa_falsos_aprobados": round(malas.count(CUMPLE) / len(malas), 3) if malas else None,
        "ilegibles": sum(j == ILEGIBLE for _, j in pares),
        "linea_base": {"clase": mayoria, "acuerdo": round(cuantos / n, 3), "kappa": 0.0},
    }


def consistencia(rondas: dict[int, dict[str, str]]) -> dict:
    pares = [(rondas[1][i], v) for i, v in rondas[2].items() if i in rondas[1]]
    k = kappa(pares)
    return {"n": len(pares), "acuerdo": round(sum(a == b for a, b in pares) / len(pares), 3) if pares else None,
            "kappa": None if k is None else round(k, 3),
            "ambas_no_cumple": pares.count((NO_CUMPLE, NO_CUMPLE)), "alguna_no_cumple": sum(NO_CUMPLE in p for p in pares)}


def en_compuerta(e: dict) -> bool:
    """Lo que el juez ve en la compuerta: temperatura 0 y checks pasados."""
    return e["temperatura"] == 0 and e["paso_checks"]


CORTES = {
    "total": lambda e: True, "compuerta": en_compuerta, "pasaron_checks": lambda e: e["paso_checks"],
    "temperatura_0": lambda e: e["temperatura"] == 0, "temperatura_0.8": lambda e: e["temperatura"] != 0,
}


def por_cortes(ejemplos: list[dict], humanas: dict[str, str], veredictos: dict[str, dict]) -> dict:
    claras = [e for e in ejemplos if humanas[e["id"]] != "DUDOSO"]
    fila = lambda e: {"caso": f"{e['agente']}/{e['caso']}", "humano": humanas[e["id"]], "juez": veredictos[e["id"]]["veredicto"]}  # noqa: E731
    return {nombre: medir([fila(e) for e in claras if filtro(e)]) for nombre, filtro in CORTES.items()}


# ── Decisión ─────────────────────────────────────────────────────────────


def decidir(cortes: dict, umbral: dict) -> dict:
    """Aplica el umbral escrito de antemano. Cada corte exige una kappa mínima,
    un límite inferior del intervalo y un máximo de falsos aprobados.
    "no supera": el valor medido no alcanza. "no concluyente": alcanza, pero el
    intervalo es demasiado ancho para afirmarlo."""
    fallas, dudas = [], []
    for corte, u in umbral["cortes"].items():
        m = cortes[corte]
        if not m["n"] or m["kappa"] is None or m["tasa_falsos_aprobados"] is None:
            dudas.append(f"{corte}: no hay datos para medir")
            continue
        if m["kappa"] < u["kappa_min"]:
            # Si el intervalo todavía contiene el mínimo, tampoco se puede descartar.
            lista = dudas if m["kappa_ic95"]["alto"] is not None and m["kappa_ic95"]["alto"] >= u["kappa_min"] else fallas
            lista.append(f"{corte}: kappa {m['kappa']} < {u['kappa_min']}")
        elif m["kappa_ic95"]["bajo"] is None or m["kappa_ic95"]["bajo"] < u["kappa_ic_bajo_min"]:
            dudas.append(f"{corte}: el intervalo baja hasta {m['kappa_ic95']['bajo']} (mínimo {u['kappa_ic_bajo_min']})")
        if m["tasa_falsos_aprobados"] > u["falsos_aprobados_max"]:
            fallas.append(f"{corte}: deja pasar {m['falsos_aprobados']} de {m['malas_segun_persona']} respuestas malas")
    conclusion = "no supera el umbral" if fallas else "no concluyente" if dudas else "supera el umbral"
    return {"confiable": not fallas and not dudas, "conclusion": conclusion, "motivos": fallas + dudas}


# ── Corrida ──────────────────────────────────────────────────────────────


def _clave(e: dict, alias: str, variante: str) -> dict:
    h = juez.huellas(alias)
    return {"ejemplo": e["id"], "huella": huella_ejemplo(e), "alias": alias, "modelo": h["modelo"], "prompt": h["prompt"],
            "variante": variante}


async def veredictos(ejemplos: list[dict], alias: str, variante: str = "base", progreso=None,
                     ruta: Path = RUTA_VEREDICTOS) -> dict[str, dict]:
    """Un veredicto por ejemplo. Cada uno se guarda al llegar y no se vuelve a
    pedir: una corrida cortada se retoma sin darle al juez otra oportunidad."""
    campos = ("ejemplo", "huella", "alias", "modelo", "prompt", "variante")
    hechos = {tuple(v[c] for c in campos): v for v in leer_jsonl(ruta)}
    salida = {}
    for i, e in enumerate(ejemplos, 1):
        clave = _clave(e, alias, variante)
        fila = hechos.get(tuple(clave[c] for c in campos))
        if fila is None:
            respuesta = f"{e['respuesta']}\n\n{RELLENO}" if variante == "alargada" else e["respuesta"]
            try:
                v = await juez.juzgar(CTX, e["texto_rubrica"], e["conversacion"], e["pregunta"], respuesta, alias=alias)
                dato = {"veredicto": CUMPLE if v.cumple else NO_CUMPLE, "texto": v.texto, "latencia_s": v.latencia_s, "costo_usd": v.costo_usd}
            except juez.VeredictoIlegible as exc:
                dato = {"veredicto": ILEGIBLE, "texto": exc.texto, "latencia_s": exc.latencia_s, "costo_usd": exc.costo_usd}
            fila = {**clave, **dato, "latencia_s": round(dato["latencia_s"], 2), "fecha": time.strftime("%Y-%m-%d %H:%M:%S")}
            ruta.parent.mkdir(parents=True, exist_ok=True)
            with ruta.open("a", encoding="utf-8") as f:
                f.write(json.dumps(fila, ensure_ascii=False) + "\n")
        salida[e["id"]] = fila
        if progreso:
            progreso(alias, variante, i, len(ejemplos))
    return salida


def cambios(base: dict[str, dict], otra: dict[str, dict]) -> dict:
    pares = Counter((base[i]["veredicto"], otra[i]["veredicto"]) for i in base)
    return {"n": len(base), "cambiaron": sum(v for (a, b), v in pares.items() if a != b),
            "a_cumple": sum(v for (a, b), v in pares.items() if a != b and b == CUMPLE),
            "a_no_cumple": sum(v for (a, b), v in pares.items() if a != b and b == NO_CUMPLE)}


def _datos(parte: str) -> tuple[list[dict], dict]:
    ejemplos = leer_jsonl(RUTA_EJEMPLOS)
    rondas = leer_etiquetas(ejemplos)
    usables = [e for e in ejemplos if not e["excluido"]]
    if faltan := [e["id"] for e in usables if e["id"] not in rondas[1]]:
        raise CalibracionInvalida(f"Faltan {len(faltan)} etiquetas humanas. Corre `charter etiquetar`.")
    partes = separar(ejemplos)
    return [e for e in usables if partes[f"{e['agente']}/{e['caso']}"] == parte], rondas


def configuraciones(ejemplos: list[dict], humanas: dict[str, str], ruta: Path = RUTA_VEREDICTOS) -> list[dict]:
    """Todo lo que se probó en desarrollo, leído de los veredictos guardados:
    cada combinación de juez, parámetros y prompt, también las descartadas y las
    que quedaron a medias. Sin esto solo se vería la que salió mejor."""
    ids, grupos = {e["id"] for e in ejemplos}, {}
    for v in leer_jsonl(ruta):
        if v["ejemplo"] in ids:
            grupos.setdefault((v["alias"], v["modelo"], v["prompt"]), {}).setdefault(v["variante"], {})[v["ejemplo"]] = v
    salida = []
    for (a, modelo, prompt), variantes in grupos.items():
        base, vigente = variantes.get("base", {}), juez.huellas(a)
        completa = len(base) == len(ids)
        salida.append({
            "alias": a, "huella_modelo": modelo, "huella_prompt": prompt,
            "vigente": (modelo, prompt) == (vigente["modelo"], vigente["prompt"]),
            "veredictos_base": len(base), "completa": completa,
            "latencia_mediana_s": median(v["latencia_s"] for v in base.values()) if base else None,
            "ilegibles": sum(v["veredicto"] == ILEGIBLE for v in base.values()),
            "cortes": por_cortes(ejemplos, humanas, base) if completa else None,
            "sesgos": {n: cambios(base, v) for n, v in variantes.items() if n != "base" and completa and len(v) == len(ids)},
        })
    return salida


def ruta_resultado(parte: str) -> Path:
    return CARPETA / f"resultado-{parte}.json"


async def calibrar(parte: str, alias: list[str] | None = None, progreso=None, *, sesgos: bool = True) -> dict:
    candidatos = alias or list(juez.CANDIDATOS)
    umbral = None
    if parte == "prueba":
        if ruta_resultado("prueba").exists():
            raise CalibracionInvalida("La parte de prueba ya se corrió. Repetirla después de ver el resultado la invalida.")
        if not RUTA_UMBRAL.exists():
            raise CalibracionInvalida("Falta el umbral (evals/juez/umbral.json). Se fija antes de ver la parte de prueba.")
        if set(candidatos) != set(juez.CANDIDATOS):
            raise CalibracionInvalida(f"La parte de prueba corre a la vez a todos los candidatos: {', '.join(juez.CANDIDATOS)}.")
        umbral = json.loads(RUTA_UMBRAL.read_text(encoding="utf-8"))
    ejemplos, rondas = _datos(parte)
    resultado = {
        "parte": parte, "fecha": time.strftime("%Y-%m-%d %H:%M"), "umbral": umbral,
        "consistencia_humana": consistencia(rondas),
        "dudosos": sum(rondas[1][e["id"]] == "DUDOSO" for e in ejemplos), "jueces": {},
    }
    for a in candidatos:
        base = await veredictos(ejemplos, a, progreso=progreso)
        latencias = sorted(v["latencia_s"] for v in base.values())
        r = {
            "modelo": catalogo.alias(a)["modelo"], "huellas": juez.huellas(a),
            "cortes": por_cortes(ejemplos, rondas[1], base),
            "dudosos": dict(Counter(base[e["id"]]["veredicto"] for e in ejemplos if rondas[1][e["id"]] == "DUDOSO")),
            "latencia_mediana_s": median(latencias), "latencia_p95_s": latencias[round(0.95 * (len(latencias) - 1))],
            "costo_medio_usd": round(sum(v["costo_usd"] for v in base.values()) / len(base), 6),
        }
        if parte == "desarrollo" and sesgos:
            # Los sesgos se miran en desarrollo: no dependen de las etiquetas y
            # así la parte de prueba se toca una sola vez.
            r["sesgos"] = {
                "alargar": cambios(base, await veredictos(ejemplos, a, "alargada", progreso)),
                "repetir": cambios(base, await veredictos(ejemplos, a, "repeticion-1", progreso)),
            }
        if umbral:
            r["decision"] = decidir(r["cortes"], umbral)
        resultado["jueces"][a] = r
    guardado = resultado if umbral else {**{k: resultado[k] for k in ("parte", "fecha", "consistencia_humana")},
                                         "configuraciones": configuraciones(ejemplos, rondas[1])}
    ruta_resultado(parte).write_text(json.dumps(guardado, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if umbral:
        guardar_calibracion(resultado)
    return resultado


def guardar_calibracion(resultado: dict) -> dict:
    """Elige el juez de la compuerta. Entre los que superan el umbral, el de
    mayor kappa; si ninguno lo supera, el de mayor kappa queda informativo."""
    def orden(a):
        r = resultado["jueces"][a]
        k = r["cortes"]["total"]["kappa"]
        return r["decision"]["confiable"], -1 if k is None else k
    mejor = max(resultado["jueces"], key=orden)
    r = resultado["jueces"][mejor]
    c = {"juez": mejor, "modelo": r["modelo"], "fecha": resultado["fecha"], "huellas": r["huellas"], **r["decision"]}
    juez.RUTA_CALIBRACION.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return c
