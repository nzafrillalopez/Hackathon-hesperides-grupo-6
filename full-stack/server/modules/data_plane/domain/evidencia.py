from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

HORA_FED = ZoneInfo("America/New_York")


class FuenteNoDisponible(Exception):
    """La fuente no respondió o no permite verificar la evidencia."""


@dataclass(frozen=True)
class ConsultaEvidencia:
    banco: str
    fecha_reunion: date
    as_of: datetime

    def __post_init__(self) -> None:
        if self.banco.strip().casefold() not in {"fed", "fomc"}:
            raise ValueError("La ingesta admite Fed o FOMC.")
        if self.as_of.utcoffset() is None:
            raise ValueError("as_of debe incluir zona horaria o desfase UTC.")
        if self.as_of.astimezone(HORA_FED).date() > self.fecha_reunion:
            raise ValueError("as_of debe caer como máximo el día de la reunión.")


@dataclass(frozen=True)
class DatoObservado:
    source_id: str
    indicador: str
    periodo: str
    unidad: str
    valor: float
    fecha_publicacion: datetime | None
    url: str
    localizador: str


@dataclass(frozen=True)
class DatoMacro(DatoObservado):
    tipo: Literal["macro"] = "macro"
    base_comparacion: str | None = None
    desestacionalizado: bool | None = None
    fecha_version: date | None = None
    disponible_desde: datetime | None = None


@dataclass(frozen=True)
class DatoMercado(DatoObservado):
    fecha_publicacion: datetime
    tipo: Literal["mercado"] = "mercado"
    base_comparacion: Literal["probabilidad_implicita"] = "probabilidad_implicita"
    desestacionalizado: Literal[False] = False


@dataclass(frozen=True)
class DocumentoFed:
    source_id: str
    fecha_reunion: date
    fecha_publicacion: datetime
    url: str
    titulo: str
    fragmento: str
    tipo: Literal["acta", "comunicado"]
    localizador: str | None = None
    reunion_inicio: date | None = None


RegistroEvidencia = DatoMacro | DatoMercado | DocumentoFed


@dataclass(frozen=True)
class ResultadoEvidencia:
    banco: Literal["Fed"]
    fecha_reunion: date
    as_of: datetime
    evidencia: list[RegistroEvidencia]
    avisos: list[str]
