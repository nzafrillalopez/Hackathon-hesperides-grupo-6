from dataclasses import replace
from functools import partial

from ..application.obtener_evidencia import obtener_evidencia
from ..domain.evidencia import ConsultaEvidencia, DatoMacro, ResultadoEvidencia
from .alfred import ipc_subyacente_alfred
from .bls import ipc_subyacente
from .fed import documento_fed
from .paginas import Paginas


def consultar_fuentes_fed(consulta: ConsultaEvidencia, paginas: Paginas) -> ResultadoEvidencia:
    resultado = obtener_evidencia(consulta, {
        "IPC subyacente del BLS": partial(ipc_subyacente, paginas=paginas),
        "Comunicado FOMC": partial(documento_fed, paginas=paginas, tipo="comunicado"),
        "Acta FOMC": partial(documento_fed, paginas=paginas, tipo="acta"),
    })
    if any(isinstance(registro, DatoMacro) for registro in resultado.evidencia):
        return resultado

    respaldo = obtener_evidencia(consulta, {
        "IPC subyacente de ALFRED": partial(ipc_subyacente_alfred, paginas=paginas),
    })
    return replace(
        resultado,
        evidencia=[*resultado.evidencia, *respaldo.evidencia],
        avisos=[*resultado.avisos, *respaldo.avisos],
    )
