from datetime import timedelta
from time import perf_counter
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient

from apps import api
from apps.api.ejecuciones import SolicitudesRecientes, resumen_medicion
from modules.engine.application.coordinador import ResultadoFlujo
from modules.engine.domain.uso_modelo import LlamadaModelo
from modules.engine.infrastructure.cuota import Cuota
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from tests.test_analista import solicitud
from test_api_web import HEADERS, PETICION, TOKEN, leer_sse


def test_reenvio_y_cuota_sobreviven_a_crear_otra_app(tmp_path):
    archivo = tmp_path / "estado.sqlite3"
    archivo_demo = api.leer_json(api.ARCHIVO)
    resultado = ResultadoFlujo(
        propuesta=archivo_demo["propuesta"], dictamen=archivo_demo["dictamen"],
        estado="con_observaciones", rondas=1,
    )
    ejecutar = AsyncMock(return_value=resultado)
    headers = {**HEADERS, "Idempotency-Key": "identificador-cliente-reintentable"}

    def crear():
        return api.crear_app(token=TOKEN, solicitudes=SolicitudesRecientes(archivo), ejecutar=ejecutar)

    with TestClient(crear()) as cliente:
        final = leer_sse(cliente.post("/api/previsiones", json=PETICION, headers=headers))[-1]
        assert final[0] == "final"
    Cuota(archivo, 1, 3).reservar("gemini")
    with TestClient(crear()) as cliente:
        assert cliente.post("/api/previsiones", json=PETICION, headers=headers).status_code == 409
        assert cliente.post("/api/previsiones", json=PETICION).status_code == 401
    assert ejecutar.await_count == 1
    assert Cuota(archivo, 1, 3).usadas("gemini") == (1, 1)


async def comprobar_cache():
    consulta = solicitud()
    compra = api.EvidenciaParaWeb()
    respuesta = type("Evidencia", (), {"evidencia": []})()
    with patch.object(HerramientasMCP, "obtener_evidencia", new_callable=AsyncMock,
                      return_value=respuesta) as consulta_mcp:
        assert await compra.obtener_evidencia(consulta) is respuesta
        assert not compra.reutilizada
        assert await compra.obtener_evidencia(consulta) is respuesta
        assert compra.reutilizada
        await compra.obtener_evidencia(consulta.model_copy(update={"as_of": consulta.as_of - timedelta(seconds=1)}))
        assert not compra.reutilizada
        assert consulta_mcp.await_count == 2


def test_cache_distingue_cortes():
    import asyncio
    asyncio.run(comprobar_cache())


def test_consumo_cuenta_reintentos_y_no_estima_si_falta_uso():
    medida = LlamadaModelo(modelo="gemini/x", duracion_ms=100, tokens_entrada=2000, tokens_salida=1000)
    desconocida = LlamadaModelo(modelo="gemini/x", duracion_ms=50)
    datos = resumen_medicion([desconocida, medida], [[medida]], 1, perf_counter(), {"gemini/x": (1, 2)})
    assert datos["llamadas_analista"] == 2
    assert datos["llamadas_auditor"] == 1
    assert datos["reintentos"] == 1
    assert datos["llamadas_sin_tokens"] == 1
    assert datos["tokens_entrada"] == 4000 and datos["tokens_salida"] == 2000
    assert datos["coste_estimado_usd"] is None
    parametros = resumen_medicion([medida], [[medida]], 0, perf_counter(), {"gemini/x": (1, 2)})
    assert parametros["coste_estimado_usd"] == .008


def test_prevision_auditada_reutiliza_llm_y_recalcula_solo_cartera(tmp_path):
    verificar_reutilizacion_auditada(tmp_path)


def verificar_reutilizacion_auditada(tmp_path):
    import httpx
    from apps.data_mcp import crear_servidor
    from apps.api.ejecuciones import PrevisionesAuditadas
    from modules.engine.application.auditor import Auditor
    from modules.engine.infrastructure import herramientas_mcp
    from modules.engine.infrastructure.a2a_auditor import crear_app_auditor
    from tests.test_analista import PronosticadorGuionado, borrador

    class Modelo(PronosticadorGuionado):
        nombre = "gemini/guionado"

        async def cerrar(self):
            pass

    modelo = Modelo(borrador({0: .6, -25: .4}), borrador({0: .6, -25: .4}))
    cliente_a2a = api.ClienteAuditorA2A
    archivo = tmp_path / "previsiones.sqlite3"

    async def ejecutar(peticion, emitir, url):
        # Se crea un objeto nuevo por vez para probar que el resultado vive en la base de datos.
        cache = PrevisionesAuditadas(archivo)
        async with HerramientasMCP() as mcp:
            transporte = httpx.ASGITransport(app=crear_app_auditor(Auditor(mcp), url))
            with patch.object(api, "ClienteAuditorA2A", side_effect=lambda base: cliente_a2a(base, transporte=transporte)):
                return await api.ejecutar_live(peticion, emitir, url, cache=cache, revision="ensayo")

    with (
        patch.object(api, "crear_pronosticador", return_value=modelo),
        patch.object(herramientas_mcp, "servidor_stdio", side_effect=crear_servidor),
        TestClient(api.crear_app(token=TOKEN, ejecutar=ejecutar)) as cliente,
    ):
        primera = leer_sse(cliente.post("/api/previsiones", json=PETICION, headers=HEADERS))[-1][1]
        nueva = {**PETICION, "cartera": {**PETICION["cartera"], "valor_mercado": 20_000_000}}
        eventos = leer_sse(cliente.post("/api/previsiones", json=nueva, headers=HEADERS))
        segunda = eventos[-1][1]
        otro_corte = {**PETICION, "as_of": "2026-12-08T18:59:00+01:00"}
        tercera = leer_sse(cliente.post("/api/previsiones", json=otro_corte, headers=HEADERS))[-1][1]

    assert len(modelo.llamadas) == 2
    assert segunda["run_id_auditado"] == primera["dictamen"]["run_id"]
    assert ninguna_llamada(segunda)
    assert not any(nombre == "traza" and datos["tipo"] in {"propuesta", "dictamen"} for nombre, datos in eventos)
    assert primera["propuesta"]["impacto_esperado"]["impacto_monetario"] == 65_000
    assert segunda["propuesta"]["impacto_esperado"]["impacto_monetario"] == 130_000
    assert "run_id_auditado" not in tercera


def ninguna_llamada(resultado):
    medicion = resultado["medicion"]
    return medicion["llamadas_analista"] == medicion["llamadas_auditor"] == 0


def test_render_falla_cerrado_con_un_directorio_efimero(tmp_path, monkeypatch):
    import pytest
    from apps.render_web import directorio_persistente

    monkeypatch.setenv("MESA_DATA_DIR", str(tmp_path))
    with pytest.raises(SystemExit, match="disco montado y escribible"):
        directorio_persistente()
