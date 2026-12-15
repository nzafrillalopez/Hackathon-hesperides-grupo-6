"""El auditor como agente A2A: servidor (agent card + JSON-RPC) y cliente para el analista.

Intercambio de una sola respuesta: el analista envía un Message con una parte de datos
(SolicitudAuditoria en JSON) y el auditor contesta con otro Message cuya parte de datos
es el Dictamen. Si algo falla en el auditor, la parte de datos lleva {"error": ...}.
"""

import logging
from typing import Any, Self
from urllib.parse import urlsplit

import httpx
from a2a.client import A2AClientError, Client, ClientConfig, create_client
from a2a.helpers.proto_helpers import get_data_parts, new_data_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Role,
    SendMessageRequest,
)
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, TransportProtocol
from pydantic import ValidationError
from starlette.applications import Starlette

from ..application.analista import ErrorAnalista
from ..application.auditor import Auditor, AuditorNoDisponible
from ..domain.dictamen import Dictamen, SolicitudAuditoria
RUTA_RPC = "/a2a"
JSON = "application/json"
registro = logging.getLogger(__name__)


def crear_tarjeta(url_base: str) -> AgentCard:
    return AgentCard(
        name="Auditor de previsiones de tipos",
        description=(
            "Comprueba una previsión probabilística de tipos de interés: verifica cada cifra "
            "citada contra su fuente oficial por MCP, que las referencias sean anteriores al "
            "corte y revisa la interpretación del razonamiento. Devuelve un dictamen."
        ),
        version="1.0.0",
        supported_interfaces=[AgentInterface(
            url=url_base.rstrip("/") + RUTA_RPC,
            protocol_binding=TransportProtocol.JSONRPC,
            protocol_version=PROTOCOL_VERSION_CURRENT,
        )],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=[JSON],
        default_output_modes=[JSON],
        skills=[AgentSkill(
            id="auditar_propuesta",
            name="Auditar propuesta",
            description=(
                "Recibe SolicitudAuditoria (propuesta y modo de evidencia) y responde con un "
                "Dictamen: estado, observaciones y verificaciones de cifras."
            ),
            tags=["auditoria", "tipos de interes", "verificacion"],
            input_modes=[JSON],
            output_modes=[JSON],
        )],
    )


class EjecutorAuditor(AgentExecutor):
    def __init__(self, auditor: Auditor) -> None:
        self.auditor = auditor

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        try:
            datos = get_data_parts(context.message.parts)
            if not datos:
                raise ValueError("Falta la SolicitudAuditoria en una parte de datos.")
            solicitud = SolicitudAuditoria.model_validate(datos[0])
            respuesta: dict[str, Any] = (await self.auditor.auditar(solicitud)).model_dump(
                mode="json"
            )
        except (ValueError, ValidationError) as error:
            respuesta = {"error": f"Solicitud no válida: {error}"}
        except ErrorAnalista as error:
            respuesta = {"error": f"{type(error).__name__}: {error}"}
        except Exception as error:  # el analista debe recibir siempre una respuesta
            registro.exception("Fallo inesperado del auditor")
            respuesta = {"error": f"Fallo interno del auditor: {type(error).__name__}"}
        await event_queue.enqueue_event(
            new_data_message(respuesta, media_type=JSON, context_id=context.context_id)
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("El auditor responde en una sola llamada: no hay qué cancelar.")


def crear_app_auditor(auditor: Auditor, url_base: str, **starlette: Any) -> Starlette:
    tarjeta = crear_tarjeta(url_base)
    manejador = DefaultRequestHandler(
        agent_executor=EjecutorAuditor(auditor),
        task_store=InMemoryTaskStore(),
        agent_card=tarjeta,
    )
    return Starlette(
        routes=create_agent_card_routes(tarjeta) + create_jsonrpc_routes(manejador, RUTA_RPC),
        **starlette,
    )


class ClienteAuditorA2A:
    """Cliente A2A del auditor para el coordinador.

    reutilizar=True: un cliente HTTP y una agent card para toda la sesión (conexión viva).
    reutilizar=False: cliente nuevo y agent card descargada en cada auditoría; sirve para
    medir cuánto cuesta abrir la conexión por solicitud.
    `transporte` permite conectar las pruebas a la app ASGI sin abrir puertos.
    """

    def __init__(
        self,
        url_base: str,
        reutilizar: bool = True,
        espera_s: float = 180.0,
        transporte: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url_base = url_base.rstrip("/")
        self.reutilizar = reutilizar
        self.espera_s = espera_s
        self.transporte = transporte
        self._http: httpx.AsyncClient | None = None
        self._cliente: Client | None = None

    def _nuevo_http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.url_base, timeout=self.espera_s, transport=self.transporte,
            trust_env=urlsplit(self.url_base).hostname not in {"127.0.0.1", "::1", "localhost"},
        )

    async def _conectar(self, http: httpx.AsyncClient) -> Client:
        try:
            return await create_client(
                self.url_base, ClientConfig(httpx_client=http, streaming=False)
            )
        except (A2AClientError, httpx.HTTPError) as error:
            raise AuditorNoDisponible(
                f"No se pudo obtener la agent card del auditor en {self.url_base}: {error}"
            ) from error

    async def __aenter__(self) -> Self:
        # La agent card se pide en la primera auditoría: si el auditor está caído, el
        # fallo llega al coordinador como AuditorNoDisponible y no al abrir el cliente.
        if self.reutilizar:
            self._http = self._nuevo_http()
        return self

    async def __aexit__(self, *excepcion: Any) -> None:
        if self._http is not None:
            await self._http.aclose()
        self._http = self._cliente = None

    async def auditar(self, solicitud: SolicitudAuditoria) -> Dictamen:
        if self.reutilizar:
            if self._http is None:
                raise RuntimeError("Usa ClienteAuditorA2A dentro de `async with`.")
            if self._cliente is None:
                self._cliente = await self._conectar(self._http)
            return await self._enviar(self._cliente, solicitud)
        async with self._nuevo_http() as http:
            return await self._enviar(await self._conectar(http), solicitud)

    async def _enviar(self, cliente: Client, solicitud: SolicitudAuditoria) -> Dictamen:
        mensaje = new_data_message(
            solicitud.model_dump(mode="json"), media_type=JSON, role=Role.ROLE_USER
        )
        try:
            peticion = SendMessageRequest(message=mensaje)
            respuestas = [r async for r in cliente.send_message(peticion)]
        except (A2AClientError, httpx.HTTPError) as error:
            raise AuditorNoDisponible(f"El auditor no respondió por A2A: {error}") from error

        datos = [
            parte
            for respuesta in respuestas
            if respuesta.HasField("message")
            for parte in get_data_parts(respuesta.message.parts)
        ]
        if not datos:
            raise AuditorNoDisponible("El auditor respondió sin un dictamen.")
        if "error" in datos[0]:
            raise AuditorNoDisponible(f"El auditor devolvió un error: {datos[0]['error']}")
        try:
            return Dictamen.model_validate(datos[0])
        except ValidationError as error:
            raise AuditorNoDisponible(f"El dictamen recibido no es válido: {error}") from error
