"""Flujo completo: el analista propone, el auditor dictamina por A2A y, si rechaza, el
analista corrige una vez con las observaciones graves.

Todos los pasos comparten traza y run_id. El dictamen se mide por partes: ida y vuelta
por A2A, tiempo de trabajo del auditor y, por diferencia, el coste del protocolo.
"""

import time
from typing import Literal, Protocol

from ..domain.dictamen import Dictamen, SolicitudAuditoria
from ..domain.prevision import Contrato, PropuestaProbabilistica, SolicitudPrevision
from .analista import Analista, Emisor, ErrorAnalista, Traza
from .auditor import AuditorNoDisponible


class AuditorRemoto(Protocol):
    async def auditar(self, solicitud: SolicitudAuditoria) -> Dictamen: ...


class ResultadoFlujo(Contrato):
    propuesta: PropuestaProbabilistica
    # None si el auditor no respondió: la propuesta se entrega marcada como no auditada.
    dictamen: Dictamen | None
    estado: Literal["aprobado", "con_observaciones", "rechazado", "no_auditado"]
    rondas: int


class Coordinador:
    def __init__(
        self, analista: Analista, auditor: AuditorRemoto, correcciones: int = 1
    ) -> None:
        if correcciones < 0:
            raise ValueError("El número de correcciones no puede ser negativo.")
        self.analista = analista
        self.auditor = auditor
        self.correcciones = correcciones

    async def ejecutar(
        self, solicitud: SolicitudPrevision, emitir: Emisor | None = None
    ) -> ResultadoFlujo:
        traza = Traza(solicitud.run_id, emitir)
        await traza("solicitud", solicitud.model_dump(mode="json"))
        try:
            resultado = await self._ejecutar(solicitud, traza)
        except ErrorAnalista as error:
            await traza("error", {"tipo": type(error).__name__, "mensaje": str(error)})
            raise
        await traza("resultado", {
            "estado": resultado.estado,
            "rondas": resultado.rondas,
            "direccion": resultado.propuesta.direccion,
            "cambio_esperado_pb": resultado.propuesta.cambio_esperado_pb,
        })
        return resultado

    async def _ejecutar(self, solicitud: SolicitudPrevision, traza: Traza) -> ResultadoFlujo:
        propuesta = await self.analista.ejecutar(solicitud, traza)
        ronda = 1
        while True:
            dictamen = await self._auditar(solicitud, propuesta, traza, ronda)
            if dictamen is None:
                return ResultadoFlujo(
                    propuesta=propuesta, dictamen=None, estado="no_auditado", rondas=ronda
                )
            if dictamen.estado != "rechazado" or ronda > self.correcciones:
                return ResultadoFlujo(
                    propuesta=propuesta, dictamen=dictamen, estado=dictamen.estado, rondas=ronda
                )
            ronda += 1
            propuesta = await self.analista.ejecutar(solicitud, traza, dictamen.graves())

    async def _auditar(
        self,
        solicitud: SolicitudPrevision,
        propuesta: PropuestaProbabilistica,
        traza: Traza,
        ronda: int,
    ) -> Dictamen | None:
        inicio = time.perf_counter()
        try:
            dictamen = await self.auditor.auditar(
                SolicitudAuditoria(propuesta=propuesta, modo=solicitud.modo)
            )
        except AuditorNoDisponible as error:
            await traza("dictamen", {
                "ronda": ronda, "estado": "no_disponible", "motivo": str(error),
            }, _ms(inicio))
            return None
        ida_vuelta = _ms(inicio)
        await traza("dictamen", {
            "ronda": ronda,
            "estado": dictamen.estado,
            "observaciones": [o.model_dump(mode="json") for o in dictamen.observaciones],
            "cifras_verificadas": sum(v.estado == "verificada" for v in dictamen.verificaciones),
            "cifras_citadas": len(dictamen.verificaciones),
            "modelo_revision": dictamen.modelo_revision,
            "llamadas_modelo": [llamada.model_dump(mode="json") for llamada in dictamen.llamadas_modelo],
            "auditor_ms": dictamen.duracion_ms,
            "protocolo_ms": (
                round(ida_vuelta - dictamen.duracion_ms, 1)
                if dictamen.duracion_ms is not None else None
            ),
        }, ida_vuelta)
        return dictamen


def _ms(inicio: float) -> float:
    return round((time.perf_counter() - inicio) * 1000, 1)
