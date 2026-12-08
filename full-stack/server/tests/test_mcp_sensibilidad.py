import unittest

from mcp.server.mcpserver.exceptions import ToolError

from apps.data_mcp import crear_servidor
from modules.data_plane.domain.sensibilidad import calcular_sensibilidad


class SensibilidadMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.servidor = crear_servidor()

    async def calcular(self, valor: float, duracion: float, shock_pb: float):
        return await self.servidor.call_tool(
            "calcular_sensibilidad",
            {
                "valor_mercado": valor,
                "duracion_modificada": duracion,
                "shock_rendimiento_pb": shock_pb,
            },
        )

    async def test_calcula_impacto_con_subida_bajada_y_sin_variacion(self) -> None:
        casos = [(25, -1.0, -10_000.0), (-25, 1.0, 10_000.0), (0, 0.0, 0.0)]
        for shock_pb, porcentaje, importe in casos:
            with self.subTest(shock_pb=shock_pb):
                resultado = await self.calcular(1_000_000, 4, shock_pb)
                self.assertFalse(resultado.is_error, resultado.content)
                self.assertEqual(resultado.structured_content, {
                    "impacto_pct": porcentaje,
                    "impacto_monetario": importe,
                })

    async def test_admite_duracion_y_puntos_basicos_fraccionarios(self) -> None:
        resultado = await self.calcular(250_000, 3.5, 12.5)
        self.assertFalse(resultado.is_error, resultado.content)
        self.assertEqual(resultado.structured_content, {
            "impacto_pct": -0.4375,
            "impacto_monetario": -1093.75,
        })

    async def test_rechaza_valor_de_mercado_negativo(self) -> None:
        with self.assertRaisesRegex(ToolError, "El valor de mercado debe ser finito"):
            await self.calcular(-1, 4, 25)

    def test_rechaza_entradas_e_impactos_no_finitos(self) -> None:
        with self.assertRaisesRegex(ValueError, "duración modificada"):
            calcular_sensibilidad(1_000_000, float("nan"), 25)
        with self.assertRaisesRegex(ValueError, "shock de rendimiento"):
            calcular_sensibilidad(1_000_000, 4, float("inf"))
        with self.assertRaisesRegex(ValueError, "rango numérico"):
            calcular_sensibilidad(1e308, 4, 100_000)
