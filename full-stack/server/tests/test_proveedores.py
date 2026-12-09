import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import httpx2

from modules.engine.application.analista import ProveedorNoDisponible
from modules.engine.infrastructure.cuota import PronosticadorLimitado
from modules.engine.infrastructure.pronosticador_claude import PronosticadorClaude
from modules.engine.infrastructure.pronosticador_gemini import (
    MODELO_GEMINI,
    MODELO_GEMINI_LIGERO,
    URL_GEMINI,
    PronosticadorGemini,
)
from modules.engine.infrastructure.pronosticador_groq import MODELO_GROQ
from modules.engine.infrastructure.proveedores import crear_pronosticador
from tests.test_analista import borrador, solicitud
from tests.test_respaldo import evidencia_demo

CLAVES = ("GEMINI_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY")
LIMITES = tuple(
    f"{prefijo}_MAX_LLAMADAS_{periodo}"
    for prefijo in ("GEMINI", "GROQ") for periodo in ("HORA", "DIA")
)


@contextmanager
def entorno(**variables: str):
    """Solo las claves y límites indicados; la cuota, en una carpeta temporal."""
    with tempfile.TemporaryDirectory() as carpeta, mock.patch.dict(os.environ):
        for nombre in CLAVES + LIMITES:
            os.environ.pop(nombre, None)
        os.environ["CUOTA_LLM"] = str(Path(carpeta) / "cuota.sqlite3")
        os.environ.update(variables)
        yield


class ComposicionTests(unittest.TestCase):
    def test_gemini_principal_luego_lite_y_groq(self) -> None:
        with entorno(GEMINI_API_KEY="AQ.prueba", GROQ_API_KEY="gsk_prueba"):
            cadena = crear_pronosticador()
        self.assertEqual(
            cadena.nombre,
            f"gemini/{MODELO_GEMINI} -> gemini/{MODELO_GEMINI_LIGERO} -> groq/{MODELO_GROQ}",
        )
        flash, ligero, groq = cadena.eslabones
        self.assertTrue(all(isinstance(e, PronosticadorLimitado) for e in cadena.eslabones))
        self.assertEqual(flash.interno.razonamiento, "low")
        self.assertLess(ligero.interno.max_tokens, flash.interno.max_tokens)
        # Los dos Gemini comparten clave de API, así que comparten contador.
        self.assertEqual((flash.clave, ligero.clave, groq.clave), ("gemini", "gemini", "groq"))
        self.assertIs(flash.cuota, ligero.cuota)
        self.assertEqual((flash.cuota.por_hora, flash.cuota.por_dia), (10, 40))

    def test_claude_solo_con_clave_propia_y_al_final(self) -> None:
        with entorno(GEMINI_API_KEY="AQ.prueba"):
            self.assertEqual(len(crear_pronosticador().eslabones), 2)
        with entorno(GEMINI_API_KEY="AQ.prueba", ANTHROPIC_API_KEY="sk-ant-prueba"):
            ultimos = crear_pronosticador().eslabones[-2:]
        self.assertTrue(all(isinstance(e, PronosticadorClaude) for e in ultimos))

    def test_cada_proveedor_funciona_por_separado(self) -> None:
        with entorno(GROQ_API_KEY="gsk_prueba"):
            self.assertEqual(crear_pronosticador().nombre, f"groq/{MODELO_GROQ}")

    def test_sin_ninguna_clave_lo_explica(self) -> None:
        with entorno(), self.assertRaisesRegex(ValueError, "GEMINI_API_KEY"):
            crear_pronosticador()

    def test_limites_configurables_y_validados(self) -> None:
        with entorno(
            GEMINI_API_KEY="AQ.prueba", GROQ_API_KEY="gsk_prueba",
            GEMINI_MAX_LLAMADAS_HORA="2", GEMINI_MAX_LLAMADAS_DIA="6",
        ):
            flash, _, groq = crear_pronosticador().eslabones
        self.assertEqual((flash.cuota.por_hora, flash.cuota.por_dia), (2, 6))
        self.assertEqual((groq.cuota.por_hora, groq.cuota.por_dia), (10, 40))
        with entorno(GROQ_API_KEY="gsk_prueba", GROQ_MAX_LLAMADAS_HORA="muchas"):
            with self.assertRaisesRegex(ValueError, "GROQ_MAX_LLAMADAS_HORA"):
                crear_pronosticador()


def gemini_con(respuesta: httpx2.Response | Exception) -> tuple[PronosticadorGemini, list]:
    peticiones = []

    def responder(peticion: httpx2.Request) -> httpx2.Response:
        peticiones.append(peticion)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    cliente = httpx2.AsyncClient(transport=httpx2.MockTransport(responder))
    return PronosticadorGemini(api_key="AQ.prueba", cliente=cliente), peticiones


def generado(partes: list[dict], final: str = "STOP", **extra) -> httpx2.Response:
    return httpx2.Response(200, json={
        "candidates": [{"content": {"parts": partes, "role": "model"}, "finishReason": final}],
        "usageMetadata": {
            "promptTokenCount": 1400, "candidatesTokenCount": 600, "thoughtsTokenCount": 200,
        },
        "modelVersion": "gemini-3.6-flash",
        **extra,
    })


def error_gemini(codigo: int, estado: str, razon: str = "") -> httpx2.Response:
    detalles = [{"reason": razon}] if razon else []
    return httpx2.Response(
        codigo, json={"error": {"code": codigo, "status": estado, "details": detalles}}
    )


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.evidencia = await evidencia_demo()

    async def proponer(self, respuesta, correcciones=()):
        gemini, peticiones = gemini_con(respuesta)
        try:
            return await gemini.proponer(solicitud(), self.evidencia, list(correcciones)), peticiones
        finally:
            await gemini.cerrar()

    async def test_peticion_y_respuesta_valida(self) -> None:
        esperado = borrador({0: 0.55, -25: 0.3, 25: 0.15})
        respuesta, peticiones = await self.proponer(generado([
            {"text": "pensando...", "thought": True},
            {"text": esperado.model_dump_json()},
        ]))
        self.assertEqual(respuesta.borrador, esperado)
        # Se registra la versión que sirvió la respuesta, no el alias pedido.
        self.assertEqual(respuesta.modelo, "gemini/gemini-3.6-flash")
        self.assertEqual((respuesta.tokens_entrada, respuesta.tokens_salida), (1400, 800))

        peticion = peticiones[0]
        self.assertEqual(str(peticion.url), URL_GEMINI.format(modelo=MODELO_GEMINI))
        # La clave viaja en cabecera, nunca en la URL (que acaba en los registros HTTP).
        self.assertEqual(peticion.headers["x-goog-api-key"], "AQ.prueba")
        self.assertNotIn("AQ.prueba", str(peticion.url))
        cuerpo = json.loads(peticion.content)
        configuracion = cuerpo["generationConfig"]
        self.assertEqual(configuracion["responseMimeType"], "application/json")
        self.assertEqual(configuracion["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertEqual(configuracion["maxOutputTokens"], 6000)
        self.assertIs(configuracion["responseJsonSchema"]["additionalProperties"], False)
        self.assertIn("fed-acta-2026-10-28", cuerpo["contents"][0]["parts"][0]["text"])
        self.assertIn("banco central", cuerpo["systemInstruction"]["parts"][0]["text"])

    async def test_las_correcciones_llegan_al_modelo(self) -> None:
        _, peticiones = await self.proponer(
            generado([{"text": borrador({0: 1.0}).model_dump_json()}]),
            ["Las probabilidades deben sumar 1."],
        )
        texto = json.loads(peticiones[0].content)["contents"][0]["parts"][0]["text"]
        self.assertIn("- Las probabilidades deben sumar 1.", texto)

    async def test_fallos_de_gemini(self) -> None:
        peticion = httpx2.Request("POST", URL_GEMINI.format(modelo=MODELO_GEMINI))
        for caso, mensaje in (
            (error_gemini(400, "INVALID_ARGUMENT", "API_KEY_INVALID"), "Clave de Gemini"),
            (error_gemini(403, "PERMISSION_DENIED"), "Clave de Gemini"),
            (error_gemini(429, "RESOURCE_EXHAUSTED"), "Cuota de Gemini"),
            (error_gemini(503, "UNAVAILABLE"), "saturado"),
            (error_gemini(500, "INTERNAL"), "HTTP 500 INTERNAL"),
            (httpx2.Response(502, text="<html>"), "HTTP 502"),
            (httpx2.ConnectError("sin red", request=peticion), "conectar"),
            (httpx2.ReadTimeout("lento", request=peticion), "no respondió en 60 s"),
            (generado([{"text": "{}"}], final="MAX_TOKENS"), "cortó"),
            (generado([{"text": "{}"}], final="SAFETY"), "bloqueó la respuesta"),
            (generado([], promptFeedback={"blockReason": "SAFETY"}), "bloqueó la petición"),
            (generado([{"text": '{"escenarios": ['}]), "estructurada"),
            (httpx2.Response(200, json={"candidates": []}), "estructurada"),
        ):
            with self.subTest(mensaje=mensaje, caso=getattr(caso, "status_code", caso)):
                with self.assertRaisesRegex(ProveedorNoDisponible, mensaje):
                    await self.proponer(caso)

    def test_sin_clave_no_se_construye(self) -> None:
        with entorno(), self.assertRaisesRegex(ValueError, "GEMINI_API_KEY"):
            PronosticadorGemini()


if __name__ == "__main__":
    unittest.main()
