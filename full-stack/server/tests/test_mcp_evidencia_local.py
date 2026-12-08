import unittest
from unittest.mock import patch

from apps.data_mcp import crear_servidor


class EvidenciaLocalMCPTests(unittest.IsolatedAsyncioTestCase):
    async def consultar(self, servidor, as_of: str, fecha_reunion: str = "2026-12-09") -> dict:
        resultado = await servidor.call_tool(
            "obtener_evidencia",
            {"banco": "Fed", "fecha_reunion": fecha_reunion, "as_of": as_of},
        )
        self.assertFalse(resultado.is_error, resultado.content)
        return resultado.structured_content

    async def test_devuelve_los_cuatro_registros_y_aplica_el_corte_sin_red(self) -> None:
        with patch("socket.socket.connect", side_effect=AssertionError("Red deshabilitada")) as conectar:
            servidor = crear_servidor()
            demo = await self.consultar(servidor, "2026-12-08T19:00:00+01:00")
            antes = await self.consultar(servidor, "2026-12-04T13:29:59Z")
            al_publicarse = await self.consultar(servidor, "2026-12-04T13:30:00Z")
            conectar.assert_not_called()

        self.assertFalse(demo["avisos"])
        self.assertEqual(len(demo["evidencia"]), 4)
        self.assertEqual(antes["evidencia"], demo["evidencia"][:3])
        self.assertEqual(al_publicarse["evidencia"], demo["evidencia"])
        comunicado, ipc, acta, empleo = demo["evidencia"]
        self.assertEqual(comunicado["tipo"], "comunicado")
        self.assertEqual((ipc["tipo"], ipc["valor"], ipc["unidad"]), ("macro", 0.3, "%"))
        self.assertEqual(ipc["base_comparacion"], "mensual")
        self.assertIs(ipc["desestacionalizado"], True)
        self.assertEqual(acta["tipo"], "acta")
        self.assertEqual(acta["reunion_inicio"], "2026-10-27")
        self.assertTrue(acta["localizador"])
        self.assertEqual((empleo["valor"], empleo["unidad"]), (-6000, "puestos"))

    async def test_devuelve_lista_vacia_si_la_reunion_no_esta_en_la_copia(self) -> None:
        resultado = await self.consultar(crear_servidor(), "2026-12-08T19:00:00+01:00", "2026-12-10")
        self.assertEqual(resultado["evidencia"], [])
        self.assertIn("2026-12-09", resultado["avisos"][0])
