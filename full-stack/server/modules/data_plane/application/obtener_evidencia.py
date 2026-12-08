from collections.abc import Callable, Iterable, Mapping

from ..domain.evidencia import (
    ConsultaEvidencia,
    DatoMacro,
    DocumentoFed,
    FuenteNoDisponible,
    ResultadoEvidencia,
)

FuenteEvidencia = Callable[[ConsultaEvidencia], DatoMacro | DocumentoFed | None]


def obtener_evidencia(
    consulta: ConsultaEvidencia, fuentes: Mapping[str, FuenteEvidencia]
) -> ResultadoEvidencia:
    evidencia: list[DatoMacro | DocumentoFed] = []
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
    registros: Iterable[DatoMacro | DocumentoFed],
    avisos: Iterable[str] = (),
) -> ResultadoEvidencia:
    return ResultadoEvidencia(
        banco="Fed",
        fecha_reunion=consulta.fecha_reunion,
        as_of=consulta.as_of,
        evidencia=[
            registro
            for registro in registros
            if registro.fecha_publicacion <= consulta.as_of
            and (
                not isinstance(registro, DocumentoFed)
                or registro.fecha_reunion < consulta.fecha_reunion
            )
        ],
        avisos=list(avisos),
    )
