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
        self.assertFalse(resultado.avisos)
        self.assertEqual(len(resultado.evidencia), 3)
        bajada, pausa, subida = resultado.evidencia
        self.assertIn("50 pb o más", bajada.indicador)
        self.assertIn("mantenga el tipo", pausa.indicador)
        self.assertEqual(subida.url, f"https://polymarket.com/event/{self.slug}")
        self.assertEqual(subida.valor, round(0.62 / 0.99 * 100, 4))
        self.assertEqual(subida.fecha_publicacion, self.corte - timedelta(seconds=30))
        self.assertTrue(all(e.fecha_publicacion <= self.corte for e in resultado.evidencia))
        self.api.assert_called_with(HISTORICO, {
            "markets": ["1", "2", "3"], "start_ts": int(self.corte.timestamp()) - 3600,
            "end_ts": int(self.corte.timestamp()), "fidelity": 1,
        })

    def test_cache_solo_usa_observaciones_elegibles_para_el_corte(self) -> None:
        inicial = self.consultar()
        self.assertTrue(inicial.evidencia)
        self.api.reset_mock()
        self.api.side_effect = FuenteNoDisponible("Polymarket no responde.")
        self.assertEqual(self.consultar(), inicial)
        self.api.assert_not_called()
        respaldo = self.consultar(timedelta(minutes=5))
        self.assertEqual(respaldo.evidencia, inicial.evidencia)
        self.assertIn("Polymarket no responde.", respaldo.avisos[0])
        self.assertFalse(self.consultar(timedelta(minutes=-1)).evidencia)
        self.assertFalse(self.consultar(timedelta(hours=2)).evidencia)

        self.api.reset_mock()
        self.assertEqual(self.consultar(timedelta(minutes=5)).evidencia, respaldo.evidencia)
        self.api.assert_not_called()

    def test_un_contrato_sin_cotizacion_deja_la_expectativa_indisponible(self) -> None:
        self.omitir_token = True
        resultado = self.consultar()
        self.assertFalse(resultado.evidencia)
        self.assertIn("todos los contratos", resultado.avisos[0])

    def test_solicita_un_corte_previo_al_anuncio(self) -> None:
        resultado = self.consultar(timedelta(hours=14, minutes=1))
        self.assertFalse(resultado.evidencia)
        self.assertIn("anuncio", resultado.avisos[0])
        self.api.assert_not_called()
