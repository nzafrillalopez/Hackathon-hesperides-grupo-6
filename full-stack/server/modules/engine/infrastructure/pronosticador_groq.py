"""Último respaldo del analista: un modelo abierto servido por Groq.

Groq expone una API compatible con OpenAI; se llama por HTTP con un cliente reutilizado
y con salida JSON estricta contra el mismo esquema que usa Claude.
"""

import os
from collections.abc import Sequence
from typing import Any

import httpx2
from pydantic import ValidationError

from modules.data_plane.domain.evidencia import ResultadoEvidencia

from ..application.analista import ProveedorNoDisponible, RespuestaModelo
from ..domain.prevision import BorradorPropuesta, SolicitudPrevision
from .instrucciones import SISTEMA, mensaje

URL_GROQ = "https://api.groq.com/openai/v1/chat/completions"
MODELO_GROQ = "openai/gpt-oss-120b"


def esquema_estricto(nodo: Any) -> Any:
    """Groq en modo estricto exige additionalProperties false y todo campo obligatorio."""
    if isinstance(nodo, list):
        return [esquema_estricto(valor) for valor in nodo]
    if not isinstance(nodo, dict):
        return nodo
    nodo = {clave: esquema_estricto(valor) for clave, valor in nodo.items() if clave != "title"}
    if nodo.get("type") == "object" and "properties" in nodo:
        nodo["additionalProperties"] = False
        nodo["required"] = list(nodo["properties"])
    return nodo


FORMATO = {
    "type": "json_schema",
    "json_schema": {
        "name": "borrador_propuesta",
        "strict": True,
        "schema": esquema_estricto(BorradorPropuesta.model_json_schema()),
    },
}


class PronosticadorGroq:
    def __init__(
        self,
        api_key: str | None = None,
        modelo: str = MODELO_GROQ,
        max_tokens: int = 4000,
        espera_s: float = 45.0,
        cliente: httpx2.AsyncClient | None = None,
    ) -> None:
        clave = api_key or os.environ.get("GROQ_API_KEY")
        if not clave:
            raise ValueError("Falta GROQ_API_KEY para el respaldo de Groq.")
        self.modelo = modelo
        self.max_tokens = max_tokens
        self.cliente = cliente or httpx2.AsyncClient(timeout=espera_s)
        self._cabeceras = {"Authorization": f"Bearer {clave}"}

    @property
    def nombre(self) -> str:
        return f"groq/{self.modelo}"

    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo:
        try:
            respuesta = await self.cliente.post(URL_GROQ, headers=self._cabeceras, json={
                "model": self.modelo,
                "max_completion_tokens": self.max_tokens,
                "messages": [
                    {"role": "system", "content": SISTEMA},
                    {"role": "user", "content": mensaje(solicitud, evidencia, correcciones)},
                ],
                "response_format": FORMATO,
            })
        except httpx2.HTTPError as error:
            raise ProveedorNoDisponible("No se pudo conectar con Groq.") from error

        if respuesta.status_code == 401:
            raise ProveedorNoDisponible("Clave de Groq no válida.")
        if respuesta.status_code == 429:
            raise ProveedorNoDisponible("Límite de uso de Groq agotado.")
        if respuesta.status_code != 200:
            raise ProveedorNoDisponible(f"Groq devolvió HTTP {respuesta.status_code}.")

        try:
            datos = respuesta.json()
            eleccion = datos["choices"][0]
            if eleccion.get("finish_reason") == "length":
                raise ProveedorNoDisponible("La respuesta de Groq se cortó por longitud.")
            borrador = BorradorPropuesta.model_validate_json(eleccion["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as error:
            raise ProveedorNoDisponible("Groq no devolvió una propuesta estructurada.") from error

        uso = datos.get("usage", {})
        return RespuestaModelo(
            borrador=borrador,
            modelo=self.nombre,
            tokens_entrada=uso.get("prompt_tokens", 0),
            tokens_salida=uso.get("completion_tokens", 0),
        )

    async def cerrar(self) -> None:
        await self.cliente.aclose()
