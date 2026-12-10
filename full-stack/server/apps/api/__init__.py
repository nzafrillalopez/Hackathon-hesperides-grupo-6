"""API y cliente web del escritorio de coyuntura de la Fed."""

import asyncio
import json
import logging
import os
from contextlib import suppress
from datetime import date, datetime
from pathlib import Path
from re import fullmatch
from secrets import compare_digest
from typing import Literal
from uuid import uuid4

from anyio import CancelScope
from pydantic import AwareDatetime, ValidationError, field_validator
from pydantic_core import to_jsonable_python
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from modules.data_plane.infrastructure.evidencia_local import ARCHIVO_DEMO, leer_copia_local
from modules.engine.application.analista import Analista, ProveedorNoDisponible, SinEvidencia
from modules.engine.application.coordinador import Coordinador
from modules.engine.domain.eventos import instante_utc
from modules.engine.domain.prevision import Cartera, Contrato, SolicitudPrevision
from modules.engine.infrastructure.a2a_auditor import ClienteAuditorA2A
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR, HerramientasMCP
from modules.engine.infrastructure.proveedores import (
    cargar_entorno, crear_calibrador, crear_pronosticador,
)

FULL_STACK = RAIZ_SERVIDOR.parent
CLIENTE = FULL_STACK / "client"
ARCHIVO = RAIZ_SERVIDOR / "modules/engine/infrastructure/data/ejemplo_flujo_fed_2026-12-09.json"
LOGGER = logging.getLogger(__name__)
INFORME = "historico_groq_2025-01-01_2026-11-30"


class Entrada(Contrato):
    fecha_reunion: date
    as_of: AwareDatetime
    cartera: Cartera
    modo: Literal["local", "hibrido"] = "local"

    @field_validator("cartera")
    @classmethod
    def moneda_valida(cls, cartera: Cartera) -> Cartera:
        if not fullmatch(r"[A-Z]{3}", cartera.moneda):
            raise ValueError("La moneda debe ser un código de tres letras mayúsculas.")
        return cartera


def leer_json(archivo: Path) -> dict:
    return json.loads(archivo.read_text(encoding="utf-8"))


def sse(nombre: str, datos: dict) -> str:
    return f"event: {nombre}\ndata: {json.dumps(datos, ensure_ascii=False, allow_nan=False)}\n\n"


class FlujoSSE(StreamingResponse):
    def __init__(self, flujo, ocupado=None):
        super().__init__(flujo, media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })
        self.ocupado = ocupado

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self.ocupado is not None:
                self.ocupado.release()

    async def stream_response(self, send):
        try:
            await super().stream_response(send)
        finally:
            with CancelScope(shield=True):
                await self.body_iterator.aclose()


class EvidenciaParaWeb(HerramientasMCP):
    def __init__(self):
        super().__init__()
        self.registros = []

    async def obtener_evidencia(self, corte):
        resultado = await super().obtener_evidencia(corte)
        self.registros = resultado.evidencia
        return resultado


async def ejecutar_live(solicitud, emitir, url_auditor):
    proveedor = crear_pronosticador()
    try:
        async with EvidenciaParaWeb() as mcp, ClienteAuditorA2A(url_auditor) as auditor:
            async def emitir_con_evidencia(evento):
                if evento.tipo == "evidencia":
                    evento = evento.model_copy(update={"datos": {
                        **evento.datos, "registros": mcp.registros,
                        "avisos_mercado": [
                            aviso for aviso in evento.datos.get("avisos", [])
                            if aviso.startswith("Polymarket: ")
                        ],
                    }})
                await emitir(evento)

            analista = Analista(mcp, proveedor, calibrador=crear_calibrador())
            return await Coordinador(analista, auditor).ejecutar(solicitud, emitir_con_evidencia)
    finally:
        await proveedor.cerrar()


async def flujo_live(solicitud, ejecutar, url_auditor):
    cola = asyncio.Queue()
    secuencia = 0

    async def emitir(evento):
        nonlocal secuencia
        datos = evento.model_dump(mode="json")
        secuencia = evento.secuencia + 1
        # Las excepciones de proveedores y transporte pueden contener detalles privados.
        for clave in ("fallos", "motivo", "mensaje", "avisos"):
            datos["datos"].pop(clave, None)
        if evento.tipo != "error":
            cola.put_nowait(sse("traza", datos))

    async def producir():
        try:
            async with asyncio.timeout(180):
                resultado = await ejecutar(solicitud, emitir, url_auditor)
            cola.put_nowait(sse("final", resultado.model_dump(mode="json")))
        except SinEvidencia:
            error("No hubo evidencia disponible para el corte elegido.")
        except (ProveedorNoDisponible, ValueError):
            error("No se pudo generar la previsión. Revisa la configuración y la cuota del modelo.")
        except TimeoutError:
            error("La ejecución superó el tiempo máximo de espera.")
        except Exception as fallo:
            LOGGER.warning("Ejecución %s interrumpida (%s)", solicitud.run_id, type(fallo).__name__)
            error("El flujo se interrumpió. Comprueba la disponibilidad del MCP y del motor.")
        finally:
            cola.put_nowait(None)

    def error(mensaje):
        cola.put_nowait(sse("traza", {
            "run_id": solicitud.run_id, "secuencia": secuencia, "tipo": "error",
            "instante": instante_utc().isoformat(), "datos": {"mensaje": mensaje},
        }))

    tarea = asyncio.create_task(producir())
    try:
        yield sse("inicio", {"modo": "vivo", "solicitud": solicitud.model_dump(mode="json")})
        while True:
            try:
                bloque = await asyncio.wait_for(cola.get(), timeout=5)
            except TimeoutError:
                yield ": latido\n\n"
                continue
            if bloque is None:
                break
            yield bloque
    finally:
        tarea.cancel()
        with CancelScope(shield=True), suppress(asyncio.CancelledError):
            await tarea


async def flujo_archivado(archivo):
    solicitud = archivo["solicitud"]
    yield sse("inicio", {"modo": "archivo", "solicitud": solicitud})
    _, evidencia = leer_copia_local(ARCHIVO_DEMO)
    referencias = set(archivo["propuesta"]["referencias"])
    corte = datetime.fromisoformat(solicitud["as_of"])
    registros = [registro for registro in evidencia if registro.source_id in referencias
                 and registro.fecha_publicacion is not None and registro.fecha_publicacion <= corte]
    anterior = None
    for evento in archivo["eventos"]:
        instante = datetime.fromisoformat(evento["instante"])
        if anterior is not None:
            await asyncio.sleep(min(0.65, max(0, (instante - anterior).total_seconds())))
        anterior = instante
        if evento["tipo"] == "evidencia":
            evento = {**evento, "datos": {
                **evento["datos"],
                "registros": to_jsonable_python(registros),
            }}
        yield sse("traza", evento)
    resumen = next(evento["datos"] for evento in archivo["eventos"] if evento["tipo"] == "resultado")
    yield sse("final", {**resumen, "propuesta": archivo["propuesta"],
                        "dictamen": archivo["dictamen"]})


def crear_app(*, ejecutar=ejecutar_live, token=None, url_auditor="http://127.0.0.1:8001"):
    ocupado = asyncio.Lock()

    async def inicio(_):
        return FileResponse(CLIENTE / "index.html")

    async def salud(_):
        return JSONResponse({"estado": "ok", "vivo_habilitado": bool(token)})

    async def evaluacion(_):
        directorio = FULL_STACK / "evals/resultados"
        return JSONResponse({
            "antes": leer_json(directorio / f"{INFORME}_antes_mejoras.json"),
            "despues": leer_json(directorio / f"{INFORME}.json"),
        })

    async def reproducir(_):
        return FlujoSSE(flujo_archivado(leer_json(ARCHIVO)))

    async def en_vivo(request: Request):
        if not token:
            return JSONResponse({"error": "Modo en vivo deshabilitado."}, status_code=503)
        esperado = f"Bearer {token}".encode()
        if not compare_digest(request.headers.get("authorization", "").encode(), esperado):
            return JSONResponse({"error": "Token de demo incorrecto o ausente."}, status_code=401)
        cuerpo = bytearray()
        async for fragmento in request.stream():
            if len(cuerpo) + len(fragmento) > 4096:
                return JSONResponse({"error": "Solicitud demasiado grande."}, status_code=413)
            cuerpo.extend(fragmento)
        try:
            entrada = Entrada.model_validate_json(cuerpo)
            solicitud = SolicitudPrevision(
                **entrada.model_dump(), banco="Fed", run_id=f"run-{uuid4().hex}",
            )
        except ValidationError:
            return JSONResponse({
                "error": "Revisa la fecha, el corte con zona horaria y los valores de cartera.",
            }, status_code=422)
        if ocupado.locked():
            return JSONResponse({"error": "Hay una previsión en curso."}, status_code=429)
        await ocupado.acquire()
        return FlujoSSE(flujo_live(solicitud, ejecutar, url_auditor), ocupado)

    return Starlette(routes=[
        Route("/", inicio),
        Route("/api/health", salud),
        Route("/api/evaluacion", evaluacion),
        Route("/api/archivo", reproducir),
        Route("/api/previsiones", en_vivo, methods=["POST"]),
        Mount("/assets", StaticFiles(directory=CLIENTE / "assets")),
    ], middleware=[Middleware(CabecerasWeb)])


class CabecerasWeb:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def responder(mensaje):
            if mensaje["type"] == "http.response.start":
                headers = MutableHeaders(scope=mensaje)
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'"
                )
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
            await send(mensaje)

        await self.app(scope, receive, responder)


def app_desde_entorno():
    cargar_entorno(RAIZ_SERVIDOR / ".env")
    return crear_app(token=os.getenv("WEB_LIVE_TOKEN"), url_auditor=os.getenv(
        "AUDITOR_URL", "http://127.0.0.1:8001",
    ))
