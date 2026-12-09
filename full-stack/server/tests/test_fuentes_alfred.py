import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from modules.data_plane.domain.evidencia import ConsultaEvidencia, FuenteNoDisponible
from modules.data_plane.infrastructure.alfred import (
    CSV_ALFRED,
    empleo_alfred,
    paro_alfred,
    techo_objetivo_alfred,
    ultimo_cambio_alfred,
)
from modules.data_plane.infrastructure.fed import CALENDARIO_FOMC, documento_fed
from modules.data_plane.infrastructure.paginas import Paginas

FED = "https://www.federalreserve.gov"


class ALFREDFalso:
    """Devuelve cada serie en la versión pedida y anota lo que se pidió."""

    def __init__(self, series: dict[str, str]) -> None:
        self.series = series
        self.pedidas: list[dict] = []

    def __call__(self, url: str) -> str:
        if not url.startswith(f"{CSV_ALFRED}?"):
            raise FuenteNoDisponible("Fuera de la prueba.")
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.pedidas.append(query)
        version = query["vintage_date"].replace("-", "")
        filas = self.series[query["id"]]
        return f"observation_date,{query['id']}_{version}\n{filas}"


class FuentesALFREDTests(unittest.TestCase):
    def setUp(self) -> None:
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.alfred = ALFREDFalso({
            "PAYEMS": "2026-09-01,159500\n2026-10-01,159620\n2026-11-01,159614\n",
            "UNRATE": "2026-10-01,4.5\n2026-11-01,4.6\n",
            "DFEDTARU": (
                "2026-09-15,3.75\n2026-09-16,3.75\n2026-09-17,4.00\n2026-12-07,4.00\n"
            ),
        })
        self.paginas = Paginas(Path(carpeta.name) / "cache.sqlite3", self.alfred)
        self.consulta = ConsultaEvidencia(
            "Fed", date(2026, 12, 9), datetime.fromisoformat("2026-12-08T23:59:00-05:00")
        )

    def test_empleo_en_puestos_con_la_version_de_la_vispera(self) -> None:
        dato = empleo_alfred(self.consulta, self.paginas)
        self.assertEqual((dato.valor, dato.unidad, dato.periodo), (-6000.0, "puestos", "2026-11"))
        self.assertEqual(dato.base_comparacion, "mensual")
        self.assertEqual(dato.fecha_version, date(2026, 12, 7))
        self.assertEqual(self.alfred.pedidas[0]["vintage_date"], "2026-12-07")

    def test_paro_en_nivel(self) -> None:
        dato = paro_alfred(self.consulta, self.paginas)
        self.assertEqual(
            (dato.valor, dato.base_comparacion, dato.periodo), (4.6, "nivel", "2026-11")
        )

    def test_tipo_objetivo_y_ultimo_cambio(self) -> None:
        techo = techo_objetivo_alfred(self.consulta, self.paginas)
        cambio = ultimo_cambio_alfred(self.consulta, self.paginas)
        self.assertEqual((techo.valor, techo.periodo), (4.0, "2026-12-07"))
        self.assertEqual((cambio.valor, cambio.unidad, cambio.periodo), (25.0, "pb", "2026-09-17"))
        self.assertIn("vigente desde 2026-09-17", cambio.localizador)

    def test_sin_cambios_no_hay_ultimo_cambio(self) -> None:
        self.alfred.series["DFEDTARU"] = "2026-11-01,4.00\n2026-12-07,4.00\n"
        self.assertIsNone(ultimo_cambio_alfred(self.consulta, self.paginas))

    def test_otra_serie_en_la_respuesta_se_rechaza(self) -> None:
        self.paginas.descargar = lambda url: "observation_date,CPILFESL_20261207\n2026-11-01,1\n"
        with self.assertRaisesRegex(FuenteNoDisponible, "versión histórica"):
            empleo_alfred(self.consulta, self.paginas)


CALENDARIO = """
<div class="fomc-meeting">
  <a href="/newsevents/pressreleases/monetary20260128a.htm">Statement</a>
  <a href="/monetarypolicy/fomcpressconf20260128.htm">Press Conference</a>
  <a href="/newsevents/pressreleases/monetary20260215a.htm">Framework statement</a>
</div>
"""
CONFERENCIA_ENERO = """
<div id="article"><p>FOMC Meeting Statement:
<a href="/newsevents/pressreleases/monetary20260128a.htm">HTML</a>
(Released January 28, 2026 at 2:00 p.m.)</p></div>
"""


class DocumentosFedTests(unittest.TestCase):
    def test_conferencia_con_doble_s_y_comunicado_sin_reunion(self) -> None:
        paginas_fed = {
            CALENDARIO_FOMC: CALENDARIO,
            FED + "/monetarypolicy/fomcpressconf20260128.htm": CONFERENCIA_ENERO,
            FED + "/newsevents/pressreleases/monetary20260128a.htm":
                '<div id="article"><h3>FOMC statement</h3><p>Hold.</p></div>',
        }
        with TemporaryDirectory() as carpeta:
            paginas = Paginas(Path(carpeta) / "c.sqlite3", lambda url: paginas_fed[url])
            consulta = ConsultaEvidencia(
                "Fed", date(2026, 3, 18), datetime.fromisoformat("2026-03-17T23:59:00-04:00")
            )
            documento = documento_fed(consulta, paginas, tipo="comunicado")
        # El comunicado de febrero no tiene rueda de prensa: se salta y se usa el de enero,
        # cuya rueda de prensa usa la dirección con «pressconf».
        self.assertEqual(documento.source_id, "fed-comunicado-2026-01-28")


if __name__ == "__main__":
    unittest.main()
