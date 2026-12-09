import json
import os
import unittest
from contextlib import contextmanager
from unittest import mock

import httpx2

from apps.data_mcp import crear_servidor
from modules.engine.application.analista import (
    Analista,
    PronosticadorEnCadena,
    ProveedorNoDisponible,
)
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR, HerramientasMCP
from modules.engine.infrastructure.pronosticador_claude import PronosticadorClaude
from modules.engine.infrastructure.pronosticador_groq import (
    MODELO_GROQ,
    URL_GROQ,
    PronosticadorGroq,
)
from modules.engine.infrastructure.proveedores import cargar_entorno
from tests.test_analista import PronosticadorGuionado, borrador, solicitud


class Nombrado(PronosticadorGuionado):
    def __init__(self, nombre: str, *respuestas) -> None:
        super().__init__(*respuestas)
        self.nombre = nombre


async def evidencia_demo():
    async with HerramientasMCP(crear_servidor()) as herramientas:
        return await herramientas.obtener_evidencia(solicitud())


class CadenaTests(unittest.IsolatedAsyncioTestCase):
    async def test_salta_al_siguiente_solo_si_no_esta_disponible(self) -> None:
        opus = Nombrado("opus", ProveedorNoDisponible("HTTP 529"))
        sonnet = Nombrado("sonnet", ProveedorNoDisponible("límite agotado"))
        groq = Nombrado("groq", borrador({0: 1.0}))
        cadena = PronosticadorEnCadena([opus, sonnet, groq])

        respuesta = await cadena.proponer(solicitud(), await evidencia_demo(), [])
        self.assertEqual(respuesta.fallos_previos, ("opus: HTTP 529", "sonnet: límite agotado"))
        self.assertEqual(cadena.nombre, "opus -> sonnet -> groq")

    async def test_si_todos_fallan_informa_de_cada_motivo(self) -> None:
        cadena = PronosticadorEnCadena([
            Nombrado("opus", ProveedorNoDisponible("sin credenciales")),
            Nombrado("groq", ProveedorNoDisponible("clave no válida")),
        ])
        with self.assertRaisesRegex(ProveedorNoDisponible, "opus: sin credenciales.*groq"):
            await cadena.proponer(solicitud(), await evidencia_demo(), [])

    async def test_el_analista_emite_respaldo_y_corrige_con_el_proveedor_que_responde(self) -> None:
        opus = Nombrado("opus", *[ProveedorNoDisponible("caído")] * 2)
        groq = Nombrado("groq", borrador({0: 0.5}), borrador({0: 1.0}))
        eventos = []
        async with HerramientasMCP(crear_servidor()) as herramientas:
            analista = Analista(herramientas, PronosticadorEnCadena([opus, groq]))
            propuesta = await analista.prever(solicitud(), eventos.append)

        self.assertEqual(propuesta.probabilidad_por_direccion["mantener"], 1.0)
        # La corrección va directa a groq, que fue quien se equivocó: opus no se reintenta.
        self.assertEqual(
            [e.tipo for e in eventos],
            ["solicitud", "evidencia", "respaldo", "correccion", "propuesta", "sensibilidad"],
        )
        self.assertEqual(eventos[2].datos["fallos"], ["opus: caído"])
        self.assertEqual(len(opus.llamadas), 1)
        self.assertEqual(len(groq.llamadas), 2)

    async def test_una_ejecucion_nueva_vuelve_a_empezar_por_el_principal(self) -> None:
        opus = Nombrado("opus", ProveedorNoDisponible("caído"), borrador({0: 1.0}))
        groq = Nombrado("groq", borrador({0: 1.0}))
        cadena = PronosticadorEnCadena([opus, groq], pausa_s=0)
        evidencia = await evidencia_demo()
        primera = await cadena.proponer(solicitud(), evidencia, [])
        otra = solicitud().model_copy(update={"run_id": "run-otra"})
        segunda = await cadena.proponer(otra, evidencia, ["corrige"])
        self.assertEqual((primera.modelo, segunda.modelo), ("guionado", "guionado"))
        self.assertEqual((len(opus.llamadas), len(groq.llamadas)), (2, 1))

    async def test_un_proveedor_que_falla_se_salta_durante_la_pausa(self) -> None:
        ahora = [1000.0]
        gemini = Nombrado("gemini", ProveedorNoDisponible("no respondió en 25 s"),
                          borrador({0: 1.0}))
        groq = Nombrado("groq", *[borrador({0: 1.0})] * 3)
        cadena = PronosticadorEnCadena([gemini, groq], pausa_s=120, reloj=lambda: ahora[0])
        evidencia = await evidencia_demo()

        await cadena.proponer(solicitud(), evidencia, [])
        ahora[0] += 60
        otra = solicitud().model_copy(update={"run_id": "run-otra"})
        respuesta = await cadena.proponer(otra, evidencia, [])
        # Dentro de la pausa no se le vuelve a esperar, pero el evento lo cuenta.
        self.assertEqual(len(gemini.llamadas), 1)
        self.assertEqual(respuesta.fallos_previos, ("gemini: en pausa 60 s tras un fallo.",))

        ahora[0] += 61
        tercera = solicitud().model_copy(update={"run_id": "run-tercera"})
        respuesta = await cadena.proponer(tercera, evidencia, [])
        # Pasada la pausa se le vuelve a probar, y como responde deja de estar en pausa.
        self.assertEqual((len(gemini.llamadas), respuesta.fallos_previos), (2, ()))

    async def test_el_ultimo_proveedor_nunca_se_salta(self) -> None:
        groq = Nombrado("groq", ProveedorNoDisponible("429"), borrador({0: 1.0}))
        cadena = PronosticadorEnCadena([groq], pausa_s=120, reloj=lambda: 0.0)
        evidencia = await evidencia_demo()
        with self.assertRaises(ProveedorNoDisponible):
            await cadena.proponer(solicitud(), evidencia, [])
        respuesta = await cadena.proponer(solicitud(), evidencia, [])
        self.assertEqual((len(groq.llamadas), respuesta.fallos_previos), (2, ()))

    async def test_si_el_que_respondio_cae_en_la_correccion_sigue_adelante(self) -> None:
        opus = Nombrado("opus", ProveedorNoDisponible("caído"))
        sonnet = Nombrado("sonnet", borrador({0: 1.0}), ProveedorNoDisponible("saturado"))
        groq = Nombrado("groq", borrador({0: 1.0}))
        cadena = PronosticadorEnCadena([opus, sonnet, groq])
        evidencia = await evidencia_demo()
        await cadena.proponer(solicitud(), evidencia, [])
        respuesta = await cadena.proponer(solicitud(), evidencia, ["corrige"])
        self.assertEqual(respuesta.fallos_previos, ("sonnet: saturado",))
        self.assertEqual(len(opus.llamadas), 1)

    def test_la_memoria_de_ejecuciones_esta_acotada(self) -> None:
        cadena = PronosticadorEnCadena([Nombrado("opus")])
        for numero in range(PronosticadorEnCadena.MAX_EJECUCIONES_RECORDADAS + 10):
            cadena._recordar(f"run-{numero}", 0)
        self.assertEqual(len(cadena._respondio), PronosticadorEnCadena.MAX_EJECUCIONES_RECORDADAS)
        self.assertNotIn("run-0", cadena._respondio)


class ComposicionTests(unittest.TestCase):
    def test_la_clave_de_groq_no_esta_en_git(self) -> None:
        # Si existe un .env local, debe estar ignorado por git.
        import subprocess

        resultado = subprocess.run(
            ["git", "check-ignore", "-q", str(RAIZ_SERVIDOR / ".env")], cwd=RAIZ_SERVIDOR
        )
        self.assertEqual(resultado.returncode, 0)

    def test_cargar_entorno_no_pisa_lo_definido(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as carpeta:
            archivo = Path(carpeta) / ".env"
            archivo.write_text("# comentario\nA_PRUEBA='uno'\nB_PRUEBA=dos\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"B_PRUEBA": "ya"}), sin_variables("A_PRUEBA"):
                cargar_entorno(archivo)
                self.assertEqual((os.environ["A_PRUEBA"], os.environ["B_PRUEBA"]), ("uno", "ya"))


@contextmanager
def sin_variables(*nombres: str):
    with mock.patch.dict(os.environ):
        for nombre in nombres:
            os.environ.pop(nombre, None)
        yield


def groq_con(respuesta: httpx2.Response | Exception) -> tuple[PronosticadorGroq, list]:
    peticiones = []

    def responder(peticion: httpx2.Request) -> httpx2.Response:
        peticiones.append(peticion)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    cliente = httpx2.AsyncClient(transport=httpx2.MockTransport(responder))
    return PronosticadorGroq(api_key="gsk_prueba", cliente=cliente), peticiones


def completado(contenido: str, finish_reason: str = "stop") -> httpx2.Response:
    return httpx2.Response(200, json={
        "choices": [{"message": {"content": contenido}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 400},
    })


class GroqTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.evidencia = await evidencia_demo()

    def groq_en_secuencia(self, *respuestas: httpx2.Response):
        pendientes, esperas = list(respuestas), []

        async def dormir(segundos: float) -> None:
            esperas.append(segundos)

        cliente = httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda peticion: pendientes.pop(0))
        )
        groq = PronosticadorGroq(api_key="gsk_prueba", cliente=cliente, dormir=dormir)
        return groq, esperas, pendientes

    async def test_un_429_por_minuto_espera_lo_que_pide_y_reintenta(self) -> None:
        bueno = completado(borrador({0: 1.0}).model_dump_json())
        for cabeceras, espera in (
            ({"retry-after": "7"}, 7.5),
            ({"x-ratelimit-reset-tokens": "6.2s"}, 6.7),
        ):
            with self.subTest(cabeceras=cabeceras):
                groq, esperas, pendientes = self.groq_en_secuencia(
                    httpx2.Response(429, headers=cabeceras), bueno
                )
                respuesta = await groq.proponer(solicitud(), self.evidencia, [])
                await groq.cerrar()
                self.assertEqual(respuesta.borrador, borrador({0: 1.0}))
                self.assertEqual((esperas, pendientes), ([espera], []))

    async def test_un_429_largo_o_repetido_no_espera_de_mas(self) -> None:
        casos = (
            ((httpx2.Response(429, headers={"x-ratelimit-reset-tokens": "1m30s"}),),
             "disponible en 90 s", []),
            ((httpx2.Response(429, headers={"retry-after": "3"}),
              httpx2.Response(429, headers={"retry-after": "3"})),
             "también tras esperar", [3.5]),
        )
        for respuestas, mensaje, esperado in casos:
            with self.subTest(mensaje=mensaje):
                groq, esperas, _ = self.groq_en_secuencia(*respuestas)
                with self.assertRaisesRegex(ProveedorNoDisponible, mensaje):
                    await groq.proponer(solicitud(), self.evidencia, [])
                await groq.cerrar()
                self.assertEqual(esperas, esperado)

    async def test_peticion_con_esquema_estricto_y_respuesta_valida(self) -> None:
        esperado = borrador({0: 0.7, -25: 0.3})
        groq, peticiones = groq_con(completado(esperado.model_dump_json()))
        respuesta = await groq.proponer(solicitud(), self.evidencia, [])
        await groq.cerrar()

        self.assertEqual(respuesta.borrador, esperado)
        self.assertEqual(respuesta.modelo, f"groq/{MODELO_GROQ}")
        self.assertEqual((respuesta.tokens_entrada, respuesta.tokens_salida), (900, 400))

        peticion = peticiones[0]
        self.assertEqual(str(peticion.url), URL_GROQ)
        self.assertEqual(peticion.headers["Authorization"], "Bearer gsk_prueba")
        cuerpo = json.loads(peticion.content)
        self.assertEqual(cuerpo["model"], MODELO_GROQ)
        self.assertIn("fed-acta-2026-10-28", cuerpo["messages"][1]["content"])

        def objetos(nodo):
            if isinstance(nodo, dict):
                if nodo.get("type") == "object":
                    yield nodo
                for valor in nodo.values():
                    yield from objetos(valor)
            elif isinstance(nodo, list):
                for valor in nodo:
                    yield from objetos(valor)

        esquema = cuerpo["response_format"]["json_schema"]["schema"]
        for objeto in objetos(esquema):
            self.assertIs(objeto["additionalProperties"], False)
            self.assertEqual(set(objeto["required"]), set(objeto["properties"]))

    async def test_fallos_de_groq(self) -> None:
        peticion = httpx2.Request("POST", URL_GROQ)
        for caso, mensaje in (
            (httpx2.Response(401), "Clave"),
            (httpx2.Response(429), "Límite"),
            (httpx2.Response(503), "HTTP 503"),
            (httpx2.ConnectError("sin red", request=peticion), "conectar"),
            (httpx2.ReadTimeout("lento", request=peticion), "no respondió en 45 s"),
            (completado('{"escenarios": ['), "estructurada"),
            (completado("{}", finish_reason="length"), "cortó"),
        ):
            with self.subTest(mensaje=mensaje):
                groq, _ = groq_con(caso)
                with self.assertRaisesRegex(ProveedorNoDisponible, mensaje):
                    await groq.proponer(solicitud(), self.evidencia, [])
                await groq.cerrar()

    def test_sin_clave_no_se_construye(self) -> None:
        with sin_variables("GROQ_API_KEY"):
            with self.assertRaisesRegex(ValueError, "GROQ_API_KEY"):
                PronosticadorGroq()


class ClaudeSinCredencialesTests(unittest.IsolatedAsyncioTestCase):
    async def test_sin_credenciales_es_proveedor_no_disponible(self) -> None:
        # Sin clave ni perfil, el SDK lanza TypeError antes de enviar nada; la cadena debe
        # tratarlo como proveedor no disponible para pasar a Groq.
        from tests.test_pronosticador_claude import ClienteFalso

        error = TypeError(
            "Could not resolve authentication method. Expected one of api_key, auth_token, "
            "or credentials to be set."
        )
        claude = PronosticadorClaude(ClienteFalso(error))
        with self.assertRaisesRegex(ProveedorNoDisponible, "credenciales"):
            await claude.proponer(solicitud(), await evidencia_demo(), [])

    async def test_otros_typeerror_no_se_ocultan(self) -> None:
        from tests.test_pronosticador_claude import ClienteFalso

        claude = PronosticadorClaude(ClienteFalso(TypeError("argumento inesperado")))
        with self.assertRaises(TypeError):
            await claude.proponer(solicitud(), await evidencia_demo(), [])


@unittest.skipUnless(
    os.environ.get("ANALISTA_EN_VIVO") == "1",
    "Llama a la API de Groq: activar con ANALISTA_EN_VIVO=1.",
)
class GroqEnVivoTests(unittest.IsolatedAsyncioTestCase):
    async def test_groq_entrega_una_propuesta_valida_de_principio_a_fin(self) -> None:
        cargar_entorno(RAIZ_SERVIDOR / ".env")
        groq = PronosticadorGroq()
        try:
            async with HerramientasMCP(crear_servidor()) as herramientas:
                propuesta = await Analista(herramientas, groq).prever(solicitud())
        finally:
            await groq.cerrar()
        self.assertIsNotNone(propuesta.impacto_esperado)
        print("\n" + propuesta.model_dump_json(indent=2))


if __name__ == "__main__":
    unittest.main()
