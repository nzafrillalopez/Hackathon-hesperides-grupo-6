import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from modules.data_plane.domain.evidencia import ConsultaEvidencia, FuenteNoDisponible
from modules.data_plane.infrastructure.paginas import Paginas
from modules.data_plane.infrastructure.polymarket import GAMMA, HISTORICO, MercadoPolymarket


class PolymarketTests(unittest.TestCase):
    def setUp(self) -> None:
        directorio = TemporaryDirectory()
        self.addCleanup(directorio.cleanup)
        self.corte = datetime.fromisoformat("2026-10-27T23:59:00-04:00")
        self.reunion = self.corte.date() + timedelta(days=1)
        self.slug = "fed-decision-in-october"
        self.omitir_token = False
        self.api = Mock(side_effect=self.responder)
        self.mercado = MercadoPolymarket(Paginas(Path(directorio.name) / "cache.db"), self.api)

    def responder(self, url, cuerpo=None):
        descripcion = "FOMC’s statement after its meeting scheduled for October 27–28, 2026."
        evento = {"slug": self.slug, "description": descripcion, "endDate": "2026-10-29T03:59:00Z"}
        if url == f"{GAMMA}/series/35":
            return {"events": [evento]}
        if url == f"{GAMMA}/events/slug/{self.slug}":
            return {**evento, "markets": [
                {"groupItemTitle": etiqueta, "outcomes": '["No", "Yes"]',
                 "clobTokenIds": f'["{i + 90}", "{i}"]'}
                for i, etiqueta in enumerate(("50+ bps decrease", "No change", "25 bps increase"), 1)
            ]}
        self.assertEqual(url, HISTORICO)
        self.assertEqual(cuerpo["markets"], ["1", "2", "3"])
        corte = int(self.corte.timestamp())
        return {"history": {
            str(i): [{"t": corte + 1, "p": 1}, {"t": corte - 30, "p": precio}]
            for i, precio in enumerate((0.07, 0.30, 0.62), 1)
            if not (i == 1 and self.omitir_token)
        }}

    def consultar(self, desplazamiento=timedelta()):
        return self.mercado.consultar(ConsultaEvidencia("Fed", self.reunion, self.corte + desplazamiento))

    def test_descubre_la_fecha_en_las_reglas_y_filtra_cotizaciones_posteriores(self) -> None:
        resultado = self.consultar()
        self.assertEqual(resultado.estado, "disponible")
        self.assertEqual(resultado.expectativa.url, f"https://polymarket.com/event/{self.slug}")
        self.assertEqual(resultado.expectativa.escenarios[0].contrato, "50+ bps decrease")
        self.assertEqual(resultado.expectativa.escenarios[-1].precio, 0.62)
        self.assertAlmostEqual(resultado.probabilidad_por_direccion["subida"], 0.62 / 0.99)
        self.assertEqual(resultado.antiguedad_segundos, 30)
        self.assertTrue(all(e.observado_en <= self.corte for e in resultado.expectativa.escenarios))
        self.api.assert_called_with(HISTORICO, {
            "markets": ["1", "2", "3"], "start_ts": int(self.corte.timestamp()) - 3600,
            "end_ts": int(self.corte.timestamp()), "fidelity": 1,
        })

    def test_cache_solo_usa_observaciones_elegibles_para_el_corte(self) -> None:
        self.assertEqual(self.consultar().estado, "disponible")
        self.api.reset_mock()
        self.api.side_effect = FuenteNoDisponible("Polymarket no responde.")
        self.assertEqual(self.consultar().estado, "cache")
        self.api.assert_not_called()
        respaldo = self.consultar(timedelta(minutes=5))
        self.assertEqual(respaldo.estado, "cache")
        self.assertEqual(respaldo.antiguedad_segundos, 330)
        self.assertEqual(respaldo.aviso, "Polymarket no responde.")
        self.assertEqual(self.consultar(timedelta(minutes=-1)).estado, "no_disponible")
        self.assertEqual(self.consultar(timedelta(hours=2)).estado, "no_disponible")

    def test_un_contrato_sin_cotizacion_deja_la_expectativa_indisponible(self) -> None:
        self.omitir_token = True
        resultado = self.consultar()
        self.assertEqual(resultado.estado, "no_disponible")
        self.assertIsNone(resultado.expectativa)
        self.assertIn("todos los contratos", resultado.aviso)

    def test_solicita_un_corte_previo_al_anuncio(self) -> None:
        resultado = self.consultar(timedelta(hours=14, minutes=1))
        self.assertEqual(resultado.estado, "no_disponible")
        self.assertIn("anuncio", resultado.aviso)
        self.api.assert_not_called()
