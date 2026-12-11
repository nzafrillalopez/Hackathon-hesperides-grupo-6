"""Contrato entre el analista y el auditor: lo que viaja por A2A en cada sentido."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field, model_serializer

from modules.data_plane.domain.verificacion import ResultadoVerificacion

from .prevision import Contrato, PropuestaProbabilistica
from .uso_modelo import LlamadaModelo

TipoObservacion = Literal[
    "cifra", "referencia", "coherencia", "extremo", "calibracion", "interpretacion", "revision"
]
Severidad = Literal["info", "aviso", "grave"]
EstadoDictamen = Literal["aprobado", "con_observaciones", "rechazado"]


class SolicitudAuditoria(Contrato):
    """Mensaje del analista al auditor. El auditor vuelve a pedir la evidencia del corte."""

    propuesta: PropuestaProbabilistica
    modo: Literal["local", "hibrido"] = "local"

    # El auditor consulta el MCP con el mismo corte que la propuesta.
    @property
    def banco(self) -> str:
        return self.propuesta.banco

    @property
    def fecha_reunion(self) -> date:
        return self.propuesta.fecha_reunion

    @property
    def as_of(self) -> datetime:
        return self.propuesta.as_of


class Observacion(Contrato):
    tipo: TipoObservacion
    severidad: Severidad
    mensaje: str = Field(min_length=1)
    source_id: str | None = None


class Dictamen(Contrato):
    run_id: str = Field(min_length=1)
    observaciones: list[Observacion] = []
    verificaciones: list[ResultadoVerificacion] = []
    # Modelo que revisó el razonamiento, o None si la revisión no estuvo disponible.
    modelo_revision: str | None = None
    llamadas_modelo: list[LlamadaModelo] = Field(default_factory=list)
    # Tiempo de trabajo del auditor; el analista lo resta del de ida y vuelta por A2A
    # para separar el coste del protocolo del de la auditoría.
    duracion_ms: float | None = Field(default=None, ge=0)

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

    @model_serializer(mode="wrap")
    def serializar(self, handler):
        datos = handler(self)
        if not self.llamadas_modelo:
            datos.pop("llamadas_modelo", None)
        return datos

    def graves(self) -> list[str]:
        return [o.mensaje for o in self.observaciones if o.severidad == "grave"]


class ObservacionRevision(BaseModel):
    """Una observación sobre el razonamiento: qué está mal interpretado y por qué."""

    tipo: Literal["interpretacion", "coherencia", "calibracion"]
    severidad: Literal["info", "aviso"]
    mensaje: str
    # source_id del registro al que se refiere, o cadena vacía si es general.
    source_id: str


class RevisionRazonamiento(BaseModel):
    """Revisión del razonamiento de una previsión de tipos. Lista vacía si es correcto."""

    observaciones: list[ObservacionRevision]
