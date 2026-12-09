import unittest
from dataclasses import replace
from datetime import date, datetime

from apps.data_mcp import crear_servidor
from modules.data_plane.domain.evidencia import DatoMacro, DocumentoFed, ResultadoEvidencia
from modules.engine.application.analista import Analista, Calibrador
from modules.engine.application.auditor import Auditor
from modules.engine.domain.dictamen import SolicitudAuditoria
from modules.engine.domain.lectura import (
    ULTIMO_CAMBIO,
    cambio_reunion_anterior,
    equivalente_anual,
    inercia,
    lecturas_dudosas,
    mezclar,
)
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from modules.engine.infrastructure.instrucciones import registros_json
from tests.test_analista import (
    ACTA,
    COMUNICADO,
    EMPLEO,
    PronosticadorGuionado,
    borrador,
    solicitud,
)

IPC = DatoMacro(
    source_id="ipc", indicador="IPC subyacente de EE. UU.", periodo="2026-10", unidad="%",
    valor=0.3, fecha_publicacion=None, url="https://www.bls.gov", localizador="Tabla A",
    base_comparacion="mensual", desestacionalizado=True,
)
COMUNICADO_OCT = DocumentoFed(
    source_id=COMUNICADO, fecha_reunion=date(2026, 10, 28),
    fecha_publicacion=datetime.fromisoformat("2026-10-28T14:00:00-04:00"),
    url="https://www.federalreserve.gov", titulo="Statement", fragmento="...", tipo="comunicado",
)


def ultimo_cambio(valor: float, vigor: str) -> DatoMacro:
    return DatoMacro(
        source_id=f"alfred-dfedtaru-cambio-{vigor}", indicador=ULTIMO_CAMBIO, periodo=vigor,
        unidad="pb", valor=valor, fecha_publicacion=None, url="https://alfred", localizador="",
        base_comparacion="cambio", desestacionalizado=False,
    )


class EquivalenteAnualTests(unittest.TestCase):
    def test_solo_para_variaciones_mensuales_en_porcentaje(self) -> None:
        self.assertEqual(equivalente_anual(IPC), 3.7)
        self.assertEqual(equivalente_anual(replace(IPC, valor=0.2)), 2.4)
        self.assertIsNone(equivalente_anual(replace(IPC, base_comparacion="interanual")))
        self.assertIsNone(equivalente_anual(replace(IPC, unidad="puestos")))

    def test_el_mensaje_al_modelo_lleva_el_equivalente(self) -> None:
        evidencia = ResultadoEvidencia(
            banco="Fed", fecha_reunion=date(2026, 12, 9),
            as_of=datetime.fromisoformat("2026-12-08T23:59:00-05:00"),
            evidencia=[COMUNICADO_OCT, IPC], avisos=[],
        )
        self.assertIn('"equivalente_anual_pct": 3.7', registros_json(evidencia))

    def test_detecta_la_inflacion_mensual_leida_como_baja(self) -> None:
        for razonamiento, dudosa in (
            ("La inflación subyacente es muy baja (0,3 %), lo que abre la puerta a bajar.", True),
            ("El IPC de 0,3 % mensual muestra una presión inflacionaria tenue.", True),
            ("La inflación sigue por encima del objetivo; presión a la baja en el empleo.", False),
            ("El empleo es débil. La inflación del 3,7 % anual sigue alta.", False),
        ):
            with self.subTest(razonamiento=razonamiento):
                self.assertEqual(bool(lecturas_dudosas(razonamiento, [IPC])), dudosa)
        # Con un 0,1 % mensual (1,2 % anual) llamarla baja es correcto.
        self.assertFalse(lecturas_dudosas("La inflación es muy baja.", [replace(IPC, valor=0.1)]))


class InerciaTests(unittest.TestCase):
    def test_cambio_de_la_reunion_anterior(self) -> None:
        for cambio, vigor, esperado in (
            (25, "2026-10-29", 25),   # rigió al día siguiente del comunicado: fue suyo
            (25, "2026-09-17", 0),    # fue en una reunión anterior: en octubre se mantuvo
        ):
            with self.subTest(vigor=vigor):
                registros = [COMUNICADO_OCT, ultimo_cambio(cambio, vigor)]
                self.assertEqual(cambio_reunion_anterior(registros), esperado)
        self.assertIsNone(cambio_reunion_anterior([COMUNICADO_OCT]))

    def test_mezcla_conserva_citas_y_suma_uno(self) -> None:
        propuesta = borrador({0: 0.2, -25: 0.5, -50: 0.3}).a_propuesta(solicitud())
        mezcla = mezclar(propuesta, inercia(0), 0.5)
        probabilidades = {e.cambio_pb: e.probabilidad for e in mezcla.escenarios}
        self.assertEqual(probabilidades, {-50: 0.15, -25: 0.3, 0: 0.5, 25: 0.05})
        self.assertEqual(mezcla.referencias, propuesta.referencias)
        self.assertEqual(mezcla.direccion, "mantener")

    def test_si_desaparecen_los_extremos_se_quita_su_justificacion(self) -> None:
        propuesta = borrador(
            {0: 0.3, -25: 0.5, -75: 0.2}, justificacion=(ACTA, EMPLEO)
        ).a_propuesta(solicitud())
        self.assertEqual(mezclar(propuesta, inercia(0), 0.0).justificacion_extrema, [])


class CalibradorTests(unittest.IsolatedAsyncioTestCase):
    async def test_el_analista_calibra_y_lo_cuenta_en_un_evento(self) -> None:
        eventos = []
        async with HerramientasMCP(crear_servidor()) as herramientas:
            modelo = PronosticadorGuionado(borrador({-25: 1.0}))
            analista = Analista(herramientas, modelo, calibrador=Calibrador(0.5))
            propuesta = await analista.prever(solicitud(), eventos.append)
        # La copia local no trae el último cambio del tipo: sin referencia no se mezcla.
        [calibracion] = [e for e in eventos if e.tipo == "calibracion"]
        self.assertFalse(calibracion.datos["aplicada"])
        self.assertEqual(propuesta.direccion, "bajada")

    def test_aplicar_con_reunion_anterior_conocida(self) -> None:
        evidencia = ResultadoEvidencia(
            banco="Fed", fecha_reunion=date(2026, 12, 9),
            as_of=datetime.fromisoformat("2026-12-08T23:59:00-05:00"),
            evidencia=[COMUNICADO_OCT, ultimo_cambio(25, "2026-09-17")], avisos=[],
        )
        propuesta = borrador({-25: 1.0}).a_propuesta(solicitud())
        calibrada, datos = Calibrador(0.5).aplicar(propuesta, evidencia)
        self.assertTrue(datos["aplicada"])
        self.assertEqual(datos["cambio_reunion_anterior_pb"], 0)
        self.assertEqual(datos["final"], {"-25": 0.55, "0": 0.4, "25": 0.05})
        self.assertEqual(calibrada.direccion, "bajada")


class AuditorLecturaTests(unittest.IsolatedAsyncioTestCase):
    async def test_avisa_si_el_razonamiento_llama_baja_a_una_inflacion_alta(self) -> None:
        propuesta = borrador({0: 0.6, -25: 0.4}).model_copy(update={
            "razonamiento": "La inflación subyacente es muy baja, 0,3 %; el empleo cae."
        }).a_propuesta(solicitud())
        async with HerramientasMCP(crear_servidor()) as herramientas:
            dictamen = await Auditor(herramientas).auditar(SolicitudAuditoria(propuesta=propuesta))
        self.assertEqual(dictamen.estado, "con_observaciones")
        [aviso] = dictamen.observaciones
        self.assertEqual(aviso.tipo, "interpretacion")
        self.assertIn("equivale a un 3.7 % anual", aviso.mensaje)


if __name__ == "__main__":
    unittest.main()
