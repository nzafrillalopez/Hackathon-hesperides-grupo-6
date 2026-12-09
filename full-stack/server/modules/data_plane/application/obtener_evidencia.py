from collections.abc import Callable, Iterable, Mapping
from itertools import chain

from ..domain.evidencia import (
    ConsultaEvidencia,
    DatoMacro,
    DatoMercado,
    DocumentoFed,
    FuenteNoDisponible,
    RegistroEvidencia,
    ResultadoEvidencia,
)

FuenteEvidencia = Callable[[ConsultaEvidencia], RegistroEvidencia | None]


def obtener_evidencia(
    consulta: ConsultaEvidencia, fuentes: Mapping[str, FuenteEvidencia]
) -> ResultadoEvidencia:
    evidencia: list[RegistroEvidencia] = []
    avisos: list[str] = []
    for nombre, cargar in fuentes.items():
        try:
            registro = cargar(consulta)
        except FuenteNoDisponible as error:
            avisos.append(f"{nombre}: {error}")
            continue
        if registro is None:
            avisos.append(f"{nombre}: sin publicación disponible para el corte.")
            continue
        evidencia.append(registro)
    return filtrar_evidencia(consulta, evidencia, avisos)


def filtrar_evidencia(
    consulta: ConsultaEvidencia,
    registros: Iterable[RegistroEvidencia],
    avisos: Iterable[str] = (),
) -> ResultadoEvidencia:
    return ResultadoEvidencia(
        banco="Fed",
        fecha_reunion=consulta.fecha_reunion,
        as_of=consulta.as_of,
        evidencia=[
            registro
            for registro in registros
            if _eligible(consulta, registro)
        ],
        avisos=list(avisos),
    )


def _eligible(consulta: ConsultaEvidencia, registro: RegistroEvidencia) -> bool:
    if isinstance(registro, DatoMercado):
        return (
            registro.periodo == consulta.fecha_reunion.isoformat()
            and registro.fecha_publicacion <= consulta.as_of
        )
    if isinstance(registro, DocumentoFed):
        return (
            registro.fecha_publicacion <= consulta.as_of
            and registro.fecha_reunion < consulta.fecha_reunion
        )
    fechas = [
        fecha for fecha in (registro.fecha_publicacion, registro.disponible_desde)
        if fecha is not None
    ]
    if not fechas:
        return False
    disponible = max(fechas)
    return disponible <= consulta.as_of and (
        registro.fecha_version is None
        or registro.fecha_version <= consulta.as_of.astimezone(disponible.tzinfo).date()
    )


def combinar_evidencia(
    consulta: ConsultaEvidencia,
    registros_locales: Iterable[RegistroEvidencia],
    resultado_en_linea: ResultadoEvidencia,
) -> ResultadoEvidencia:
    candidatos = filtrar_evidencia(
        consulta, chain(registros_locales, resultado_en_linea.evidencia)
    ).evidencia
    evidencia: list[RegistroEvidencia] = []
    ids = set()
    cifras = set()
    for registro in candidatos:
        if registro.source_id in ids:
            continue
        if isinstance(registro, DatoMacro):
            clave = (
                registro.indicador, registro.periodo, registro.unidad,
                registro.base_comparacion, registro.desestacionalizado, registro.valor,
            )
            if clave in cifras:
                continue
            cifras.add(clave)
        ids.add(registro.source_id)
        evidencia.append(registro)
    return ResultadoEvidencia(
        banco="Fed", fecha_reunion=consulta.fecha_reunion, as_of=consulta.as_of,
        evidencia=evidencia, avisos=resultado_en_linea.avisos,
    )
