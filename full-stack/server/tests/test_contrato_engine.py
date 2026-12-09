import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from modules.data_plane.domain.sensibilidad import ResultadoSensibilidad, calcular_sensibilidad
from modules.data_plane.infrastructure.evidencia_local import ARCHIVO_DEMO, leer_copia_local
from modules.engine.domain.dictamen import Dictamen
from modules.engine.domain.eventos import Evento
from modules.engine.domain.prevision import (
    CAMBIOS_ADMITIDOS,
    PropuestaProbabilistica,
    SolicitudPrevision,
    problemas_con_evidencia,
)

EJEMPLO = (
    Path(__file__).parents[1]
    / "modules/engine/infrastructure/data/ejemplo_flujo_fed_2026-12-09.json"
)
COMUNICADO = "fed-comunicado-2026-10-28"
ACTA = "fed-acta-2026-10-28"
IPC = "bls-cpi-subyacente-2026-10-mensual-20261110"
EMPLEO = "bls-empleo-no-agricola-2026-11-mensual-20261204"


def propuesta(rejilla: dict[int, float], **cambios) -> PropuestaProbabilistica:
    datos = {
        "run_id": "run-prueba",
        "banco": "Fed",
        "fecha_reunion": "2026-12-09",
        "as_of": "2026-12-08T19:00:00+01:00",
        "escenarios": [{"cambio_pb": c, "probabilidad": p} for c, p in rejilla.items()],
        "referencias": [COMUNICADO, ACTA, IPC, EMPLEO],
        "razonamiento": "Prueba.",
    }
    return PropuestaProbabilistica.model_validate(datos | cambios)


class EscenariosTests(unittest.TestCase):
    def test_la_rejilla_va_de_menos_100_a_mas_100_en_pasos_de_25(self) -> None:
        self.assertEqual(CAMBIOS_ADMITIDOS, (-100, -75, -50, -25, 0, 25, 50, 75, 100))

    def test_rechaza_cambios_fuera_de_la_rejilla(self) -> None:
        for cambio in (10, 125, -150):
            with self.subTest(cambio=cambio), self.assertRaises(ValidationError):
                propuesta({cambio: 1.0})

    def test_las_probabilidades_deben_sumar_uno(self) -> None:
        with self.assertRaisesRegex(ValidationError, "sumar 1"):
            propuesta({0: 0.6, -25: 0.3})
        propuesta({0: 0.1, -25: 0.2, 25: 0.7})  # 0.1 + 0.2 + 0.7 no es exacto en coma flotante

    def test_rechaza_escenarios_repetidos_y_ordena_los_validos(self) -> None:
        with self.assertRaises(ValidationError):
            propuesta({}, escenarios=[
                {"cambio_pb": 0, "probabilidad": 0.5}, {"cambio_pb": 0, "probabilidad": 0.5}
            ])
        ordenada = propuesta({25: 0.2, -25: 0.3, 0: 0.5})
        self.assertEqual([e.cambio_pb for e in ordenada.escenarios], [-25, 0, 25])


class EscenariosExtremosTests(unittest.TestCase):
    def test_un_movimiento_de_100_pb_exige_dos_fuentes(self) -> None:
        with self.assertRaisesRegex(ValidationError, "al menos 2 fuentes"):
            propuesta({0: 0.8, -100: 0.2})
        with self.assertRaisesRegex(ValidationError, "al menos 2 fuentes"):
            propuesta({0: 0.8, -100: 0.2}, justificacion_extrema=[EMPLEO])
        valida = propuesta({0: 0.8, -100: 0.2}, justificacion_extrema=[EMPLEO, ACTA])
        self.assertAlmostEqual(valida.probabilidad_extrema, 0.2)

    def test_75_pb_tambien_es_extremo_y_50_no(self) -> None:
        with self.assertRaises(ValidationError):
            propuesta({0: 0.9, 75: 0.1})
        self.assertEqual(propuesta({0: 0.9, 50: 0.1}).probabilidad_extrema, 0)

    def test_la_justificacion_sobra_sin_escenario_extremo(self) -> None:
        with self.assertRaisesRegex(ValidationError, "sobra"):
            propuesta({0: 1.0}, justificacion_extrema=[EMPLEO, ACTA])

    def test_la_justificacion_debe_estar_en_las_referencias(self) -> None:
        with self.assertRaisesRegex(ValidationError, "referencias"):
            propuesta({0: 0.8, 100: 0.2}, justificacion_extrema=[EMPLEO, "inventada"])

    def test_con_la_evidencia_exige_un_dato_macro_y_un_documento_fed(self) -> None:
        _, evidencia = leer_copia_local(ARCHIVO_DEMO)
        solo_cifras = propuesta({0: 0.8, -100: 0.2}, justificacion_extrema=[EMPLEO, IPC])
        self.assertIn("documento", " ".join(problemas_con_evidencia(solo_cifras, evidencia)))
        mixta = propuesta({0: 0.8, -100: 0.2}, justificacion_extrema=[EMPLEO, ACTA])
        self.assertEqual(problemas_con_evidencia(mixta, evidencia), [])


class DerivadosTests(unittest.TestCase):
    def test_direccion_por_probabilidad_acumulada(self) -> None:
        # El escenario suelto más probable es mantener, pero la bajada acumula más.
        p = propuesta({0: 0.4, -25: 0.35, -50: 0.25})
        self.assertEqual(p.direccion, "bajada")
        self.assertAlmostEqual(p.cambio_esperado_pb, -21.25)

    def test_los_empates_favorecen_mantener_y_luego_el_valor_esperado(self) -> None:
        self.assertEqual(propuesta({0: 0.5, 25: 0.5}).direccion, "mantener")
        self.assertEqual(propuesta({-25: 0.5, 50: 0.5}).direccion, "subida")
        self.assertEqual(propuesta({-25: 0.5, 25: 0.5}).direccion, "mantener")

    def test_impacto_esperado_solo_cuando_todos_los_escenarios_lo_tienen(self) -> None:
        p = propuesta({-25: 0.4, 0: 0.6})
        self.assertIsNone(p.impacto_esperado)
        with self.assertRaisesRegex(ValueError, "Falta"):
            p.con_sensibilidad({-25: calcular_sensibilidad(1_000_000, 5, -25)})
        completa = p.con_sensibilidad(
            {c: calcular_sensibilidad(1_000_000, 5, c) for c in (-25, 0)}
        )
        # Bajar 25 pb con duración 5 revaloriza la cartera un 1,25 %.
        self.assertEqual(
            completa.impacto_esperado,
            ResultadoSensibilidad(impacto_pct=0.5, impacto_monetario=5000.0),
        )

    def test_referencias_que_no_estan_en_el_corte(self) -> None:
        _, evidencia = leer_copia_local(ARCHIVO_DEMO)
        p = propuesta({0: 1.0}, referencias=[COMUNICADO, "fed-acta-2026-12-09"])
        self.assertEqual(
            problemas_con_evidencia(p, evidencia),
            ["La referencia fed-acta-2026-12-09 no está en la evidencia del corte."],
        )

    def test_una_cifra_citada_necesita_su_referencia(self) -> None:
        cifra = {
            "source_id": IPC, "indicador": "IPC subyacente de EE. UU.", "periodo": "2026-10",
            "valor": 0.3, "unidad": "%", "base_comparacion": "mensual",
            "desestacionalizado": True,
        }
        with self.assertRaisesRegex(ValidationError, "sin referencia"):
            propuesta({0: 1.0}, referencias=[COMUNICADO], cifras_citadas=[cifra])


class SolicitudTests(unittest.TestCase):
    def test_reutiliza_las_reglas_de_corte_del_data_plane(self) -> None:
        base = {
            "run_id": "r", "banco": "Fed", "fecha_reunion": "2026-12-09",
            "cartera": {"valor_mercado": 1, "duracion_modificada": 1},
        }
        for as_of in ("2026-12-08T19:00:00", "2026-12-10T19:00:00+00:00"):
            with self.subTest(as_of=as_of), self.assertRaises(ValidationError):
                SolicitudPrevision.model_validate(base | {"as_of": as_of})
        with self.assertRaises(ValidationError):
            SolicitudPrevision.model_validate(
                base | {"as_of": "2026-12-08T19:00:00Z", "banco": "BCE"}
            )


class DictamenTests(unittest.TestCase):
    def test_el_estado_se_deduce_de_la_peor_observacion(self) -> None:
        def dictamen(*severidades: str) -> Dictamen:
            return Dictamen(run_id="r", observaciones=[
                {"tipo": "cifra", "severidad": s, "mensaje": "m"} for s in severidades
            ])

        self.assertEqual(dictamen().estado, "aprobado")
        self.assertEqual(dictamen("info").estado, "aprobado")
        self.assertEqual(dictamen("info", "aviso").estado, "con_observaciones")
        self.assertEqual(dictamen("aviso", "grave").estado, "rechazado")


class EjemploContratoTests(unittest.TestCase):
    """El JSON de ejemplo es el acuerdo con data plane e interfaz: debe seguir siendo válido."""

    def setUp(self) -> None:
        self.ejemplo = json.loads(EJEMPLO.read_text(encoding="utf-8"))

    def test_cada_mensaje_se_lee_y_se_reescribe_igual(self) -> None:
        for clave, modelo in (
            ("solicitud", SolicitudPrevision),
            ("propuesta", PropuestaProbabilistica),
            ("dictamen", Dictamen),
        ):
            with self.subTest(clave=clave):
                leido = modelo.model_validate(self.ejemplo[clave])
                self.assertEqual(leido.model_dump(mode="json"), self.ejemplo[clave])
        for evento in self.ejemplo["eventos"]:
            Evento.model_validate(evento)

    def test_la_propuesta_cita_solo_la_evidencia_del_mcp_y_comparte_run_id(self) -> None:
        _, evidencia = leer_copia_local(ARCHIVO_DEMO)
        p = PropuestaProbabilistica.model_validate(self.ejemplo["propuesta"])
        self.assertEqual(problemas_con_evidencia(p, evidencia), [])
        ids = {self.ejemplo[k]["run_id"] for k in ("solicitud", "propuesta", "dictamen")}
        ids |= {e["run_id"] for e in self.ejemplo["eventos"]}
        self.assertEqual(ids, {"run-2026-12-09-demo"})

    def test_la_sensibilidad_coincide_con_el_calculo_del_mcp(self) -> None:
        cartera = self.ejemplo["solicitud"]["cartera"]
        for escenario in self.ejemplo["propuesta"]["escenarios"]:
            esperado = calcular_sensibilidad(
                cartera["valor_mercado"], cartera["duracion_modificada"], escenario["cambio_pb"]
            )
            self.assertEqual(ResultadoSensibilidad(**escenario["sensibilidad"]), esperado)


if __name__ == "__main__":
    unittest.main()
