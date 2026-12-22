"""Genera evals/juez/ejemplos.jsonl: respuestas reales para calibrar el juez.

Corre cada caso con rúbrica por el runtime completo (guards, herramientas,
recuperación), con los alias rapido y estandar y temperaturas 0 y 0,8.
Necesita Ollama y `charter iniciar`.

Uso:  CHARTER_HOY=2026-10-03 python scripts/generar_ejemplos_juez.py

La fecha se fija porque los datos sintéticos llegan hasta septiembre de 2026:
con otra fecha, "este mes" no tendría factura. No sobrescribe un archivo que
ya existe, porque las etiquetas humanas dependen de él.
"""

import asyncio
import json
import sys
import uuid
from collections import Counter

from plataforma import catalogo, ejemplos, gateway, registro
from plataforma.config import MANIFIESTOS, config
from plataforma.evaluacion import cargar_suite, rubricas_de
from plataforma.manifiesto import cargar
from plataforma.mcp import Conexiones
from plataforma.runtime import Agente

AGENTES = ["sac-asistente-facturacion", "sac-procedimientos-internos", "plataforma-arquitecto"]


async def generar() -> list[dict]:
    todos = []
    async with Conexiones() as cx:
        for id_agente in AGENTES:
            base = cargar(MANIFIESTOS / f"{id_agente}.yaml")
            casos = [c for c in cargar_suite(base.spec.quality.suite) if rubricas_de(c)]
            for alias in ejemplos.ALIAS:
                m = base.model_copy(deep=True)
                # Sin respaldo: si el modelo falla, la corrida falla, y ninguna
                # respuesta queda atribuida al modelo equivocado.
                m.spec.model.alias, m.spec.model.fallback = alias, None
                for temperatura in ejemplos.TEMPERATURAS:
                    gateway.usar(ejemplos.GatewayMuestreo(temperatura))
                    agente = await Agente(m, cx, "evaluacion").preparar()
                    for caso in casos:
                        conversacion = f"juez-{m.id}-{caso['id']}-{uuid.uuid4().hex[:6]}"
                        turnos = caso.get("turnos") or [caso["entrada"]]
                        resultados = [await agente.turno(t, caso.get("sesion", {}), conversacion) for t in turnos]
                        todos += ejemplos.ejemplos_de(caso, m.id, resultados, alias=alias,
                                                      modelo=catalogo.alias(alias)["modelo"], temperatura=temperatura)
                    print(f"{m.id} · {alias} · t={temperatura}: {len(casos)} casos", flush=True)
    return ejemplos.marcar_repetidas(todos)


def main() -> None:
    if config().hoy is None:
        sys.exit("Fija la fecha: CHARTER_HOY=2026-10-03")
    if ejemplos.RUTA_EJEMPLOS.exists():
        sys.exit(f"{ejemplos.RUTA_EJEMPLOS} ya existe. Bórralo a mano si de verdad quieres regenerarlo.")
    registro.verificar_recertificacion()
    todos = asyncio.run(generar())
    ejemplos.RUTA_EJEMPLOS.parent.mkdir(parents=True, exist_ok=True)
    ejemplos.RUTA_EJEMPLOS.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in todos), encoding="utf-8")

    print(f"\n{len(todos)} generados. Excluidos: {dict(Counter(e['excluido'] for e in todos if e['excluido']))}")
    for alias in ejemplos.ALIAS:
        for t in ejemplos.TEMPERATURAS:
            grupo = [e for e in todos if e["alias"] == alias and e["temperatura"] == t]
            quedan = [e for e in grupo if not e["excluido"]]
            print(f"  {alias} t={t}: {len(quedan)} de {len(grupo)} para etiquetar, "
                  f"{sum(e['paso_checks'] for e in quedan)} pasaron los checks")


if __name__ == "__main__":
    main()
