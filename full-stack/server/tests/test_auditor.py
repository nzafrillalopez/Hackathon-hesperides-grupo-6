import os
import unittest
from collections.abc import Sequence
from dataclasses import replace

import httpx

from apps.data_mcp import crear_servidor
from modules.engine.application.analista import (
    Analista,
    ErrorHerramienta,
    Generacion,
    ProveedorNoDisponible,
)
from modules.engine.application.auditor import Auditor, AuditorNoDisponible
from modules.engine.application.coordinador import Coordinador
from modules.engine.domain.dictamen import (
    Dictamen,
    Observacion,
    RevisionRazonamiento,
    SolicitudAuditoria,
)
from modules.engine.domain.prevision import PropuestaProbabilistica
from modules.engine.infrastructure.a2a_auditor import ClienteAuditorA2A, crear_app_auditor
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from modules.engine.infrastructure.instrucciones import SISTEMA_AUDITOR, mensaje_revision
from tests.test_analista import (
    ACTA,
    CIFRA_IPC,
    COMUNICADO,
    EMPLEO,
    IPC,
    PronosticadorGuionado,
    borrador,
    solicitud,
)

URL = "http://auditor.prueba"
CIFRA_EMPLEO = {
    "source_id": EMPLEO, "indicador": "Empleo no agrícola de EE. UU.", "periodo": "2026-11",
    "valor": -6000, "unidad": "puestos", "base_comparacion": "mensual",
    "desestacionalizado": True,
}


def propuesta(
    escenarios: dict[int, float] | None = None,
    referencias: Sequence[str] = (COMUNICADO, ACTA, IPC, EMPLEO),
    cifras: Sequence[dict] = (CIFRA_IPC, CIFRA_EMPLEO),
) -> PropuestaProbabilistica:
    return borrador(
        escenarios or {0: 0.6, -25: 0.3, 25: 0.1}, referencias=referencias, cifras=cifras
    ).a_propuesta(solicitud())


class RevisorGuionado:
    def __init__(self, resultado: RevisionRazonamiento | Exception) -> None:
        self.resultado = resultado
        self.peticiones: list[tuple[str, str]] = []

    async def generar(self, sistema, texto, formato):
        self.peticiones.append((sistema, texto))
        assert formato is RevisionRazonamiento
        if isinstance(self.resultado, Exception):
            raise self.resultado
        return Generacion(self.resultado, "revisor-guionado", 900, 200)


def revision(*observaciones: dict) -> RevisionRazonamiento:
    return RevisionRazonamiento(observaciones=list(observaciones))


class AuditorTests(unittest.IsolatedAsyncioTestCase):
    """El auditor con su propia sesión MCP real en proceso."""

    async def auditar(self, prop: PropuestaProbabilistica, revisor=None) -> Dictamen:
        async with HerramientasMCP(crear_servidor()) as herramientas:
            auditor = Auditor(
                herramientas, revisor,
                sistema_revision=SISTEMA_AUDITOR, mensaje_revision=mensaje_revision,
            )
            return await auditor.auditar(SolicitudAuditoria(propuesta=prop))

    async def test_propuesta_correcta_aprobada_con_cifras_verificadas_por_mcp(self) -> None:
        dictamen = await self.auditar(propuesta())
        self.assertEqual(dictamen.estado, "aprobado")
        self.assertEqual(dictamen.run_id, "run-prueba")
        self.assertEqual([v.estado for v in dictamen.verificaciones], ["verificada"] * 2)
        self.assertIn("bls.gov", dictamen.verificaciones[0].url)
        self.assertIsNone(dictamen.modelo_revision)
        self.assertGreater(dictamen.duracion_ms, 0)

    async def test_cifra_con_base_equivocada_rechaza(self) -> None:
        interanual = CIFRA_IPC | {"base_comparacion": "interanual"}
        dictamen = await self.auditar(propuesta(cifras=[interanual]))
        self.assertEqual(dictamen.estado, "rechazado")
        [grave] = dictamen.observaciones
        self.assertEqual((grave.tipo, grave.source_id), ("cifra", IPC))
        self.assertIn("base_comparacion: citado 'interanual', fuente 'mensual'", grave.mensaje)
        self.assertEqual(dictamen.graves(), [grave.mensaje])

    async def test_signo_cambiado_del_empleo_rechaza(self) -> None:
        dictamen = await self.auditar(propuesta(cifras=[CIFRA_EMPLEO | {"valor": 6000}]))
        self.assertEqual(dictamen.estado, "rechazado")
        self.assertIn("valor: citado 6000", dictamen.observaciones[0].mensaje)

    async def test_referencia_inexistente_rechaza(self) -> None:
        dictamen = await self.auditar(
            propuesta(referencias=[COMUNICADO, "fed-acta-2026-12-09"], cifras=[])
        )
        self.assertEqual(dictamen.estado, "rechazado")
        self.assertEqual(dictamen.observaciones[0].tipo, "referencia")

    async def test_avisos_de_calibracion(self) -> None:
        dictamen = await self.auditar(propuesta({0: 0.97, -25: 0.03}))
        self.assertEqual(dictamen.estado, "con_observaciones")
        self.assertEqual(dictamen.observaciones[0].tipo, "calibracion")
        self.assertIn("97%", dictamen.observaciones[0].mensaje)

    async def test_la_revision_del_razonamiento_solo_avisa(self) -> None:
        revisor = RevisorGuionado(revision(
            {"tipo": "interpretacion", "severidad": "aviso", "source_id": IPC,
             "mensaje": "Lee el 0,3 % mensual como inflación muy baja."},
            {"tipo": "coherencia", "severidad": "info", "source_id": "inventado",
             "mensaje": "Matiz menor."},
            {"tipo": "coherencia", "severidad": "info", "source_id": "", "mensaje": "   "},
        ))
        dictamen = await self.auditar(propuesta(), revisor)
        self.assertEqual(dictamen.estado, "con_observaciones")
        self.assertEqual(dictamen.modelo_revision, "revisor-guionado")
        interpretacion, matiz = dictamen.observaciones
        self.assertEqual((interpretacion.tipo, interpretacion.source_id), ("interpretacion", IPC))
        # Un source_id que no está en la evidencia no se enlaza; uno vacío se descarta.
        self.assertIsNone(matiz.source_id)
        sistema, texto = revisor.peticiones[0]
        self.assertIs(sistema, SISTEMA_AUDITOR)
        self.assertIn("Razonamiento del analista: Razonamiento de prueba.", texto)
        self.assertIn("-25 pb: 30%", texto)

    async def test_si_el_revisor_no_esta_disponible_el_dictamen_sale_igual(self) -> None:
        revisor = RevisorGuionado(ProveedorNoDisponible("Cuota local de gemini agotada."))
        dictamen = await self.auditar(propuesta(), revisor)
        self.assertEqual(dictamen.estado, "aprobado")
        [nota] = dictamen.observaciones
        self.assertEqual((nota.tipo, nota.severidad), ("revision", "info"))
        self.assertIn("Cuota local de gemini agotada", nota.mensaje)
        self.assertIsNone(dictamen.modelo_revision)

    async def test_el_dictamen_cuenta_que_la_revision_uso_un_respaldo(self) -> None:
        class ConRespaldo(RevisorGuionado):
            async def generar(self, sistema, texto, formato):
                generacion = await super().generar(sistema, texto, formato)
                return replace(generacion, fallos_previos=("gemini: no respondió en 25 s",))

        dictamen = await self.auditar(propuesta(), ConRespaldo(revision()))
        self.assertEqual(dictamen.estado, "aprobado")
        [nota] = dictamen.observaciones
        self.assertIn("revisor-guionado porque antes fallaron: gemini", nota.mensaje)


class TransporteContador(httpx.AsyncBaseTransport):
    """Transporte hacia la app ASGI que cuenta las peticiones por ruta."""

    def __init__(self, app) -> None:
        self.interno = httpx.ASGITransport(app=app)
        self.rutas: list[str] = []

    async def handle_async_request(self, peticion: httpx.Request) -> httpx.Response:
        self.rutas.append(peticion.url.path)
        return await self.interno.handle_async_request(peticion)


class AuditorRoto:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def auditar(self, solicitud):
        raise self.error


class A2ATests(unittest.IsolatedAsyncioTestCase):
    """El auditor publicado como agente A2A real, en memoria y sin abrir puertos."""

    async def test_ida_y_vuelta_por_a2a(self) -> None:
        prop = propuesta(cifras=[CIFRA_IPC | {"base_comparacion": "interanual"}])
        async with HerramientasMCP(crear_servidor()) as herramientas:
            auditor = Auditor(herramientas)
            directo = await auditor.auditar(SolicitudAuditoria(propuesta=prop))
            transporte = TransporteContador(crear_app_auditor(auditor, URL))
            async with ClienteAuditorA2A(URL, transporte=transporte) as cliente:
                remoto = await cliente.auditar(SolicitudAuditoria(propuesta=prop))
                await cliente.auditar(SolicitudAuditoria(propuesta=prop))

        # El dictamen cruza el protocolo sin perder nada (salvo el tiempo, que varía).
        self.assertEqual(remoto.model_copy(update={"duracion_ms": None}),
                         directo.model_copy(update={"duracion_ms": None}))
        self.assertEqual(remoto.estado, "rechazado")
        # Conexión reutilizada: la agent card se pide una sola vez para dos auditorías.
        self.assertEqual(transporte.rutas, ["/.well-known/agent-card.json", "/a2a", "/a2a"])

    async def test_abrir_por_peticion_pide_la_card_cada_vez(self) -> None:
        async with HerramientasMCP(crear_servidor()) as herramientas:
            transporte = TransporteContador(crear_app_auditor(Auditor(herramientas), URL))
            async with ClienteAuditorA2A(URL, reutilizar=False, transporte=transporte) as cliente:
                for _ in range(2):
                    dictamen = await cliente.auditar(SolicitudAuditoria(propuesta=propuesta()))
        self.assertEqual(dictamen.estado, "aprobado")
        self.assertEqual(transporte.rutas, ["/.well-known/agent-card.json", "/a2a"] * 2)

    async def test_agent_card_publicada(self) -> None:
        app = crear_app_auditor(AuditorRoto(RuntimeError()), URL)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL) as http:
            tarjeta = (await http.get("/.well-known/agent-card.json")).json()
        self.assertEqual(tarjeta["skills"][0]["id"], "auditar_propuesta")
        interfaz = tarjeta["supportedInterfaces"][0]
        self.assertEqual((interfaz["url"], interfaz["protocolBinding"]), (f"{URL}/a2a", "JSONRPC"))

    async def test_errores_del_auditor_llegan_como_no_disponible(self) -> None:
        for error, mensaje in (
            (ErrorHerramienta("verificar_cifra: caída"), "ErrorHerramienta: verificar_cifra"),
            (RuntimeError("bug"), "Fallo interno del auditor: RuntimeError"),
        ):
            with self.subTest(error=type(error).__name__):
                app = crear_app_auditor(AuditorRoto(error), URL)
                transporte = httpx.ASGITransport(app=app)
                async with ClienteAuditorA2A(URL, transporte=transporte) as cliente:
                    with self.assertRaisesRegex(AuditorNoDisponible, mensaje):
                        await cliente.auditar(SolicitudAuditoria(propuesta=propuesta()))

    async def test_auditor_caido(self) -> None:
        class SinRed(httpx.AsyncBaseTransport):
            async def handle_async_request(self, peticion):
                raise httpx.ConnectError("conexión rechazada", request=peticion)

        for reutilizar in (True, False):
            with self.subTest(reutilizar=reutilizar):
                async with ClienteAuditorA2A(URL, reutilizar, transporte=SinRed()) as cliente:
                    with self.assertRaisesRegex(AuditorNoDisponible, "agent card"):
                        await cliente.auditar(SolicitudAuditoria(propuesta=propuesta()))


class AuditorFijo:
    def __init__(self, *dictamenes: Dictamen | Exception) -> None:
        self.dictamenes = list(dictamenes)
        self.recibidas: list[SolicitudAuditoria] = []

    async def auditar(self, solicitud: SolicitudAuditoria) -> Dictamen:
        self.recibidas.append(solicitud)
        resultado = self.dictamenes.pop(0)
        if isinstance(resultado, Exception):
            raise resultado
        return resultado


def dictamen(*observaciones: tuple[str, str]) -> Dictamen:
    return Dictamen(
        run_id="run-prueba", duracion_ms=50.0,
        observaciones=[
            Observacion(tipo="cifra", severidad=severidad, mensaje=mensaje)
            for severidad, mensaje in observaciones
        ],
    )


class CoordinadorTests(unittest.IsolatedAsyncioTestCase):
    async def ejecutar(self, modelo, auditor):
        eventos = []
        async with HerramientasMCP(crear_servidor()) as herramientas:
            coordinador = Coordinador(Analista(herramientas, modelo), auditor)
            resultado = await coordinador.ejecutar(solicitud(), eventos.append)
        return resultado, eventos

    async def test_aprobado_a_la_primera(self) -> None:
        resultado, eventos = await self.ejecutar(
            PronosticadorGuionado(borrador({0: 1.0})), AuditorFijo(dictamen())
        )
        self.assertEqual((resultado.estado, resultado.rondas), ("aprobado", 1))
        self.assertEqual(
            [e.tipo for e in eventos],
            ["solicitud", "evidencia", "propuesta", "sensibilidad", "dictamen", "resultado"],
        )
        self.assertEqual([e.secuencia for e in eventos], list(range(6)))
        datos = eventos[4].datos
        self.assertEqual(datos["auditor_ms"], 50.0)
        self.assertGreaterEqual(datos["protocolo_ms"], -50.0)

    async def test_rechazo_corrige_una_vez_con_las_observaciones_graves(self) -> None:
        modelo = PronosticadorGuionado(borrador({0: 1.0}), borrador({0: 0.6, -25: 0.4}))
        auditor = AuditorFijo(
            dictamen(("grave", "La cifra de IPC no coincide."), ("aviso", "Matiz.")),
            dictamen(),
        )
        resultado, eventos = await self.ejecutar(modelo, auditor)
        self.assertEqual((resultado.estado, resultado.rondas), ("aprobado", 2))
        self.assertEqual(modelo.llamadas[1][1], ["La cifra de IPC no coincide."])
        self.assertAlmostEqual(resultado.propuesta.probabilidad_por_direccion["bajada"], 0.4)
        self.assertEqual(len(auditor.recibidas), 2)
        self.assertEqual([e.tipo for e in eventos].count("dictamen"), 2)

    async def test_si_vuelve_a_rechazar_se_entrega_rechazada(self) -> None:
        modelo = PronosticadorGuionado(borrador({0: 1.0}), borrador({0: 1.0}))
        auditor = AuditorFijo(dictamen(("grave", "Mal.")), dictamen(("grave", "Sigue mal.")))
        resultado, eventos = await self.ejecutar(modelo, auditor)
        self.assertEqual((resultado.estado, resultado.rondas), ("rechazado", 2))
        self.assertEqual(eventos[-1].datos["estado"], "rechazado")

    async def test_sin_auditor_se_entrega_no_auditada(self) -> None:
        resultado, eventos = await self.ejecutar(
            PronosticadorGuionado(borrador({0: 1.0})),
            AuditorFijo(AuditorNoDisponible("El auditor no respondió por A2A.")),
        )
        self.assertEqual((resultado.estado, resultado.dictamen), ("no_auditado", None))
        self.assertEqual(eventos[-2].datos["estado"], "no_disponible")


class FlujoCompletoTests(unittest.IsolatedAsyncioTestCase):
    async def test_analista_a2a_auditor_mcp_y_correccion(self) -> None:
        # El modelo cita primero el IPC como interanual; el auditor lo detecta por MCP, lo
        # rechaza por A2A y el analista corrige con esa observación.
        mal = borrador(
            {0: 0.6, -25: 0.4}, cifras=[CIFRA_IPC | {"base_comparacion": "interanual"}]
        )
        bien = borrador({0: 0.6, -25: 0.4})
        modelo = PronosticadorGuionado(mal, bien)
        eventos = []
        async with HerramientasMCP(crear_servidor()) as del_analista, \
                HerramientasMCP(crear_servidor()) as del_auditor:
            app = crear_app_auditor(Auditor(del_auditor), URL)
            async with ClienteAuditorA2A(URL, transporte=httpx.ASGITransport(app=app)) as a2a:
                coordinador = Coordinador(Analista(del_analista, modelo), a2a)
                resultado = await coordinador.ejecutar(solicitud(), eventos.append)

        self.assertEqual((resultado.estado, resultado.rondas), ("aprobado", 2))
        self.assertIn("base_comparacion", modelo.llamadas[1][1][0])
        self.assertEqual(resultado.dictamen.verificaciones[0].estado, "verificada")
        self.assertIsNotNone(resultado.propuesta.impacto_esperado)
        dictamenes = [e for e in eventos if e.tipo == "dictamen"]
        self.assertEqual([d.datos["estado"] for d in dictamenes], ["rechazado", "aprobado"])
        self.assertEqual({e.run_id for e in eventos}, {"run-prueba"})


@unittest.skipUnless(
    os.environ.get("ANALISTA_EN_VIVO") == "1",
    "Llama a los proveedores reales: activar con ANALISTA_EN_VIVO=1.",
)
class RevisionEnVivoTests(unittest.IsolatedAsyncioTestCase):
    async def test_el_revisor_real_detecta_la_lectura_equivocada_del_ipc(self) -> None:
        from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR
        from modules.engine.infrastructure.proveedores import cargar_entorno, crear_auditor

        cargar_entorno(RAIZ_SERVIDOR / ".env")
        prop = borrador({0: 0.55, 25: 0.3, -25: 0.15}).model_copy(update={
            "razonamiento": (
                "El FOMC mantuvo el rango. La inflación subyacente es muy baja (0,3 %), lo "
                "que abre espacio a subir, y el empleo cayó 6.000 puestos."
            )
        }).a_propuesta(solicitud())
        async with HerramientasMCP(crear_servidor()) as herramientas:
            auditor = crear_auditor(herramientas)
            try:
                dictamen = await auditor.auditar(SolicitudAuditoria(propuesta=prop))
            finally:
                await auditor.revisor.cerrar()
        print("\n" + dictamen.model_dump_json(indent=2))
        self.assertTrue(any(o.tipo == "interpretacion" for o in dictamen.observaciones))


if __name__ == "__main__":
    unittest.main()
