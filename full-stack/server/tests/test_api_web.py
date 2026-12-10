import json
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from apps import api
from apps.data_mcp import crear_servidor
from modules.data_plane.application.obtener_evidencia import filtrar_evidencia
from modules.data_plane.domain.evidencia import DatoMercado, ResultadoEvidencia
from modules.engine.application.analista import ProveedorNoDisponible
from modules.engine.application.auditor import Auditor
from modules.engine.infrastructure import herramientas_mcp
from modules.engine.infrastructure.a2a_auditor import crear_app_auditor
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from test_analista import PronosticadorGuionado, borrador, solicitud

TOKEN = "token-de-prueba"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
PETICION = solicitud().model_dump(mode="json", exclude={"run_id", "banco"})


def leer_sse(respuesta):
    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/event-stream")
    assert respuesta.headers["x-accel-buffering"] == "no"
    return [
        (linea.splitlines()[0][7:], json.loads(linea.splitlines()[1][6:]))
        for linea in respuesta.text.strip().split("\n\n") if linea.startswith("event: ")
    ]


def test_servir_interfaz_y_evaluacion_real():
    with TestClient(api.crear_app()) as cliente:
        pagina = cliente.get("/")
        assert pagina.status_code == 200
        assert "/assets/app.js" in pagina.text
        assert "frame-ancestors 'none'" in pagina.headers["content-security-policy"]
        assert cliente.get("/assets/app.js").status_code == 200
        assert cliente.get("/assets/.env").status_code == 404
        reportes = cliente.get("/api/evaluacion").json()
        assert reportes["antes"]["resumen"]["analista"]["brier_medio"] == 0.535
        assert reportes["despues"]["resumen"]["analista"]["acierto_direccion"] == 0.8
        assert len(reportes["despues"]["reuniones"]) == 15


def test_archivo_reproduce_traza_e_impacto_sin_ejecutar_motor():
    async def prohibido(*args):
        raise AssertionError("La reproducción no debe ejecutar el coordinador.")

    with TestClient(api.crear_app(ejecutar=prohibido)) as cliente:
        eventos = leer_sse(cliente.get("/api/archivo"))
        assert eventos[0][1]["modo"] == "archivo"
        traza = [datos for nombre, datos in eventos if nombre == "traza"]
        assert [evento["secuencia"] for evento in traza] == list(range(6))
        assert len(traza[1]["datos"]["registros"]) == 4
        assert eventos[-1][1]["propuesta"]["impacto_esperado"]["impacto_monetario"] == 66625
        assert eventos[-1][1]["estado"] == "con_observaciones"
        assert cliente.post("/api/previsiones", json=PETICION).status_code == 503


def test_vivo_con_mcp_real_y_auditor_a2a():
    class Modelo(PronosticadorGuionado):
        async def cerrar(self):
            pass

    async def ejecutar(peticion, emitir, url):
        async with HerramientasMCP() as herramientas:
            auditor = crear_app_auditor(Auditor(herramientas), url)
            transporte = httpx.ASGITransport(app=auditor)

            def cliente_a2a(base):
                return ClienteAuditorA2A(base, transporte=transporte)

            with patch.object(api, "crear_pronosticador", return_value=modelo):
                with patch.object(api, "ClienteAuditorA2A", cliente_a2a):
                    return await api.ejecutar_live(peticion, emitir, url)

    ClienteAuditorA2A = api.ClienteAuditorA2A
    modelo = Modelo(borrador({0: 0.6, -25: 0.4}))
    with TestClient(api.crear_app(ejecutar=ejecutar, token=TOKEN)) as cliente:
        assert cliente.post("/api/previsiones", json=PETICION).status_code == 401
        corte_sin_zona = {**PETICION, "as_of": "2026-12-08T19:00:00"}
        assert cliente.post("/api/previsiones", headers=HEADERS, json=corte_sin_zona).status_code == 422
        eventos = leer_sse(cliente.post("/api/previsiones", headers=HEADERS, json=PETICION))

    inicio = eventos[0][1]
    assert inicio["modo"] == "vivo"
    traza = [datos for nombre, datos in eventos if nombre == "traza"]
    assert all(evento["run_id"] == inicio["solicitud"]["run_id"] for evento in traza)
    assert [evento["secuencia"] for evento in traza] == list(range(len(traza)))
    assert len(next(e["datos"]["registros"] for e in traza if e["tipo"] == "evidencia")) == 4
    assert any(e["tipo"] == "dictamen" and e["datos"]["protocolo_ms"] is not None for e in traza)
    resultado = eventos[-1][1]
    assert resultado["estado"] == "aprobado"
    assert resultado["dictamen"]["verificaciones"][0]["estado"] == "verificada"
    assert resultado["propuesta"]["impacto_esperado"]["impacto_monetario"] == 65000.0


def test_error_sse_oculta_detalles_privados_y_libera_cupo():
    async def modelo_caido(*args):
        raise ProveedorNoDisponible("detalle-privado")

    with TestClient(api.crear_app(ejecutar=modelo_caido, token=TOKEN)) as cliente:
        for _ in range(2):
            respuesta = cliente.post("/api/previsiones", headers=HEADERS, json=PETICION)
            assert "detalle-privado" not in respuesta.text
            eventos = leer_sse(respuesta)
            assert eventos[-1][1]["tipo"] == "error"
            assert not any(nombre == "final" for nombre, _ in eventos)


@pytest.mark.parametrize("mercado_disponible", [True, False])
def test_hibrido_reenvia_evidencia_y_degrada_si_falta_mercado(mercado_disponible):
    class Modelo(PronosticadorGuionado):
        async def cerrar(self):
            pass

    cita = {
        "source_id": "polymarket-demo-no-change", "indicador": "Probabilidad de mantener",
        "periodo": PETICION["fecha_reunion"], "unidad": "%", "valor": 60.0,
        "base_comparacion": "probabilidad_implicita", "desestacionalizado": False,
    }
    escenarios = {0: .6, -25: .4}
    propuesta = (
        borrador(escenarios, referencias=[cita["source_id"]], cifras=[cita])
        if mercado_disponible else borrador(escenarios)
    )
    modelo = Modelo(propuesta)
    aviso = ("Polymarket: lectura histórica." if mercado_disponible
             else "Polymarket: fuente no disponible.")

    class Mercado:
        def consultar(self, corte):
            assert corte.as_of.isoformat() == PETICION["as_of"]
            if not mercado_disponible:
                return ResultadoEvidencia("Fed", corte.fecha_reunion, corte.as_of, [], [aviso])
            dato = DatoMercado(
                **cita, fecha_publicacion=corte.as_of - timedelta(seconds=1),
                url="https://polymarket.com/event/demo", localizador="Contrato «No change»",
            )
            futuro = replace(dato, source_id="polymarket-futuro",
                             fecha_publicacion=corte.as_of + timedelta(seconds=1))
            return ResultadoEvidencia("Fed", corte.fecha_reunion, corte.as_of, [dato, futuro], [aviso])

    async def ejecutar(peticion, emitir, url):
        async with HerramientasMCP() as mcp:
            auditor = crear_app_auditor(Auditor(mcp), url)
            transporte = httpx.ASGITransport(app=auditor)
            with patch.object(api, "ClienteAuditorA2A", side_effect=lambda base: cliente_a2a(
                base, transporte=transporte
            )):
                return await api.ejecutar_live(peticion, emitir, url)

    cliente_a2a = api.ClienteAuditorA2A
    with (
        patch.object(api, "crear_pronosticador", return_value=modelo),
        patch.object(herramientas_mcp, "servidor_stdio", side_effect=lambda: crear_servidor(mercado=Mercado())),
        patch("apps.data_mcp.consultar_fuentes_fed", side_effect=lambda consulta, _: filtrar_evidencia(consulta, [])),
        TestClient(api.crear_app(ejecutar=ejecutar, token=TOKEN)) as cliente,
    ):
        eventos = leer_sse(cliente.post("/api/previsiones", headers=HEADERS, json={**PETICION, "modo": "hibrido"}))

    evidencia = next(datos["datos"] for nombre, datos in eventos
                     if nombre == "traza" and datos["tipo"] == "evidencia")
    mercados = [registro for registro in evidencia["registros"] if registro["tipo"] == "mercado"]
    assert evidencia["avisos_mercado"] == [aviso]
    assert "mercado" not in [datos["tipo"] for nombre, datos in eventos if nombre == "traza"]
    resultado = eventos[-1][1]
    assert resultado["estado"] == "aprobado"
    assert resultado["dictamen"]["verificaciones"][0]["estado"] == "verificada"
    if mercado_disponible:
        assert [registro["source_id"] for registro in mercados] == [cita["source_id"]]
        assert mercados[0]["valor"] == 60
        assert mercados[0]["localizador"] == "Contrato «No change»"
        assert resultado["propuesta"]["referencias"] == [cita["source_id"]]
    else:
        assert not mercados
        assert resultado["propuesta"]["impacto_esperado"]["impacto_monetario"] == 65000


def test_directo_entrega_eventos_antes_del_final_y_cancela_al_desconectar():
    import asyncio

    async def probar():
        esperando = asyncio.Event()
        cancelado = asyncio.Event()
        desconectar = asyncio.Event()

        async def ejecutar(peticion, emitir, url):
            from modules.engine.domain.eventos import Evento, instante_utc

            try:
                await emitir(Evento(run_id=peticion.run_id, secuencia=0,
                                    tipo="solicitud", instante=instante_utc()))
                await asyncio.Future()
            finally:
                cancelado.set()

        app = api.crear_app(ejecutar=ejecutar, token=TOKEN)
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "method": "POST", "path": "/api/previsiones", "query_string": b"",
            "headers": [(b"authorization", HEADERS["Authorization"].encode())],
        }
        solicitud_enviada = False

        async def recibir():
            nonlocal solicitud_enviada
            if not solicitud_enviada:
                solicitud_enviada = True
                return {"type": "http.request", "body": json.dumps(PETICION).encode()}
            await desconectar.wait()
            return {"type": "http.disconnect"}

        async def enviar(mensaje):
            if mensaje.get("body", b"").startswith(b"event: traza"):
                esperando.set()

        async with asyncio.timeout(3):
            stream = asyncio.create_task(app(scope, recibir, enviar))
            try:
                await esperando.wait()
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://test") as cliente:
                    respuesta = await cliente.post("/api/previsiones", headers=HEADERS, json=PETICION)
                    assert respuesta.status_code == 429
            finally:
                desconectar.set()
                await stream
            assert cancelado.is_set()

    asyncio.run(probar())
