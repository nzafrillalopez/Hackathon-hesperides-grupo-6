"""Eventos del flujo real que el backend emite para la interfaz."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import AwareDatetime, Field

from .prevision import Contrato

TipoEvento = Literal[
    "solicitud", "evidencia", "mercado", "respaldo", "correccion", "propuesta", "calibracion",
    "sensibilidad", "dictamen", "resultado", "error",
]


class Evento(Contrato):
    run_id: str = Field(min_length=1)
    secuencia: int = Field(ge=0)
    tipo: TipoEvento
    instante: AwareDatetime
    # Duración del paso, separando el tiempo del modelo del de ida y vuelta A2A/MCP.
    duracion_ms: float | None = Field(default=None, ge=0)
    datos: dict[str, Any] = {}


def instante_utc() -> datetime:
    return datetime.now(UTC)
