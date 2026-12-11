"""Medición por ejecución, sin prompts ni credenciales."""

import time
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import Field

from .prevision import Contrato


class LlamadaModelo(Contrato):
    modelo: str
    duracion_ms: float = Field(ge=0)
    tokens_entrada: int | None = Field(default=None, ge=0)
    tokens_salida: int | None = Field(default=None, ge=0)


_llamadas: ContextVar[list[LlamadaModelo] | None] = ContextVar("llamadas_modelo", default=None)


@contextmanager
def medir_modelos():
    llamadas = []
    token = _llamadas.set(llamadas)
    try:
        yield llamadas
    finally:
        _llamadas.reset(token)


async def medir_llamada(modelo, invocar):
    llamadas = _llamadas.get()
    if llamadas is None:
        return await invocar()

    inicio = time.perf_counter()
    respuesta = None
    try:
        respuesta = await invocar()
        return respuesta
    finally:
        llamadas.append(LlamadaModelo(
            modelo=respuesta.modelo if respuesta is not None else modelo,
            duracion_ms=round((time.perf_counter() - inicio) * 1000, 1),
            tokens_entrada=respuesta.tokens_entrada if respuesta is not None else None,
            tokens_salida=respuesta.tokens_salida if respuesta is not None else None,
        ))
