import os
import unittest
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from apps.data_mcp import crear_servidor
from modules.data_plane.application.obtener_evidencia import filtrar_evidencia
from modules.data_plane.domain.evidencia import DatoMercado, ResultadoEvidencia
from modules.data_plane.domain.sensibilidad import ResultadoSensibilidad
from modules.data_plane.domain.verificacion import AfirmacionCifra
from modules.data_plane.infrastructure.paginas import Paginas
from modules.engine.application.analista import (
    Analista,
    PropuestaInvalida,
    ProveedorNoDisponible,
    RespuestaModelo,
    SinEvidencia,
)
from modules.engine.domain.eventos import Evento
from modules.engine.domain.prevision import BorradorPropuesta, SolicitudPrevision
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from modules.engine.infrastructure.instrucciones import mensaje

COMUNICADO = "fed-comunicado-2026-10-28"
ACTA = "fed-acta-2026-10-28"
IPC = "bls-cpi-subyacente-2026-10-mensual-20261110"
EMPLEO = "bls-empleo-no-agricola-2026-11-mensual-20261204"
CIFRA_IPC = {
    "source_id": IPC, "indicador": "IPC subyacente de EE. UU.", "periodo": "2026-10",
    "valor": 0.3, "unidad": "%", "base_comparacion": "mensual", "desestacionalizado": True,
}


def solicitud(fecha_reunion: str = "2026-12-09") -> SolicitudPrevision:
    return SolicitudPrevision(
        run_id="run-prueba", banco="Fed", fecha_reunion=fecha_reunion,
        as_of="2026-12-08T19:00:00+01:00",
        cartera={"valor_mercado": 10_000_000, "duracion_modificada": 6.5},
    )


def borrador(
    escenarios: dict[int, float], referencias: Sequence[str] = (COMUNICADO, ACTA, IPC, EMPLEO),
    justificacion: Sequence[str] = (), cifras: Sequence[dict] = (CIFRA_IPC,),
) -> BorradorPropuesta:
    return BorradorPropuesta(
        escenarios=[{"cambio_pb": c, "probabilidad": p} for c, p in escenarios.items()],
        referencias=list(referencias), cifras_citadas=list(cifras),
        justificacion_extrema=list(justificacion), razonamiento="Razonamiento de prueba.",
    )


class PronosticadorGuionado:
    """Devuelve borradores fijos en orden y registra lo que recibe."""

    def __init__(self, *respuestas: BorradorPropuesta | Exception) -> None:
        self.respuestas = list(respuestas)
        self.llamadas: list[tuple[ResultadoEvidencia, list[str]]] = []

    async def proponer(self, solicitud, evidencia, correcciones) -> RespuestaModelo:
        self.llamadas.append((evidencia, list(correcciones)))
        respuesta = self.respuestas.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        return RespuestaModelo(respuesta, "guionado", tokens_entrada=100, tokens_salida=50)


class AnalistaTests(unittest.IsolatedAsyncioTestCase):
    """El analista completo con el servidor MCP real en proceso y un modelo guionado."""

    def setUp(self) -> None:
        self.eventos: list[Evento] = []

    async def prever(self, pronosticador, peticion: SolicitudPrevision | None = None):
        # La sesión MCP se abre y se cierra en la misma tarea, como exige anyio.
        async with HerramientasMCP(crear_servidor()) as herramientas:
            analista = Analista(herramientas, pronosticador)
            return await analista.prever(peticion or solicitud(), self.eventos.append)

    def tipos(self) -> list[str]:
        return [evento.tipo for evento in self.eventos]

    def servidor_con_mercado(self, mercado):
        carpeta = TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        fuentes = patch(
            "apps.data_mcp.consultar_fuentes_fed",
            side_effect=lambda consulta, *_args, **_kwargs: filtrar_evidencia(consulta, ()),
        )
        fuentes.start()
        self.addCleanup(fuentes.stop)
        return crear_servidor(paginas=Paginas(Path(carpeta.name) / "cache.sqlite3"), mercado=mercado)

    async def test_flujo_completo_con_sensibilidad_y_eventos(self) -> None:
        modelo = PronosticadorGuionado(borrador({0: 0.6, -25: 0.3, -50: 0.07, 25: 0.03}))
        propuesta = await self.prever(modelo)

        evidencia, correcciones = modelo.llamadas[0]
        self.assertEqual(
            {registro.source_id for registro in evidencia.evidencia},
            {COMUNICADO, ACTA, IPC, EMPLEO},
        )
        self.assertEqual(correcciones, [])
        self.assertEqual(propuesta.run_id, "run-prueba")
        self.assertEqual(propuesta.direccion, "mantener")
        self.assertAlmostEqual(propuesta.cambio_esperado_pb, -10.25)
        # Cada escenario trae el impacto calculado por la herramienta MCP.
        self.assertEqual(
            propuesta.escenarios[0].sensibilidad,
            ResultadoSensibilidad(impacto_pct=3.25, impacto_monetario=325000.0),
        )
        self.assertAlmostEqual(propuesta.impacto_esperado.impacto_monetario, 66625.0)

        self.assertEqual(self.tipos(), ["solicitud", "evidencia", "propuesta", "sensibilidad"])
        self.assertEqual([e.secuencia for e in self.eventos], [0, 1, 2, 3])
        self.assertEqual({e.run_id for e in self.eventos}, {"run-prueba"})
        propuesta_emitida = self.eventos[2]
        self.assertEqual(propuesta_emitida.datos["tokens_entrada"], 100)
        self.assertIsNotNone(propuesta_emitida.duracion_ms)

    async def test_envia_y_verifica_el_dato_de_mercado_como_evidencia_del_mismo_corte(self) -> None:
        peticion = solicitud().model_copy(update={"modo": "hibrido"})
        dato = DatoMercado(
            source_id="polymarket-fed-25-bps-increase", indicador="Probabilidad implícita de una subida de 25 pb",
            periodo="2026-12-09", unidad="%", valor=97.95, fecha_publicacion=peticion.as_of,
            url="https://polymarket.com/event/fed-decision-in-december", localizador="25 bps increase",
        )
        cifra = {campo: getattr(dato, campo) for campo in AfirmacionCifra.__dataclass_fields__}
        mercado = Mock()
        mercado.consultar.side_effect = lambda consulta: filtrar_evidencia(consulta, [dato])
        modelo = PronosticadorGuionado(
            borrador({0: 0.1, 25: 0.9}, referencias=[ACTA, dato.source_id], cifras=[cifra]),
        )
        async with HerramientasMCP(self.servidor_con_mercado(mercado)) as herramientas:
            analista = Analista(herramientas, modelo)
            propuesta = await analista.prever(peticion, self.eventos.append)
            verificacion = await herramientas.verificar_cifra(peticion, AfirmacionCifra(**cifra))

        consulta, = mercado.consultar.call_args_list[0].args
        self.assertEqual((consulta.fecha_reunion, consulta.as_of), (peticion.fecha_reunion, peticion.as_of))
        evidencia, _ = modelo.llamadas[0]
        self.assertIn(dato, evidencia.evidencia)
        prompt = mensaje(peticion, evidencia, [])
        self.assertIn('"tipo": "mercado"', prompt)
        self.assertIn('"valor": 97.95', prompt)
        self.assertIn(ACTA, prompt)
        self.assertEqual(self.tipos(), ["solicitud", "evidencia", "propuesta", "sensibilidad"])
        self.assertIn(dato.source_id, self.eventos[1].datos["source_ids"])
        self.assertEqual(verificacion.estado, "verificada")
        self.assertEqual(propuesta.direccion, "subida")

    async def test_continua_con_las_fuentes_oficiales_si_falla_polymarket(self) -> None:
        peticion = solicitud().model_copy(update={"modo": "hibrido"})
        mercado = Mock()
        mercado.consultar.side_effect = lambda consulta: filtrar_evidencia(consulta, (), ["Polymarket no responde."])
        modelo = PronosticadorGuionado(borrador({0: 0.6, 25: 0.4}))
        async with HerramientasMCP(self.servidor_con_mercado(mercado)) as herramientas:
            propuesta = await Analista(herramientas, modelo).prever(peticion, self.eventos.append)

        self.assertIn("Polymarket no responde.", self.eventos[1].datos["avisos"])
        self.assertEqual(propuesta.direccion, "mantener")

    async def test_movimiento_de_100_pb_bien_respaldado(self) -> None:
        modelo = PronosticadorGuionado(
            borrador({-100: 0.55, -50: 0.3, 0: 0.15}, justificacion=[EMPLEO, ACTA])
        )
        propuesta = await self.prever(modelo)
        self.assertEqual(propuesta.direccion, "bajada")
        self.assertAlmostEqual(propuesta.probabilidad_extrema, 0.55)
        self.assertAlmostEqual(propuesta.escenarios[0].sensibilidad.impacto_pct, 6.5)

    async def test_corrige_una_propuesta_que_no_suma_uno(self) -> None:
        modelo = PronosticadorGuionado(
            borrador({0: 0.6, -25: 0.3}), borrador({0: 0.7, -25: 0.3})
        )
        propuesta = await self.prever(modelo)
        self.assertAlmostEqual(propuesta.probabilidad_por_direccion["mantener"], 0.7)
        problemas = modelo.llamadas[1][1]
        self.assertTrue(any("sumar 1" in problema for problema in problemas), problemas)
        self.assertEqual(
            self.tipos(), ["solicitud", "evidencia", "correccion", "propuesta", "sensibilidad"]
        )

    async def test_corrige_un_extremo_sin_documento_de_la_fed(self) -> None:
        # Pasa las reglas propias de la propuesta pero no las de la evidencia del MCP.
        modelo = PronosticadorGuionado(
            borrador({-100: 0.2, 0: 0.8}, justificacion=[EMPLEO, IPC]),
            borrador({-50: 0.2, 0: 0.8}),
        )
        propuesta = await self.prever(modelo)
        self.assertEqual(propuesta.probabilidad_extrema, 0)
        self.assertIn("documento de la Fed", " ".join(modelo.llamadas[1][1]))

    async def test_se_rinde_tras_dos_intentos_invalidos(self) -> None:
        inventada = borrador({0: 1.0}, referencias=[COMUNICADO, "fed-acta-inventada"], cifras=[])
        modelo = PronosticadorGuionado(inventada, inventada)
        with self.assertRaises(PropuestaInvalida) as contexto:
            await self.prever(modelo)
        self.assertIn("fed-acta-inventada", contexto.exception.problemas[0])
        self.assertEqual(self.tipos()[-3:], ["correccion", "correccion", "error"])

    async def test_sin_evidencia_no_llama_al_modelo(self) -> None:
        modelo = PronosticadorGuionado()
        with self.assertRaises(SinEvidencia):
            await self.prever(modelo, solicitud(fecha_reunion="2026-12-17"))
        self.assertEqual(modelo.llamadas, [])
        self.assertEqual(self.tipos(), ["solicitud", "evidencia", "error"])

    async def test_un_fallo_del_proveedor_se_emite_como_error(self) -> None:
        modelo = PronosticadorGuionado(ProveedorNoDisponible("Límite de uso de Claude agotado."))
        with self.assertRaises(ProveedorNoDisponible):
            await self.prever(modelo)
        self.assertEqual(self.eventos[-1].tipo, "error")
        self.assertEqual(self.eventos[-1].datos["tipo"], "ProveedorNoDisponible")


class AnalistaStdioTests(unittest.IsolatedAsyncioTestCase):
    """El mismo flujo con apps/data_mcp.py como subproceso, igual que en la demo."""

    async def test_flujo_completo_por_stdio(self) -> None:
        async with HerramientasMCP() as herramientas:
            modelo = PronosticadorGuionado(borrador({0: 0.6, -25: 0.4}))
            propuesta = await Analista(herramientas, modelo).prever(solicitud())
        self.assertEqual(len(modelo.llamadas[0][0].evidencia), 4)
        self.assertAlmostEqual(propuesta.impacto_esperado.impacto_monetario, 65000.0)


@unittest.skipUnless(
    os.environ.get("ANALISTA_EN_VIVO") == "1" and os.environ.get("ANTHROPIC_API_KEY"),
    "Llama a la API de Claude y tiene coste: activar con ANALISTA_EN_VIVO=1 y ANTHROPIC_API_KEY.",
)
class AnalistaEnVivoTests(unittest.IsolatedAsyncioTestCase):
    async def test_claude_entrega_una_propuesta_valida(self) -> None:
        from modules.engine.infrastructure.pronosticador_claude import PronosticadorClaude

        async with HerramientasMCP(crear_servidor()) as herramientas:
            propuesta = await Analista(herramientas, PronosticadorClaude()).prever(solicitud())
        self.assertIsNotNone(propuesta.impacto_esperado)
        print("\n" + propuesta.model_dump_json(indent=2))


if __name__ == "__main__":
    unittest.main()
