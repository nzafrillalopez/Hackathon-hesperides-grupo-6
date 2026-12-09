"""Respaldo del analista con otro proveedor: un modelo abierto servido por Groq.

Groq expone una API compatible con OpenAI; se llama por HTTP con un cliente reutilizado
y con salida JSON estricta contra el mismo esquema que el resto de proveedores.
"""

import asyncio
import os
import re
from collections.abc import Awaitable, Callable

import httpx2
from pydantic import ValidationError

from ..application.analista import Generacion, M, ProveedorNoDisponible
from .instrucciones import ProveedorLLM, esquema_de

URL_GROQ = "https://api.groq.com/openai/v1/chat/completions"
MODELO_GROQ = "openai/gpt-oss-120b"
# El plan gratuito limita tokens por minuto: un 429 suele resolverse en segundos.
ESPERA_429_MAX_S = 20.0
_DURACION = re.compile(r"^(?:(\d+)m)?(\d+(?:\.\d+)?)s$")


def segundos_de_espera(respuesta: httpx2.Response) -> float | None:
    """Lo que Groq pide esperar: Retry-After o, si falta, el reinicio de tokens ("1m2.5s")."""
    valor = respuesta.headers.get("retry-after")
    if valor:
        try:
            return float(valor)
        except ValueError:
            pass
    reinicio = _DURACION.match(respuesta.headers.get("x-ratelimit-reset-tokens", "").strip())
    if reinicio:
        return int(reinicio[1] or 0) * 60 + float(reinicio[2])
    return None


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
        espera_429_max_s: float = ESPERA_429_MAX_S,
        dormir: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        clave = api_key or os.environ.get("GROQ_API_KEY")
        if not clave:
            raise ValueError("Falta GROQ_API_KEY para el respaldo de Groq.")
        self.modelo = modelo
        self.max_tokens = max_tokens
        self.espera_s = espera_s
        self.cliente = cliente or httpx2.AsyncClient(timeout=espera_s)
        self.espera_429_max_s = espera_429_max_s
        self.dormir = dormir
        self._cabeceras = {"Authorization": f"Bearer {clave}"}

    @property
    def nombre(self) -> str:
        return f"groq/{self.modelo}"

    async def generar(self, sistema: str, texto: str, formato: type[M]) -> Generacion[M]:
        cuerpo = {
            "model": self.modelo,
            "max_completion_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": sistema},
                {"role": "user", "content": texto},
            ],
            "response_format": formato_groq(formato),
        }
        respuesta = await self._enviar(cuerpo)
        if respuesta.status_code == 429:
            espera = segundos_de_espera(respuesta)
            if espera is None or espera > self.espera_429_max_s:
                cuando = f" (disponible en {espera:.0f} s)" if espera is not None else ""
                raise ProveedorNoDisponible(f"Límite de uso de Groq agotado{cuando}.")
            # Límite por minuto: esperar lo que pide Groq y reintentar una sola vez.
            await self.dormir(espera + 0.5)
            respuesta = await self._enviar(cuerpo)
            if respuesta.status_code == 429:
                raise ProveedorNoDisponible(
                    "Límite de uso de Groq agotado también tras esperar."
                )

        if respuesta.status_code == 401:
            raise ProveedorNoDisponible("Clave de Groq no válida.")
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

    async def _enviar(self, cuerpo: dict) -> httpx2.Response:
        try:
            return await self.cliente.post(URL_GROQ, headers=self._cabeceras, json=cuerpo)
        except httpx2.TimeoutException as error:
            raise ProveedorNoDisponible(
                f"Groq no respondió en {self.espera_s:g} s."
            ) from error
        except httpx2.HTTPError as error:
            raise ProveedorNoDisponible("No se pudo conectar con Groq.") from error

    async def cerrar(self) -> None:
        await self.cliente.aclose()
