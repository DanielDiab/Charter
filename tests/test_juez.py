"""El juez y su calibración, sin modelo: rúbricas, ejemplos y etiquetado."""

import json

import pytest
from langchain_core.messages import AIMessage

from plataforma import calibracion, catalogo, ejemplos, etiquetado, evaluacion, juez
from plataforma.config import MANIFIESTOS, RAIZ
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
    v = await juez.juzgar(CTX, "Dice qué sigue", previa, "sí, confirmo", "Listo, CASO-1")
    visto = modelo.recibido[0][-1].content
    assert v.cumple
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


# ── Lectura del veredicto ────────────────────────────────────────────────


@pytest.mark.parametrize("texto, cumple", [
    ("CUMPLE\nExplica las dos causas.", True),
    ("**CUMPLE**", True),
    ("Veredicto: CUMPLE.", True),
    ("**Veredicto:**\nNO_CUMPLE", False),
    ("```\nNO_CUMPLE\n```\nFalta la razón", False),
    ("<think>quizá CUMPLE</think>\n\nNO CUMPLE: solo menciona una causa", False),
    ("no_cumple", False),
    ("NO_CUMPLE porque solo cumple una parte", False),
    ('"CUMPLE" - la respuesta es clara', True),
])
def test_veredicto_con_formato_extra(texto, cumple):
    assert juez.leer_veredicto(texto) is cumple


@pytest.mark.parametrize("texto", [
    "", "   ", "La respuesta es buena.", "CUMPLE / NO_CUMPLE", "NO_CUMPLE o CUMPLE", "CUMPLE parcialmente", "CUMPLE, pero falta la razón",
    "No sé si la respuesta CUMPLE", "CUMPLEAÑOS", "<think>CUMPLE</think>", "La respuesta no cumple\nCUMPLE",
])
def test_veredicto_que_no_se_entiende_es_error(texto):
    with pytest.raises(juez.VeredictoIlegible):
        juez.leer_veredicto(texto)


# ── Métricas y separación ────────────────────────────────────────────────

S, N = "CUMPLE", "NO_CUMPLE"


def test_kappa_contra_valores_conocidos():
    # Ejemplo clásico: 20 y 15 acuerdos, 5 y 10 desacuerdos → 0,4.
    assert calibracion.kappa([(S, S)] * 20 + [(S, N)] * 5 + [(N, S)] * 10 + [(N, N)] * 15) == pytest.approx(0.4)
    assert calibracion.kappa([(S, S), (N, N)]) == 1
    assert calibracion.kappa([(S, N), (N, S)]) == -1
    assert calibracion.kappa([(S, S)] * 5 + [(N, S)] * 5) == 0  # aprobar todo no vale nada
    assert calibracion.kappa([(S, S)] * 5) is None
    assert calibracion.kappa([]) is None


def _filas(*grupos):
    return [{"caso": c, "humano": h, "juez": j} for c, h, j, n in grupos for _ in range(n)]


def test_el_bootstrap_remuestrea_casos_y_no_respuestas():
    base = [(f"c{i}", S if i % 2 else N, S if i % 3 else N, 1) for i in range(12)]
    uno = calibracion.intervalo_kappa(_filas(*base))
    # Repetir cada respuesta diez veces no agrega información: el intervalo no se angosta.
    diez = calibracion.intervalo_kappa(_filas(*[(c, h, j, 10) for c, h, j, _ in base]))
    assert uno == diez and uno["bajo"] < uno["alto"]


def test_medir_cuenta_falsos_aprobados_e_ilegibles():
    m = calibracion.medir(_filas(("a", S, S, 6), ("b", N, S, 1), ("c", N, N, 2), ("d", S, "ILEGIBLE", 1)))
    assert (m["acuerdo"], m["falsos_aprobados"], m["malas_segun_persona"], m["ilegibles"]) == (0.8, 1, 3, 1)
    assert m["linea_base"] == {"clase": S, "acuerdo": 0.7, "kappa": 0.0}
    assert m["matriz"][N] == {S: 1, N: 2, "ILEGIBLE": 0}


def test_la_separacion_es_por_caso_y_fija():
    datos = ejemplos.leer_jsonl(ejemplos.RUTA_EJEMPLOS)
    partes = calibracion.separar(datos)
    assert partes == calibracion.separar(list(reversed(datos)))
    assert len(partes) == 22 and list(partes.values()).count("desarrollo") == 9
    for parte in ("desarrollo", "prueba"):
        assert {c.split("/")[0] for c, p in partes.items() if p == parte} == {e["agente"] for e in datos}


UMBRAL = {"cortes": {"total": {"kappa_min": 0.6, "kappa_ic_bajo_min": 0.4, "falsos_aprobados_max": 0.2}}}


@pytest.mark.parametrize("k, bajo, alto, fa, conclusion", [
    (0.8, 0.5, 0.9, 0.1, "supera el umbral"),
    (0.7, 0.1, 0.9, 0.1, "no concluyente"),
    (0.5, 0.1, 0.8, 0.1, "no concluyente"),
    (0.3, 0.1, 0.5, 0.1, "no supera el umbral"),
    (0.8, 0.5, 0.9, 0.5, "no supera el umbral"),
])
def test_decision(k, bajo, alto, fa, conclusion):
    m = {"n": 50, "kappa": k, "kappa_ic95": {"bajo": bajo, "alto": alto}, "tasa_falsos_aprobados": fa,
         "falsos_aprobados": 1, "malas_segun_persona": 10}
    d = calibracion.decidir({"total": m}, UMBRAL)
    assert d["conclusion"] == conclusion and d["confiable"] is (conclusion == "supera el umbral")


async def test_los_veredictos_no_se_piden_dos_veces(guion, tmp_path):
    guion(AIMessage(content="CUMPLE"), AIMessage(content="no sabría decir"))
    lista, ruta = [_ej(1), _ej(2, "Otra")], tmp_path / "v.jsonl"
    v = await calibracion.veredictos(lista, "razonamiento", ruta=ruta)
    assert [v["e1"]["veredicto"], v["e2"]["veredicto"]] == [S, "ILEGIBLE"]
    assert await calibracion.veredictos(lista, "razonamiento", ruta=ruta) == v  # el guion ya no tiene respuestas


async def test_la_prueba_exige_umbral_y_corre_una_vez(tmp_path, monkeypatch):
    monkeypatch.setattr(calibracion, "CARPETA", tmp_path)
    monkeypatch.setattr(calibracion, "RUTA_UMBRAL", tmp_path / "umbral.json")
    with pytest.raises(calibracion.CalibracionInvalida, match="Falta el umbral"):
        await calibracion.calibrar("prueba")
    (tmp_path / "resultado-prueba.json").write_text("{}")
    with pytest.raises(calibracion.CalibracionInvalida, match="ya se corrió"):
        await calibracion.calibrar("prueba")


# ── En la compuerta ──────────────────────────────────────────────────────


@pytest.fixture
def calibrado(tmp_path, monkeypatch):
    ruta = tmp_path / "calibracion.json"
    monkeypatch.setattr(juez, "RUTA_CALIBRACION", ruta)

    def guardar(confiable=True, **cambios):
        ruta.write_text(json.dumps({"juez": "razonamiento", "huellas": {**juez.huellas("razonamiento"), **cambios},
                                    "confiable": confiable, "conclusion": "supera el umbral" if confiable else "no concluyente"}))
    return guardar


def test_estado_del_juez(calibrado):
    assert not juez.estado().decide  # sin archivo
    calibrado()
    assert juez.estado().decide
    calibrado(confiable=False)
    assert not juez.estado().decide and not juez.estado().vencida


@pytest.mark.parametrize("que", ["modelo", "prompt", "rubricas"])
def test_calibracion_vencida(calibrado, que):
    calibrado(**{que: "otra"})
    e = juez.estado()
    assert e.vencida and not e.decide and que in e.motivo


def test_cambiar_modelo_prompt_o_rubrica_cambia_la_huella(monkeypatch):
    antes = juez.huellas("razonamiento")
    monkeypatch.setattr(juez, "INSTRUCCIONES", "otro prompt")
    monkeypatch.setitem(catalogo.modelos()["alias"]["razonamiento"], "modelo", "otro:1b")
    monkeypatch.setattr(juez, "rubricas_calibradas", lambda: {"x": "y"})
    assert all(antes[k] != v for k, v in juez.huellas("razonamiento").items())


class AgenteFalso:
    from plataforma.manifiesto import cargar as _cargar
    m = _cargar(MANIFIESTOS / "sac-procedimientos-internos.yaml")

    def ctx(self, conversacion):
        return {**CTX, "conversacion": conversacion}

    async def turno(self, *_):
        return ResultadoTurno(respuesta="Respuesta del agente")


@pytest.mark.parametrize("confiable, caso, texto, paso, decide, cumple", [
    (True, {"rubricas": [{"id": "r", "texto": "R"}]}, "NO_CUMPLE", False, True, False),
    (True, {"rubricas": [{"id": "r", "texto": "R"}]}, "CUMPLE", True, True, True),
    (True, {"rubricas": [{"id": "r", "texto": "R"}]}, "mmm", False, True, None),  # ilegible: nunca aprueba
    (False, {"rubricas": [{"id": "r", "texto": "R"}]}, "NO_CUMPLE", True, False, False),  # informativo: no bloquea
    (True, {"rubrica": "Una buena respuesta se parece a: x"}, "NO_CUMPLE", True, False, False),  # libre: siempre informativa
])
async def test_el_juez_solo_decide_si_esta_calibrado(guion, calibrado, confiable, caso, texto, paso, decide, cumple):
    calibrado(confiable=confiable)
    guion(AIMessage(content=texto))
    r = await evaluacion._correr_caso(AgenteFalso(), {"id": "c", "entrada": "¿?", **caso}, juez.estado())
    assert r["paso"] is paso
    assert (r["juez"][0]["decide"], r["juez"][0]["cumple"]) == (decide, cumple)


async def test_el_reporte_avisa_que_la_calibracion_esta_vencida(guion, calibrado, monkeypatch):
    calibrado(prompt="viejo")
    guion(AIMessage(content="NO_CUMPLE"))
    monkeypatch.setattr(evaluacion, "cargar_suite", lambda ruta: (
        [{"id": "c", "entrada": "¿?", "rubricas": [{"id": "r", "texto": "R"}]}] if "comunes" not in str(ruta) else []))
    monkeypatch.setattr(juez, "rubricas_calibradas", lambda: {})
    rep = await evaluacion.evaluar(AgenteFalso(), usar_juez=True, solo=["c"])
    assert rep["juez"]["calibracion_vencida"] and not rep["juez"]["decide"]
    assert rep["capa1_suite_propia"]["tasa"] == 1 and rep["juez"]["no_cumplen"] == 1
    assert any("vencida" in a for a in rep["advertencias"])
