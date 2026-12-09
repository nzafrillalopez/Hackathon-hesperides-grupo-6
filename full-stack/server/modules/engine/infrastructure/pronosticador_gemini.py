"""Pronosticador principal del analista: Gemini por su API REST, con salida JSON estricta."""

import os
from collections.abc import Sequence

import httpx2
from pydantic import ValidationError

from modules.data_plane.domain.evidencia import ResultadoEvidencia

from ..application.analista import ProveedorNoDisponible, RespuestaModelo
from ..domain.prevision import BorradorPropuesta, SolicitudPrevision
from .instrucciones import SISTEMA, esquema_estricto, mensaje

URL_GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
MODELO_GEMINI = "gemini-3.5-flash"
MODELO_GEMINI_LIGERO = "gemini-3.5-flash-lite"
ESQUEMA = esquema_estricto(BorradorPropuesta.model_json_schema())
# Motivos de parada que significan que Gemini se negó o bloqueó la respuesta.
BLOQUEOS = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "OTHER"}


class PronosticadorGemini:
    def __init__(
        self,
        api_key: str | None = None,
        modelo: str = MODELO_GEMINI,
        razonamiento: str = "low",
        max_tokens: int = 6000,
        espera_s: float = 60.0,
        cliente: httpx2.AsyncClient | None = None,
    ) -> None:
        clave = api_key or os.environ.get("GEMINI_API_KEY")
        if not clave:
            raise ValueError("Falta GEMINI_API_KEY para usar Gemini.")
        self.modelo = modelo
        self.razonamiento = razonamiento
        # En Gemini el razonamiento interno cuenta dentro de este tope.
        self.max_tokens = max_tokens
        self.espera_s = espera_s
        self.cliente = cliente or httpx2.AsyncClient(timeout=espera_s)
        # En cabecera y no en la URL, para que la clave no aparezca en los registros HTTP.
        self._cabeceras = {"x-goog-api-key": clave}

    @property
    def nombre(self) -> str:
        return f"gemini/{self.modelo}"

    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo:
        try:
            respuesta = await self.cliente.post(
                URL_GEMINI.format(modelo=self.modelo),
                headers=self._cabeceras,
                json={
                    "systemInstruction": {"parts": [{"text": SISTEMA}]},
                    "contents": [{
                        "role": "user",
                        "parts": [{"text": mensaje(solicitud, evidencia, correcciones)}],
                    }],
                    "generationConfig": {
                        "maxOutputTokens": self.max_tokens,
                        "responseMimeType": "application/json",
                        "responseJsonSchema": ESQUEMA,
                        "thinkingConfig": {"thinkingLevel": self.razonamiento},
                    },
                },
            )
        except httpx2.TimeoutException as error:
            raise ProveedorNoDisponible(
                f"Gemini no respondió en {self.espera_s:g} s."
            ) from error
        except httpx2.HTTPError as error:
            raise ProveedorNoDisponible("No se pudo conectar con Gemini.") from error

        if respuesta.status_code != 200:
            raise ProveedorNoDisponible(_motivo_http(respuesta))

        try:
            datos = respuesta.json()
            bloqueo = datos.get("promptFeedback", {}).get("blockReason")
            if bloqueo:
                raise ProveedorNoDisponible(f"Gemini bloqueó la petición ({bloqueo}).")
            candidato = datos["candidates"][0]
            final = candidato.get("finishReason")
            if final == "MAX_TOKENS":
                raise ProveedorNoDisponible("La respuesta de Gemini se cortó por longitud.")
            if final in BLOQUEOS:
                raise ProveedorNoDisponible(f"Gemini bloqueó la respuesta ({final}).")
            texto = "".join(
                parte.get("text", "")
                for parte in candidato["content"]["parts"]
                if not parte.get("thought")
            )
            borrador = BorradorPropuesta.model_validate_json(texto)
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as error:
            raise ProveedorNoDisponible("Gemini no devolvió una propuesta estructurada.") from error

        uso = datos.get("usageMetadata", {})
        return RespuestaModelo(
            borrador=borrador,
            # La versión que sirvió de verdad la respuesta, que puede no coincidir con el alias.
            modelo=f"gemini/{datos.get('modelVersion', self.modelo)}",
            tokens_entrada=uso.get("promptTokenCount", 0),
            tokens_salida=uso.get("candidatesTokenCount", 0) + uso.get("thoughtsTokenCount", 0),
        )

    async def cerrar(self) -> None:
        await self.cliente.aclose()


def _motivo_http(respuesta: httpx2.Response) -> str:
    try:
        error = respuesta.json().get("error", {})
    except ValueError:
        error = {}
    estado = error.get("status", "")
    detalles = " ".join(str(d.get("reason", "")) for d in error.get("details", []))
    if "API_KEY_INVALID" in detalles or respuesta.status_code in (401, 403):
        return "Clave de Gemini no válida o sin permiso."
    if respuesta.status_code == 429:
        return "Cuota de Gemini agotada para este modelo."
    if respuesta.status_code == 503:
        return "Gemini está saturado en este momento."
    return f"Gemini devolvió HTTP {respuesta.status_code} {estado}".strip() + "."
