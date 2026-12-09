"""Respuesta del auditor a una PropuestaProbabilistica recibida por A2A."""

from typing import Literal

from pydantic import Field, computed_field

from modules.data_plane.domain.verificacion import ResultadoVerificacion

from .prevision import Contrato

TipoObservacion = Literal["cifra", "referencia", "coherencia", "extremo", "calibracion"]
Severidad = Literal["info", "aviso", "grave"]
EstadoDictamen = Literal["aprobado", "con_observaciones", "rechazado"]


class Observacion(Contrato):
    tipo: TipoObservacion
    severidad: Severidad
    mensaje: str = Field(min_length=1)
    source_id: str | None = None


class Dictamen(Contrato):
    run_id: str = Field(min_length=1)
    observaciones: list[Observacion] = []
    verificaciones: list[ResultadoVerificacion] = []

    @computed_field
    @property
    def estado(self) -> EstadoDictamen:
        """Se deduce de las observaciones para que no pueda contradecirlas."""
        severidades = {observacion.severidad for observacion in self.observaciones}
        if "grave" in severidades:
            return "rechazado"
        if "aviso" in severidades:
            return "con_observaciones"
        return "aprobado"
