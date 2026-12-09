import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from modules.engine.application.analista import PronosticadorEnCadena, ProveedorNoDisponible
from modules.engine.infrastructure.cuota import DIA, HORA, Cuota, PronosticadorLimitado
from modules.engine.infrastructure.proveedores import crear_pronosticador
from tests.test_analista import borrador, solicitud
from tests.test_respaldo import Nombrado, evidencia_demo


class Reloj:
    def __init__(self) -> None:
        self.ahora = 1_000_000.0

    def __call__(self) -> float:
        return self.ahora


class CuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.archivo = Path(carpeta.name) / "cuota.sqlite3"
        self.reloj = Reloj()

    def cuota(self, por_hora: int = 3, por_dia: int = 5) -> Cuota:
        return Cuota(self.archivo, por_hora, por_dia, reloj=self.reloj)

    def test_limite_por_hora_y_recuperacion(self) -> None:
        cuota = self.cuota()
        for _ in range(3):
            cuota.reservar("groq")
        with self.assertRaisesRegex(ProveedorNoDisponible, "3 llamadas por hora"):
            cuota.reservar("groq")
        self.reloj.ahora += HORA
        cuota.reservar("groq")
        self.assertEqual(cuota.usadas("groq"), (1, 4))

    def test_limite_por_dia_y_recuperacion(self) -> None:
        cuota = self.cuota()
        for _ in range(5):
            cuota.reservar("groq")
            self.reloj.ahora += HORA
        with self.assertRaisesRegex(ProveedorNoDisponible, "5 llamadas al día"):
            cuota.reservar("groq")
        self.reloj.ahora += DIA
        cuota.reservar("groq")

    def test_cada_proveedor_tiene_su_contador(self) -> None:
        cuota = self.cuota(por_hora=1)
        cuota.reservar("groq")
        cuota.reservar("otro")
        with self.assertRaises(ProveedorNoDisponible):
            cuota.reservar("groq")

    def test_la_cuota_es_comun_a_varios_procesos_y_hilos(self) -> None:
        # Diez reservas simultáneas desde conexiones distintas: solo caben tres.
        def intentar(_: int) -> bool:
            try:
                self.cuota().reservar("groq")
            except ProveedorNoDisponible:
                return False
            return True

        with ThreadPoolExecutor(max_workers=10) as hilos:
            resultados = list(hilos.map(intentar, range(10)))
        self.assertEqual(sum(resultados), 3)
        self.assertEqual(self.cuota().usadas("groq"), (3, 3))

    def test_limites_cero_desactivan_el_proveedor(self) -> None:
        with self.assertRaises(ProveedorNoDisponible):
            self.cuota(por_hora=0).reservar("groq")
        with self.assertRaises(ValueError):
            self.cuota(por_hora=-1)


class LimitadoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.cuota = Cuota(Path(carpeta.name) / "cuota.sqlite3", por_hora=1, por_dia=10)

    async def test_agotada_la_cuota_la_cadena_lo_explica(self) -> None:
        groq = PronosticadorLimitado(
            Nombrado("groq", borrador({0: 1.0}), borrador({0: 1.0})), self.cuota
        )
        opus = Nombrado("opus", *[ProveedorNoDisponible("caído")] * 2)
        cadena = PronosticadorEnCadena([opus, groq])
        evidencia = await evidencia_demo()

        await cadena.proponer(solicitud(), evidencia, [])
        with self.assertRaisesRegex(ProveedorNoDisponible, "groq: Cuota local de groq agotada"):
            await cadena.proponer(solicitud(), evidencia, [])
        # La segunda vez no llegó a llamar al proveedor.
        self.assertEqual(len(groq.interno.llamadas), 1)

    async def test_una_llamada_fallida_tambien_consume_cuota(self) -> None:
        groq = PronosticadorLimitado(
            Nombrado("groq", ProveedorNoDisponible("HTTP 503")), self.cuota
        )
        with self.assertRaisesRegex(ProveedorNoDisponible, "503"):
            await groq.proponer(solicitud(), await evidencia_demo(), [])
        self.assertEqual(self.cuota.usadas("groq"), (1, 1))


class ComposicionConCuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.entorno = {
            "GROQ_API_KEY": "gsk_prueba",
            "CUOTA_LLM": str(Path(carpeta.name) / "cuota.sqlite3"),
        }

    def test_groq_va_limitado_con_los_valores_por_defecto(self) -> None:
        with mock.patch.dict(os.environ, self.entorno):
            for variable in ("GROQ_MAX_LLAMADAS_HORA", "GROQ_MAX_LLAMADAS_DIA"):
                os.environ.pop(variable, None)
            groq = crear_pronosticador().eslabones[-1]
        self.assertIsInstance(groq, PronosticadorLimitado)
        self.assertEqual((groq.cuota.por_hora, groq.cuota.por_dia), (10, 40))
        self.assertEqual(groq.interno.max_tokens, 4000)

    def test_limites_configurables_y_validados(self) -> None:
        with mock.patch.dict(os.environ, self.entorno | {
            "GROQ_MAX_LLAMADAS_HORA": "2", "GROQ_MAX_LLAMADAS_DIA": "6",
        }):
            groq = crear_pronosticador().eslabones[-1]
        self.assertEqual((groq.cuota.por_hora, groq.cuota.por_dia), (2, 6))
        with mock.patch.dict(os.environ, self.entorno | {"GROQ_MAX_LLAMADAS_HORA": "muchas"}):
            with self.assertRaisesRegex(ValueError, "GROQ_MAX_LLAMADAS_HORA"):
                crear_pronosticador()


if __name__ == "__main__":
    unittest.main()
