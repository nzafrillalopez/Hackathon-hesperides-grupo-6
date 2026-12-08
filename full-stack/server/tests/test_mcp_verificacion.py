import unittest

from apps.data_mcp import crear_servidor

IPC = {
    "source_id": "bls-cpi-subyacente-2026-10-mensual-20261110",
    "indicador": "IPC subyacente de EE. UU.",
    "periodo": "2026-10",
    "valor": 0.3,
    "unidad": "%",
    "base_comparacion": "mensual",
    "desestacionalizado": True,
}
EMPLEO = {
    "source_id": "bls-empleo-no-agricola-2026-11-mensual-20261204",
    "indicador": "Empleo no agrícola de EE. UU.",
    "periodo": "2026-11",
    "valor": -6000,
    "unidad": "puestos",
    "base_comparacion": "mensual",
    "desestacionalizado": True,
}


class VerificacionMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.servidor = crear_servidor()

    async def verificar(self, afirmacion: dict, as_of: str = "2026-12-08T19:00:00+01:00") -> dict:
        resultado = await self.servidor.call_tool(
            "verificar_cifra",
            {
                "banco": "Fed",
                "fecha_reunion": "2026-12-09",
                "as_of": as_of,
                "afirmacion": afirmacion,
            },
        )
        self.assertFalse(resultado.is_error, resultado.content)
        return resultado.structured_content

    async def test_verifica_ipc_mensual_y_localiza_el_dato(self) -> None:
        resultado = await self.verificar(IPC)
        self.assertEqual(resultado["estado"], "verificada")
        self.assertEqual(resultado["source_id"], IPC["source_id"])
        self.assertEqual(resultado["diferencias"], [])
        self.assertEqual(resultado["url"], "https://www.bls.gov/news.release/archives/cpi_11102026.htm")
        self.assertIn("Tabla A", resultado["localizador"])

    async def test_detecta_ipc_citado_como_interanual(self) -> None:
        resultado = await self.verificar({**IPC, "base_comparacion": "interanual"})
        self.assertEqual(resultado["estado"], "discrepancia")
        self.assertEqual(resultado["diferencias"], [
            {"campo": "base_comparacion", "valor_citado": "interanual", "valor_fuente": "mensual"}
        ])

    async def test_detecta_el_signo_del_empleo(self) -> None:
        resultado = await self.verificar({**EMPLEO, "valor": 6000})
        self.assertEqual(resultado["estado"], "discrepancia")
        self.assertEqual(resultado["diferencias"], [
            {"campo": "valor", "valor_citado": 6000, "valor_fuente": -6000}
        ])

    async def test_detecta_periodo_y_unidad_incorrectos(self) -> None:
        resultado = await self.verificar({**IPC, "periodo": "2026-09", "unidad": "puntos porcentuales"})
        self.assertEqual(resultado["estado"], "discrepancia")
        self.assertEqual(resultado["diferencias"], [
            {"campo": "periodo", "valor_citado": "2026-09", "valor_fuente": "2026-10"},
            {"campo": "unidad", "valor_citado": "puntos porcentuales", "valor_fuente": "%"},
        ])

    async def test_verifica_el_empleo_desde_su_instante_de_publicacion(self) -> None:
        antes = await self.verificar(EMPLEO, "2026-12-04T13:29:59Z")
        self.assertEqual(antes["estado"], "sin_evidencia")
        self.assertIsNone(antes["url"])
        self.assertEqual(antes["diferencias"], [])

        al_publicarse = await self.verificar(EMPLEO, "2026-12-04T13:30:00Z")
        self.assertEqual(al_publicarse["estado"], "verificada")
