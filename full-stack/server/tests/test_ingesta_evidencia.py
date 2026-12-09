import asyncio
import unittest
from datetime import date, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from apps.data_mcp import crear_servidor
from modules.data_plane.application.obtener_evidencia import filtrar_evidencia, obtener_evidencia
from modules.data_plane.domain.evidencia import ConsultaEvidencia, FuenteNoDisponible, ResultadoEvidencia
from modules.data_plane.infrastructure.alfred import CSV_ALFRED
from modules.data_plane.infrastructure.bls import ARCHIVO_CPI, ipc_subyacente
from modules.data_plane.infrastructure.fed import CALENDARIO_FOMC, documento_fed
from modules.data_plane.infrastructure.paginas import Paginas

BLS = "https://www.bls.gov"
FED = "https://www.federalreserve.gov"
BOLETIN = "/news.release/archives/cpi_11102026.htm"
COMUNICADO = "/newsevents/pressreleases/monetary20261028a.htm"
ACTA = "/monetarypolicy/fomcminutes20261028.htm"
CONFERENCIA = "/monetarypolicy/fomcpresconf20261028.htm"

PAGINAS = {
    ARCHIVO_CPI: f'<a href="{BOLETIN}">October 2026 Consumer Price Index</a>',
    BLS + BOLETIN: """
        <pre>Transmission of material in this release is embargoed until
        8:30 a.m. (ET) Tuesday, November 10, 2026
        CONSUMER PRICE INDEX - OCTOBER 2026</pre>
        <table>
          <tr><th></th><th colspan="2">Seasonally adjusted changes from preceding month</th>
              <th rowspan="2">12 months ended Oct. 2026</th></tr>
          <tr><th></th><th>Sep.<br>2026</th><th>Oct.<br>2026</th></tr>
          <tr><th>All items</th><td>0.6</td><td>0.4</td><td>-</td></tr>
          <tr><th>All items less food and energy</th><td>0.2</td><td>0.3</td><td>-</td></tr>
        </table>
    """,
    CALENDARIO_FOMC: f"""
        <div class="fomc-meeting">
          <a href="{CONFERENCIA}">Press Conference</a>
          <a href="{ACTA}">HTML</a>
          <a href="{COMUNICADO}">HTML</a>
        </div>
        <div class="fomc-meeting">
          <a href="/monetarypolicy/fomcminutes20261209.htm">HTML</a>
        </div>
    """,
    FED + CONFERENCIA: f"""
        <div id="article">
          <p>Statement: <a href="{COMUNICADO}">HTML</a>
             <span>(Released October 28, 2026 at 2:00 p.m.)</span></p>
          <p>Minutes: <a href="{ACTA}">HTML</a>
             <span>(Released November 18, 2026 at 2:00 p.m.)</span></p>
        </div>
    """,
    FED + COMUNICADO: '<div id="article"><h3>FOMC statement</h3><p>Statement text.</p></div>',
    FED + ACTA: '<div id="article"><h3>FOMC minutes</h3><p>Outlook for monetary policy.</p></div>',
}


class IngestaEvidenciaTests(unittest.TestCase):
    def setUp(self) -> None:
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.descargas = []
        self.paginas = dict(PAGINAS)
        self.vintages_alfred: dict[str, str] = {}
        self.cache = Paginas(Path(carpeta.name) / "cache.sqlite3", self.descargar)
        self.fuentes = {
            "IPC subyacente": partial(ipc_subyacente, paginas=self.cache),
            "Comunicado FOMC": partial(documento_fed, paginas=self.cache, tipo="comunicado"),
            "Acta FOMC": partial(documento_fed, paginas=self.cache, tipo="acta"),
        }

    def descargar(self, url: str) -> str:
        self.descargas.append(url)
        if url.startswith(f"{CSV_ALFRED}?"):
            version = parse_qs(urlsplit(url).query)["vintage_date"][0]
            if version in self.vintages_alfred:
                return self.vintages_alfred[version]
        if url not in self.paginas:
            raise FuenteNoDisponible("Fuente no disponible en la prueba.")
        return self.paginas[url]

    def consultar(self, as_of: str) -> ResultadoEvidencia:
        consulta = ConsultaEvidencia("Fed", date(2026, 12, 9), datetime.fromisoformat(as_of))
        return obtener_evidencia(consulta, self.fuentes)

    def test_descarga_automatica_y_corte_con_cache_caliente(self) -> None:
        despues = self.consultar("2026-12-09T18:00:00+01:00")
        evidencia = {registro.tipo: registro for registro in despues.evidencia}
        self.assertEqual(set(evidencia), {"macro", "acta", "comunicado"})
        self.assertFalse(despues.avisos)
        self.assertEqual(evidencia["macro"].valor, 0.3)
        self.assertEqual(evidencia["macro"].periodo, "2026-10")
        self.assertEqual(evidencia["acta"].fecha_publicacion.isoformat(), "2026-11-18T14:00:00-05:00")
        descargas = self.descargas.copy()

        antes = self.consultar("2026-11-10T14:29:59+01:00")
        self.assertEqual([registro.tipo for registro in antes.evidencia], ["comunicado"])
        self.assertEqual(self.descargas, descargas)

        al_publicarse = self.consultar("2026-11-10T14:30:00+01:00")
        self.assertIn("macro", [registro.tipo for registro in al_publicarse.evidencia])

    def test_informa_si_falla_una_fuente_y_conserva_las_otras(self) -> None:
        del self.paginas[ARCHIVO_CPI]
        resultado = self.consultar("2026-12-09T18:00:00+01:00")
        self.assertEqual({registro.tipo for registro in resultado.evidencia}, {"comunicado", "acta"})
        self.assertIn("IPC subyacente", resultado.avisos[0])

    def test_rechaza_un_corte_sin_zona_horaria(self) -> None:
        with self.assertRaisesRegex(ValueError, "zona horaria"):
            ConsultaEvidencia("Fed", date(2026, 12, 9), datetime(2026, 12, 8))

    def prueba_mcp(self, herramienta: str, **argumentos) -> dict:
        mercado = Mock()
        mercado.consultar.side_effect = lambda consulta: filtrar_evidencia(consulta, ())
        servidor = crear_servidor(paginas=self.cache, mercado=mercado)
        consulta = {
            "banco": "Fed", "fecha_reunion": "2026-12-09", "as_of": "2026-12-08T19:00:00+01:00",
            **argumentos,
        }
        respuesta = asyncio.run(servidor.call_tool(herramienta, consulta))
        self.assertFalse(respuesta.is_error, respuesta.content)
        return respuesta.structured_content

    def test_hibrido_consulta_fuentes_y_conserva_la_copia_sin_duplicar(self) -> None:
        local = self.prueba_mcp("obtener_evidencia")
        self.assertFalse(self.descargas)
        hibrido = self.prueba_mcp("obtener_evidencia", modo="hibrido")
        self.assertIn(ARCHIVO_CPI, self.descargas)
        self.assertIn(CALENDARIO_FOMC, self.descargas)
        self.assertEqual(hibrido["evidencia"], local["evidencia"])

    def test_hibrido_verifica_una_cifra_en_linea_para_otra_reunion(self) -> None:
        opciones = {"fecha_reunion": "2026-12-10", "modo": "hibrido"}
        resultado = self.prueba_mcp("obtener_evidencia", **opciones)
        ipc = next(registro for registro in resultado["evidencia"] if registro["tipo"] == "macro")
        self.assertEqual((ipc["unidad"], ipc["base_comparacion"], ipc["desestacionalizado"]), ("%", "mensual", True))
        campos = ("source_id", "indicador", "periodo", "valor", "unidad", "base_comparacion", "desestacionalizado")
        respuesta = self.prueba_mcp(
            "verificar_cifra", afirmacion={campo: ipc[campo] for campo in campos}, **opciones
        )
        self.assertEqual(respuesta["estado"], "verificada")

    def test_hibrido_usa_alfred_y_conserva_la_fecha_de_version(self) -> None:
        del self.paginas[ARCHIVO_CPI]
        self.vintages_alfred["2026-12-07"] = (
            "observation_date,CPILFESL_20261207\n2026-09-01,338.896\n2026-10-01,339.900\n"
        )
        opciones = {"fecha_reunion": "2026-12-10", "modo": "hibrido"}
        resultado = self.prueba_mcp("obtener_evidencia", **opciones)
        ipc = next(registro for registro in resultado["evidencia"] if registro["tipo"] == "macro")
        self.assertEqual(ipc["valor"], 0.3)
        self.assertIsNone(ipc["fecha_publicacion"])
        self.assertEqual(ipc["fecha_version"], "2026-12-07")
        self.assertEqual(ipc["disponible_desde"], "2026-12-08T00:00:00-06:00")
        self.assertIn("BLS", resultado["avisos"][0])
        campos = ("source_id", "indicador", "periodo", "valor", "unidad", "base_comparacion", "desestacionalizado")
        verificacion = self.prueba_mcp(
            "verificar_cifra", afirmacion={campo: ipc[campo] for campo in campos}, **opciones
        )
        self.assertEqual(verificacion["estado"], "verificada")

    def test_hibrido_excluye_la_version_del_mismo_dia_y_las_actas_posteriores(self) -> None:
        del self.paginas[ARCHIVO_CPI]
        self.vintages_alfred["2026-11-09"] = (
            "observation_date,CPILFESL_20261109\n2026-08-01,337.765\n2026-09-01,338.896\n"
        )
        self.vintages_alfred["2026-11-10"] = (
            "observation_date,CPILFESL_20261110\n2026-09-01,338.896\n2026-10-01,339.900\n"
        )
        resultado = self.prueba_mcp("obtener_evidencia", as_of="2026-11-10T13:29:59Z", modo="hibrido")
        self.assertEqual([registro["tipo"] for registro in resultado["evidencia"]], ["comunicado", "macro"])
        self.assertEqual(resultado["evidencia"][1]["periodo"], "2026-09")
        self.assertFalse(any("vintage_date=2026-11-10" in url for url in self.descargas))

    def test_hibrido_devuelve_los_datos_locales_si_fallan_las_fuentes(self) -> None:
        self.paginas.clear()
        resultado = self.prueba_mcp("obtener_evidencia", modo="hibrido")
        self.assertEqual(len(resultado["evidencia"]), 4)
        # BLS, comunicado, acta y las cinco series de ALFRED: IPC, empleo, paro, tipo y
        # último cambio.
        self.assertEqual(len(resultado["avisos"]), 8)
