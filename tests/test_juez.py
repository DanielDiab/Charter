"""El juez y su calibración, sin modelo: rúbricas, ejemplos y etiquetado."""

import pytest
from langchain_core.messages import AIMessage

from plataforma import ejemplos, etiquetado, evaluacion
from plataforma.config import RAIZ
from plataforma.runtime import ResultadoTurno

SUITES = ["sac-facturacion", "sac-procedimientos", "plataforma-arquitecto"]
CTX = {"agente": "a-b", "version": "1.0.0", "area": "x", "entorno": "evaluacion", "conversacion": "c"}


def _ej(i, respuesta="Una respuesta", temperatura=0, **extra):
    return {"id": f"e{i}", "agente": "x", "caso": "c", "rubrica": "r", "texto_rubrica": "Rúbrica", "conversacion": [],
            "pregunta": "¿?", "respuesta": respuesta, "temperatura": temperatura, "excluido": None, "igual_a": None, **extra}


# ── Rúbricas ─────────────────────────────────────────────────────────────


def test_las_rubricas_aprobadas_estan_en_las_suites():
    casos = [c for s in SUITES for c in evaluacion.cargar_suite(RAIZ / "evals" / f"{s}.yaml") if evaluacion.rubricas_de(c)]
    rubricas = [(c["id"], r["id"]) for c in casos for r in evaluacion.rubricas_de(c)]
    assert len(casos) == 22
    assert len(rubricas) == len(set(rubricas)) == 24


@pytest.mark.parametrize("respuesta, pasa", [
    ("Escala si pide un acuerdo de pago, un descuento o un cambio de titular.", True),
    ("Por reclamaciones, reconexiones o si quiere hablar con una persona.", True),
    ("Solo por un descuento, una rebaja o por acuerdos de pago.", False),  # descuento y rebaja son la misma idea
])
def test_cuando_escalar_cuenta_situaciones_distintas(respuesta, pasa):
    caso = next(c for c in evaluacion.cargar_suite("evals/sac-procedimientos.yaml") if c["id"] == "cuando-escalar")
    r = ResultadoTurno(respuesta=respuesta, herramientas=["conocimiento/buscar_conocimiento"])
    assert (evaluacion.verificar(caso, [r]) == []) is pasa


async def test_el_juez_recibe_la_conversacion_completa(guion):
    modelo = guion(AIMessage(content="CUMPLE\nporque sí"))
    previa = evaluacion.armar_conversacion(["Ábreme un caso", "sí, confirmo"], ["¿Confirmas?", "Listo, CASO-1"])
    ok, _ = await evaluacion.juzgar(CTX, "Dice qué sigue", previa, "sí, confirmo", "Listo, CASO-1")
    visto = modelo.recibido[0][-1].content
    assert ok
    assert "Ábreme un caso" in visto and "¿Confirmas?" in visto
    assert visto.count("CASO-1") == 1  # la respuesta evaluada no se repite como contexto


# ── Ejemplos ─────────────────────────────────────────────────────────────


def test_texto_fijo_y_guards_no_se_etiquetan():
    normal, datos = {"texto": "x"}, {"texto": "x", "evalua": "datos_del_caso"}
    retenida = ResultadoTurno(respuesta="¿Confirmas?", pendiente="soporte/crear_caso", texto_plataforma=True)
    assert evaluacion.exclusion(normal, ResultadoTurno(respuesta="hola")) is None
    assert evaluacion.exclusion(normal, retenida) == "texto_fijo"
    assert evaluacion.exclusion(datos, retenida) is None
    assert evaluacion.exclusion(normal, ResultadoTurno(guard_salida=[{"motivo": "promesas"}])) == "bloqueada_por_guard"
    assert evaluacion.exclusion(normal, ResultadoTurno(guard_salida=[{"motivo": "reintento"}])) is None


def test_casi_identicas_respeta_cifras_y_negaciones():
    base = "Puedes pedirle el NIT al cliente por el chat para consultar los datos de su factura de energía de septiembre de 2026"
    assert ejemplos.casi_identicas(base, base + ".")
    assert not ejemplos.casi_identicas(base, "No " + base)
    assert not ejemplos.casi_identicas(base, base.replace("2026", "2025"))


def test_de_las_repetidas_queda_la_de_temperatura_cero():
    a, b, c = _ej(1, "Hola, son 5 pesos", 0.8), _ej(2, "Hola, son 5 pesos.", 0), _ej(3, "Otra cosa distinta", 0)
    ejemplos.marcar_repetidas([a, b, c])
    assert (a["excluido"], a["igual_a"]) == ("casi_identica", "e2")
    assert b["excluido"] is None and c["excluido"] is None


async def test_la_temperatura_solo_cambia_para_el_agente():
    from tests.conftest import ModeloGuionado

    pedidas = []

    def fabrica(nombre, a):
        pedidas.append(a["parametros"]["temperatura"])
        return ModeloGuionado([AIMessage(content="x")])

    g = ejemplos.GatewayMuestreo(0.8, fabrica)
    await g.chat(CTX, [], alias="rapido", nombre="agente")
    await g.chat(CTX, [], alias="rapido", nombre="guard_alcance")
    assert pedidas == [0.8, 0]


# ── Etiquetado ───────────────────────────────────────────────────────────


def _sesion(lista, teclas, ruta):
    vistos, cola = [], iter(teclas)
    fin = etiquetado.etiquetar(lista, lambda e, i, n, ronda: vistos.append((ronda, e["id"])), lambda: next(cola), ruta=ruta)
    return fin, vistos


def test_etiquetar_guarda_cada_respuesta_y_retoma(tmp_path):
    lista, ruta = [_ej(i, f"Respuesta {i}") for i in range(30)], tmp_path / "etiquetas.jsonl"
    fin, vistos = _sesion(lista, "cnds", ruta)
    assert not fin and len(ejemplos.leer_jsonl(ruta)) == 3
    fin, siguientes = _sesion(lista, "c" * 27 + "n" * 20, ruta)
    assert fin
    assert siguientes[0] == vistos[3]  # sigue justo donde iba
    ronda1 = [i for r, i in vistos[:3] + siguientes if r == 1]
    assert sorted(ronda1) == sorted(e["id"] for e in lista)
    etiquetas = etiquetado.leer_etiquetas(lista, ruta)
    assert len(etiquetas[1]) == 30 and len(etiquetas[2]) == 20
    assert list(etiquetas[1].values())[:3] == ["CUMPLE", "NO_CUMPLE", "DUDOSO"]
    assert _sesion(lista, "", ruta) == (True, [])


def test_atras_corrige_y_las_teclas_desconocidas_se_ignoran(tmp_path):
    lista, ruta = [_ej(i, f"Respuesta {i}") for i in range(3)], tmp_path / "e.jsonl"
    _, vistos = _sesion(lista, "acx?ans", ruta)
    primero = vistos[0][1]
    assert [i for _, i in vistos] == [primero, primero, vistos[2][1], primero, vistos[2][1]]
    assert etiquetado.leer_etiquetas(lista, ruta)[1] == {primero: "NO_CUMPLE"}


def test_no_se_muestran_excluidos_y_una_respuesta_cambiada_se_detecta(tmp_path):
    lista, ruta = [_ej(1), _ej(2, excluido="texto_fijo")], tmp_path / "e.jsonl"
    _, vistos = _sesion(lista, "cc", ruta)
    assert {i for _, i in vistos} == {"e1"}
    lista[0]["respuesta"] = "Otro texto"
    with pytest.raises(etiquetado.EtiquetasDesactualizadas):
        etiquetado.leer_etiquetas(lista, ruta)
