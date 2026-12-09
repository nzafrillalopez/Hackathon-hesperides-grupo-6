from dataclasses import replace
from functools import partial

from ..application.obtener_evidencia import obtener_evidencia
from ..domain.evidencia import ConsultaEvidencia, DatoMacro, ResultadoEvidencia
from .alfred import (
    empleo_alfred,
    ipc_subyacente_alfred,
    paro_alfred,
    techo_objetivo_alfred,
    ultimo_cambio_alfred,
)
from .bls import IPC_SUBYACENTE, ipc_subyacente
from .fed import documento_fed
from .paginas import Paginas


def consultar_fuentes_fed(consulta: ConsultaEvidencia, paginas: Paginas) -> ResultadoEvidencia:
    resultado = obtener_evidencia(consulta, {
        "IPC subyacente del BLS": partial(ipc_subyacente, paginas=paginas),
        "Comunicado FOMC": partial(documento_fed, paginas=paginas, tipo="comunicado"),
        "Acta FOMC": partial(documento_fed, paginas=paginas, tipo="acta"),
    })
    fuentes = {}
    # El BLS bloquea a menudo las descargas automáticas: el IPC se toma entonces de ALFRED.
    if not any(
        isinstance(registro, DatoMacro) and registro.indicador == IPC_SUBYACENTE
        for registro in resultado.evidencia
    ):
        fuentes["IPC subyacente de ALFRED"] = partial(ipc_subyacente_alfred, paginas=paginas)
    fuentes |= {
        "Empleo de ALFRED": partial(empleo_alfred, paginas=paginas),
        "Paro de ALFRED": partial(paro_alfred, paginas=paginas),
        "Tipo objetivo de ALFRED": partial(techo_objetivo_alfred, paginas=paginas),
        "Último cambio de tipos de ALFRED": partial(ultimo_cambio_alfred, paginas=paginas),
    }
    extra = obtener_evidencia(consulta, fuentes)
    return replace(
        resultado,
        evidencia=[*resultado.evidencia, *extra.evidencia],
        avisos=[*resultado.avisos, *extra.avisos],
    )
