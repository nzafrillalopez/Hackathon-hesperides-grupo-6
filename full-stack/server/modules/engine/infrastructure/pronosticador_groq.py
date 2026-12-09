"""Respaldo del analista con otro proveedor: un modelo abierto servido por Groq.

Groq expone una API compatible con OpenAI; se llama por HTTP con un cliente reutilizado
y con salida JSON estricta contra el mismo esquema que el resto de proveedores.
"""

import os

import httpx2
from pydantic import ValidationError

from ..application.analista import Generacion, M, ProveedorNoDisponible
from .instrucciones import ProveedorLLM, esquema_de

URL_GROQ = "https://api.groq.com/openai/v1/chat/completions"
MODELO_GROQ = "openai/gpt-oss-120b"


def formato_groq(formato: type) -> dict:
    return {
        "type": "json_schema",
        "json_schema": {"name": formato.__name__, "strict": True, "schema": esquema_de(formato)},
    }


class PronosticadorGroq(ProveedorLLM):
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
        self.espera_s = espera_s
        self.cliente = cliente or httpx2.AsyncClient(timeout=espera_s)
        self._cabeceras = {"Authorization": f"Bearer {clave}"}

    @property
    def nombre(self) -> str:
        return f"groq/{self.modelo}"

    async def generar(self, sistema: str, texto: str, formato: type[M]) -> Generacion[M]:
        try:
            respuesta = await self.cliente.post(URL_GROQ, headers=self._cabeceras, json={
                "model": self.modelo,
                "max_completion_tokens": self.max_tokens,
                "messages": [
                    {"role": "system", "content": sistema},
                    {"role": "user", "content": texto},
                ],
                "response_format": formato_groq(formato),
            })
        except httpx2.TimeoutException as error:
            raise ProveedorNoDisponible(
                f"Groq no respondió en {self.espera_s:g} s."
            ) from error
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
            objeto = formato.model_validate_json(eleccion["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as error:
            raise ProveedorNoDisponible("Groq no devolvió una respuesta estructurada.") from error

        uso = datos.get("usage", {})
        return Generacion(
            objeto=objeto,
            modelo=self.nombre,
            tokens_entrada=uso.get("prompt_tokens", 0),
            tokens_salida=uso.get("completion_tokens", 0),
        )

    async def cerrar(self) -> None:
        await self.cliente.aclose()
