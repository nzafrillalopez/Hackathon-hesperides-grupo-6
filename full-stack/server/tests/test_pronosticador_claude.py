import unittest
from types import SimpleNamespace

import anthropic
import httpx2

from apps.data_mcp import crear_servidor
from modules.engine.application.analista import ProveedorNoDisponible
from modules.engine.domain.prevision import BorradorPropuesta
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from modules.engine.infrastructure.pronosticador_claude import MODELO, PronosticadorClaude
from tests.test_analista import borrador, solicitud

PETICION = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


class ClienteFalso:
    """Imita client.beta.messages.parse y guarda los argumentos de cada llamada."""

    def __init__(self, resultado) -> None:
        self.resultado = resultado
        self.peticiones: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self.parse))

    async def parse(self, **argumentos):
        self.peticiones.append(argumentos)
        if isinstance(self.resultado, Exception):
            raise self.resultado
        return self.resultado


def respuesta(stop_reason: str = "end_turn", salida: BorradorPropuesta | None = None):
    return SimpleNamespace(
        stop_reason=stop_reason, parsed_output=salida, model=MODELO,
        usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
    )


class PronosticadorClaudeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        async with HerramientasMCP(crear_servidor()) as herramientas:
            self.evidencia = await herramientas.obtener_evidencia(solicitud())

    async def proponer(self, resultado, correcciones=()):
        cliente = ClienteFalso(resultado)
        salida = await PronosticadorClaude(cliente).proponer(
            solicitud(), self.evidencia, list(correcciones)
        )
        return salida, cliente.peticiones[0]

    async def test_pide_salida_estructurada_con_la_evidencia_del_corte(self) -> None:
        esperado = borrador({0: 1.0})
        salida, peticion = await self.proponer(respuesta(salida=esperado))
        self.assertEqual(salida.borrador, esperado)
        self.assertEqual((salida.tokens_entrada, salida.tokens_salida), (1200, 300))

        self.assertEqual(peticion["model"], "claude-opus-5-5")
        self.assertIs(peticion["output_format"], BorradorPropuesta)
        self.assertEqual(peticion["fallbacks"], "default")
        texto = peticion["messages"][0]["content"]
        for source_id in (r.source_id for r in self.evidencia.evidencia):
            self.assertIn(source_id, texto)
        self.assertIn("2026-12-08T19:00:00+01:00", texto)
        self.assertNotIn("Corrige", texto)

    async def test_las_correcciones_llegan_al_modelo(self) -> None:
        _, peticion = await self.proponer(
            respuesta(salida=borrador({0: 1.0})), ["Las probabilidades deben sumar 1."]
        )
        self.assertIn("- Las probabilidades deben sumar 1.", peticion["messages"][0]["content"])

    async def test_respuestas_inutilizables(self) -> None:
        for caso in (
            respuesta("refusal"),
            respuesta("max_tokens"),
            respuesta("end_turn", salida=None),
        ):
            with self.subTest(stop_reason=caso.stop_reason), self.assertRaises(
                ProveedorNoDisponible
            ):
                await self.proponer(caso)

    async def test_errores_de_la_api(self) -> None:
        for error, mensaje in (
            (anthropic.APIConnectionError(request=PETICION), "conectar"),
            (
                anthropic.RateLimitError(
                    "límite", response=httpx2.Response(429, request=PETICION), body=None
                ),
                "Límite",
            ),
            (
                anthropic.AuthenticationError(
                    "sin clave", response=httpx2.Response(401, request=PETICION), body=None
                ),
                "Credenciales",
            ),
        ):
            with self.subTest(error=type(error).__name__):
                with self.assertRaisesRegex(ProveedorNoDisponible, mensaje):
                    await self.proponer(error)


if __name__ == "__main__":
    unittest.main()
