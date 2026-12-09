from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .evidencia import DatoMacro, DatoMercado, RegistroEvidencia


@dataclass(frozen=True)
class AfirmacionCifra:
    source_id: str
    indicador: str
    periodo: str
    valor: float
    unidad: str
    base_comparacion: str
    desestacionalizado: bool


@dataclass(frozen=True)
class DiferenciaCifra:
    campo: str
    valor_citado: str | int | float | bool
    valor_fuente: str | int | float | bool | None


@dataclass(frozen=True)
class ResultadoVerificacion:
    estado: Literal["verificada", "discrepancia", "sin_evidencia"]
    source_id: str
    diferencias: list[DiferenciaCifra]
    url: str | None = None
    localizador: str | None = None


CAMPOS_COMPARADOS = (
    "indicador",
    "periodo",
    "valor",
    "unidad",
    "base_comparacion",
    "desestacionalizado",
)


def verificar_cifra(
    afirmacion: AfirmacionCifra, evidencia: Iterable[RegistroEvidencia]
) -> ResultadoVerificacion:
    dato = next(
        (
            registro for registro in evidencia
            if isinstance(registro, (DatoMacro, DatoMercado)) and registro.source_id == afirmacion.source_id
        ),
        None,
    )
    if dato is None:
        return ResultadoVerificacion(
            estado="sin_evidencia", source_id=afirmacion.source_id, diferencias=[]
        )

    diferencias = []
    for campo in CAMPOS_COMPARADOS:
        citado = getattr(afirmacion, campo)
        publicado = getattr(dato, campo)
        if citado != publicado:
            diferencias.append(DiferenciaCifra(campo, citado, publicado))

    return ResultadoVerificacion(
        estado="discrepancia" if diferencias else "verificada",
        source_id=dato.source_id,
        diferencias=diferencias,
        url=dato.url,
        localizador=dato.localizador,
    )
