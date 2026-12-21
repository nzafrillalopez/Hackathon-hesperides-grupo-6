"""API y cliente web del escritorio de coyuntura de la Fed."""

import asyncio
import json
import logging
import os
import time
from contextlib import suppress
from datetime import date, datetime
from functools import partial
from hashlib import sha256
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

from modules.persistencia import ERRORES_PERSISTENCIA
from modules.data_plane.domain.sensibilidad import calcular_sensibilidad
from modules.data_plane.infrastructure.evidencia_local import ARCHIVO_DEMO, leer_copia_local
from modules.engine.application.analista import Analista, ProveedorNoDisponible, SinEvidencia, Traza
from modules.engine.application.coordinador import Coordinador
from modules.engine.domain.eventos import instante_utc
from modules.engine.domain.prevision import Cartera, Contrato, SolicitudPrevision
from modules.engine.domain.uso_modelo import LlamadaModelo, medir_modelos
from modules.engine.infrastructure.a2a_auditor import ClienteAuditorA2A
from modules.engine.infrastructure.cuota import ruta_cuota
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR, HerramientasMCP
from modules.engine.infrastructure.proveedores import (
    cargar_entorno, crear_calibrador, crear_pronosticador,
)

from .ejecuciones import TARIFAS, PrevisionesAuditadas, SolicitudesRecientes, resumen_medicion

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
        self._corte = None
        self._evidencia = None
        self.reutilizada = False

    async def obtener_evidencia(self, corte):
        clave = (corte.banco, corte.fecha_reunion, corte.as_of, corte.modo)
        self.reutilizada = clave == self._corte
        if not self.reutilizada:
            self._evidencia = await super().obtener_evidencia(corte)
            self._corte = clave
        self.registros = self._evidencia.evidencia
        return self._evidencia


def revision_motor():
    fuentes = sorted((RAIZ_SERVIDOR / "modules").rglob("*.py"))
    fuentes.append(RAIZ_SERVIDOR / "apps/data_mcp.py")
    return sha256(b"".join(ruta.read_bytes() for ruta in fuentes)).hexdigest()


def huella_prevision(solicitud, evidencia, proveedor, calibrador, url_auditor, revision):
    datos = {
        "solicitud": solicitud.model_dump(mode="json", exclude={"cartera", "run_id"}),
        "evidencia": to_jsonable_python(evidencia.evidencia),
        "proveedores": proveedor.nombre,
        "peso_modelo": calibrador.peso_modelo,
        "auditor": url_auditor,
        "revision": revision,
        "revision_modelo": os.getenv("WEB_REVISION_MODELO", ""),
    }
    return sha256(json.dumps(datos, sort_keys=True, allow_nan=False).encode()).hexdigest()


async def ejecutar_live(solicitud, emitir, url_auditor, cache=None, revision=None):
    proveedor = crear_pronosticador()
    calibrador = crear_calibrador()
    try:
        async with EvidenciaParaWeb() as mcp, ClienteAuditorA2A(url_auditor) as auditor:
            primera_lectura_ms = None

            async def emitir_con_evidencia(evento):
                nonlocal primera_lectura_ms
                if evento.tipo == "evidencia":
                    datos = evento.datos
                    duracion = evento.duracion_ms
                    reutilizada = mcp.reutilizada
                    if primera_lectura_ms is not None:
                        duracion, primera_lectura_ms = primera_lectura_ms, None
                        reutilizada = False
                    evento = evento.model_copy(update={"duracion_ms": duracion, "datos": {
                        **datos, "registros": mcp.registros, "reutilizada": reutilizada,
                        "avisos_mercado": [
                            aviso for aviso in datos.get("avisos", []) if aviso.startswith("Polymarket: ")
                        ],
                    }})
                await emitir(evento)

            huella = None
            if cache is not None:
                inicio = time.perf_counter()
                evidencia = await mcp.obtener_evidencia(solicitud)
                primera_lectura_ms = round((time.perf_counter() - inicio) * 1000, 1)
                huella = huella_prevision(solicitud, evidencia, proveedor, calibrador, url_auditor, revision)
                guardada = cache.leer(huella)
                if guardada is not None:
                    traza = Traza(solicitud.run_id, emitir_con_evidencia)
                    await traza("solicitud", solicitud.model_dump(mode="json"))
                    await traza("evidencia", {
                        "avisos": evidencia.avisos, "run_id_auditado": guardada.dictamen.run_id,
                    })
                    cartera = solicitud.cartera
                    inicio = time.perf_counter()
                    propuesta = guardada.propuesta.con_sensibilidad({
                        e.cambio_pb: calcular_sensibilidad(
                            cartera.valor_mercado, cartera.duracion_modificada, e.cambio_pb,
                        )
                        for e in guardada.propuesta.escenarios
                    })
                    await traza("sensibilidad", duracion_ms=round((time.perf_counter() - inicio) * 1000, 1))
                    await traza("resultado", {"estado": guardada.estado, "rondas": 0})
                    return guardada.model_copy(update={"propuesta": propuesta})

            resultado = await Coordinador(Analista(mcp, proveedor, calibrador=calibrador), auditor).ejecutar(
                solicitud, emitir_con_evidencia,
            )
            if huella is not None:
                try:
                    cache.guardar(huella, resultado)
                except ERRORES_PERSISTENCIA:
                    LOGGER.warning("No se pudo conservar la previsión auditada %s", solicitud.run_id)
            return resultado
    finally:
        await proveedor.cerrar()


async def flujo_live(solicitud, ejecutar, url_auditor, tarifas):
    cola = asyncio.Queue()
    secuencia = 0
    inicio = time.perf_counter()
    auditorias = []
    reutilizaciones = 0
    run_id_auditado = None

    ultima_etapa = "inicio"

    async def emitir(evento):
        nonlocal secuencia, reutilizaciones, run_id_auditado, ultima_etapa
        ultima_etapa = evento.tipo
        logging.getLogger("uvicorn.error").info(
            "SSE run=%s etapa=%s ms=%d auditor=%s", solicitud.run_id, ultima_etapa,
            (time.perf_counter() - inicio) * 1000,
            evento.datos.get("estado") if evento.tipo == "dictamen" else "-",
        )
        if evento.tipo == "evidencia" and evento.datos.get("run_id_auditado"):
            run_id_auditado = evento.datos["run_id_auditado"]
        if evento.tipo == "dictamen":
            auditorias.append([LlamadaModelo.model_validate(uso) for uso in evento.datos.get("llamadas_modelo", [])])
        if evento.tipo == "evidencia" and evento.datos.get("reutilizada"):
            reutilizaciones += 1
        datos = evento.model_dump(mode="json")
        secuencia = evento.secuencia + 1
        # Las excepciones de proveedores y transporte pueden contener detalles privados.
        for clave in ("fallos", "motivo", "mensaje", "avisos"):
            datos["datos"].pop(clave, None)
        if evento.tipo != "error":
            cola.put_nowait(sse("traza", datos))

    def medicion(llamadas):
        return resumen_medicion(llamadas, auditorias, reutilizaciones, inicio, tarifas)

    async def producir():
        with medir_modelos() as llamadas:
            try:
                async with asyncio.timeout(180):
                    resultado = await ejecutar(solicitud, emitir, url_auditor)
                final = resultado.model_dump(mode="json")
                final["medicion"] = medicion(llamadas)
                if run_id_auditado is not None:
                    final["run_id_auditado"] = run_id_auditado
                cola.put_nowait(sse("final", final))
            except SinEvidencia:
                error("No hubo evidencia oficial disponible para el corte elegido.", llamadas)
            except ProveedorNoDisponible:
                error("El modelo no está disponible o agotó su cuota.", llamadas)
            except TimeoutError:
                LOGGER.warning("Timeout run=%s última etapa=%s", solicitud.run_id, ultima_etapa)
                error("La ejecución superó el tiempo máximo de espera.", llamadas)
            except Exception as fallo:
                LOGGER.warning("Ejecución %s interrumpida (%s)", solicitud.run_id, type(fallo).__name__)
                error("El flujo se interrumpió. Comprueba la disponibilidad del MCP y del motor.", llamadas)
            finally:
                cola.put_nowait(None)

    def error(mensaje, llamadas):
        cola.put_nowait(sse("traza", {
            "run_id": solicitud.run_id, "secuencia": secuencia, "tipo": "error",
            "instante": instante_utc().isoformat(), "datos": {"mensaje": mensaje, "medicion": medicion(llamadas)},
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


def crear_app(*, ejecutar=ejecutar_live, token=None, url_auditor="http://127.0.0.1:8001",
              solicitudes=None, tarifas=None):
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
        clave = request.headers.get("idempotency-key")
        if clave is not None and not fullmatch(r"[A-Za-z0-9_-]{16,128}", clave):
            return JSONResponse({"error": "Identificador de solicitud inválido."}, status_code=422)
        await ocupado.acquire()
        try:
            if solicitudes is not None and clave is not None and not solicitudes.reservar(clave):
                ocupado.release()
                return JSONResponse({"error": "Esta solicitud ya fue recibida."}, status_code=409)
        except ERRORES_PERSISTENCIA:
            ocupado.release()
            return JSONResponse({"error": "El registro de solicitudes no está disponible."}, status_code=503)
        return FlujoSSE(flujo_live(solicitud, ejecutar, url_auditor, tarifas or {}), ocupado)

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
    token = os.getenv("WEB_LIVE_TOKEN")
    tarifas = TARIFAS.validate_json(os.getenv("WEB_TARIFAS_LLM_JSON", "{}"))
    archivo = ruta_cuota()
    ejecutar = partial(ejecutar_live, cache=PrevisionesAuditadas(archivo), revision=revision_motor()) if token else ejecutar_live
    return crear_app(
        ejecutar=ejecutar, token=token, url_auditor=os.getenv("AUDITOR_URL", "http://127.0.0.1:8001"),
        solicitudes=SolicitudesRecientes(archivo) if token else None, tarifas=tarifas,
    )
