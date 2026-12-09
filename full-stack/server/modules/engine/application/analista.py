"""Caso de uso del agente analista: evidencia del MCP -> modelo -> reglas -> sensibilidad.

El modelo solo propone la distribución. La evidencia, la validación, las correcciones,
los cálculos de impacto y los eventos los controla este código.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from pydantic import ValidationError

from modules.data_plane.domain.evidencia import ResultadoEvidencia
from modules.data_plane.domain.sensibilidad import ResultadoSensibilidad

from ..domain.eventos import Evento, TipoEvento, instante_utc
from ..domain.prevision import (
    BorradorPropuesta,
    Cartera,
    PropuestaProbabilistica,
    SolicitudPrevision,
    problemas_con_evidencia,
)


class ErrorAnalista(Exception):
    """El analista no puede entregar una propuesta válida."""


class SinEvidencia(ErrorAnalista):
    pass


class PropuestaInvalida(ErrorAnalista):
    def __init__(self, problemas: Sequence[str]) -> None:
        super().__init__("El modelo no entregó una propuesta válida: " + " | ".join(problemas))
        self.problemas = list(problemas)


class ProveedorNoDisponible(ErrorAnalista):
    """El proveedor del modelo falló, rechazó la petición o cortó la respuesta."""


class ErrorHerramienta(ErrorAnalista):
    """Una herramienta MCP devolvió un error."""


@dataclass(frozen=True)
class RespuestaModelo:
    borrador: BorradorPropuesta
    modelo: str
    tokens_entrada: int = 0
    tokens_salida: int = 0
    # Proveedores que fallaron antes de que este respondiera, con el motivo.
    fallos_previos: tuple[str, ...] = ()


class HerramientasEvidencia(Protocol):
    async def obtener_evidencia(self, solicitud: SolicitudPrevision) -> ResultadoEvidencia: ...

    async def calcular_sensibilidad(
        self, cartera: Cartera, cambio_pb: int
    ) -> ResultadoSensibilidad: ...


class Pronosticador(Protocol):
    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo: ...


class PronosticadorEnCadena:
    """Prueba los proveedores en orden y pasa al siguiente solo si el actual no está disponible.

    Una propuesta que incumple las reglas no provoca un cambio de proveedor: de eso se
    encarga el intento de corrección del analista, que empieza por el proveedor que
    respondió en esa misma ejecución. Así corrige el modelo que se equivocó y no se repite
    la espera de los que ya fallaron.
    """

    MAX_EJECUCIONES_RECORDADAS = 256

    def __init__(self, eslabones: Sequence[Pronosticador]) -> None:
        if not eslabones:
            raise ValueError("La cadena necesita al menos un proveedor.")
        self.eslabones = list(eslabones)
        # run_id -> posición del último proveedor que respondió en esa ejecución.
        self._respondio: dict[str, int] = {}

    @property
    def nombre(self) -> str:
        return " -> ".join(_nombre(eslabon) for eslabon in self.eslabones)

    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo:
        inicio = self._respondio.get(solicitud.run_id, 0) if correcciones else 0
        fallos: list[str] = []
        for posicion in range(inicio, len(self.eslabones)):
            eslabon = self.eslabones[posicion]
            try:
                respuesta = await eslabon.proponer(solicitud, evidencia, correcciones)
            except ProveedorNoDisponible as error:
                fallos.append(f"{_nombre(eslabon)}: {error}")
                continue
            self._recordar(solicitud.run_id, posicion)
            return replace(respuesta, fallos_previos=(*respuesta.fallos_previos, *fallos))
        raise ProveedorNoDisponible("Ningún proveedor respondió. " + " | ".join(fallos))

    def _recordar(self, run_id: str, posicion: int) -> None:
        self._respondio.pop(run_id, None)
        self._respondio[run_id] = posicion
        while len(self._respondio) > self.MAX_EJECUCIONES_RECORDADAS:
            self._respondio.pop(next(iter(self._respondio)))

    async def cerrar(self) -> None:
        for eslabon in self.eslabones:
            cerrar = getattr(eslabon, "cerrar", None)
            if cerrar is not None:
                await cerrar()


def _nombre(pronosticador: object) -> str:
    return getattr(pronosticador, "nombre", type(pronosticador).__name__)


Emisor = Callable[[Evento], Awaitable[None] | None]


class Traza:
    """Numera los eventos de una ejecución y se los pasa al emisor."""

    def __init__(self, run_id: str, emitir: Emisor | None) -> None:
        self.run_id = run_id
        self.emitir = emitir
        self.eventos: list[Evento] = []

    async def __call__(
        self, tipo: TipoEvento, datos: dict[str, Any] | None = None,
        duracion_ms: float | None = None,
    ) -> None:
        evento = Evento(
            run_id=self.run_id, secuencia=len(self.eventos), tipo=tipo,
            instante=instante_utc(), duracion_ms=duracion_ms, datos=datos or {},
        )
        self.eventos.append(evento)
        if self.emitir is not None:
            resultado = self.emitir(evento)
            if resultado is not None:
                await resultado


def _ms(inicio: float) -> float:
    return round((time.perf_counter() - inicio) * 1000, 1)


def _problemas_de_validacion(error: ValidationError) -> list[str]:
    return [detalle["msg"].removeprefix("Value error, ") for detalle in error.errors()]


class Analista:
    def __init__(
        self,
        herramientas: HerramientasEvidencia,
        pronosticador: Pronosticador,
        intentos: int = 2,
    ) -> None:
        if intentos < 1:
            raise ValueError("El analista necesita al menos un intento.")
        self.herramientas = herramientas
        self.pronosticador = pronosticador
        self.intentos = intentos

    async def prever(
        self, solicitud: SolicitudPrevision, emitir: Emisor | None = None
    ) -> PropuestaProbabilistica:
        traza = Traza(solicitud.run_id, emitir)
        await traza("solicitud", solicitud.model_dump(mode="json"))
        try:
            return await self._prever(solicitud, traza)
        except ErrorAnalista as error:
            await traza("error", {"tipo": type(error).__name__, "mensaje": str(error)})
            raise

    async def _prever(
        self, solicitud: SolicitudPrevision, traza: Traza
    ) -> PropuestaProbabilistica:
        inicio = time.perf_counter()
        evidencia = await self.herramientas.obtener_evidencia(solicitud)
        await traza("evidencia", {
            "source_ids": [registro.source_id for registro in evidencia.evidencia],
            "avisos": evidencia.avisos,
        }, _ms(inicio))
        if not evidencia.evidencia:
            raise SinEvidencia(
                "No hay evidencia publicada antes del corte: "
                + (" ".join(evidencia.avisos) or "sin avisos.")
            )

        propuesta, respuesta, tiempo_modelo = await self._proponer(solicitud, evidencia, traza)
        await traza("propuesta", {
            "direccion": propuesta.direccion,
            "cambio_esperado_pb": propuesta.cambio_esperado_pb,
            "probabilidad_por_direccion": propuesta.probabilidad_por_direccion,
            "probabilidad_extrema": propuesta.probabilidad_extrema,
            "modelo": respuesta.modelo,
            "tokens_entrada": respuesta.tokens_entrada,
            "tokens_salida": respuesta.tokens_salida,
        }, tiempo_modelo)

        inicio = time.perf_counter()
        cambios = [escenario.cambio_pb for escenario in propuesta.escenarios]
        impactos = await asyncio.gather(*(
            self.herramientas.calcular_sensibilidad(solicitud.cartera, cambio)
            for cambio in cambios
        ))
        propuesta = propuesta.con_sensibilidad(dict(zip(cambios, impactos, strict=True)))
        await traza("sensibilidad", {
            "impacto_esperado": propuesta.model_dump(mode="json")["impacto_esperado"],
        }, _ms(inicio))
        return propuesta

    async def _proponer(
        self, solicitud: SolicitudPrevision, evidencia: ResultadoEvidencia, traza: Traza
    ) -> tuple[PropuestaProbabilistica, RespuestaModelo, float]:
        correcciones: list[str] = []
        tiempo_modelo = 0.0
        for intento in range(1, self.intentos + 1):
            inicio = time.perf_counter()
            respuesta = await self.pronosticador.proponer(solicitud, evidencia, correcciones)
            tiempo_modelo += _ms(inicio)
            if respuesta.fallos_previos:
                await traza("respaldo", {
                    "intento": intento,
                    "modelo": respuesta.modelo,
                    "fallos": list(respuesta.fallos_previos),
                })
            try:
                propuesta = respuesta.borrador.a_propuesta(solicitud)
            except ValidationError as error:
                correcciones = _problemas_de_validacion(error)
            else:
                correcciones = problemas_con_evidencia(propuesta, evidencia.evidencia)
                if not correcciones:
                    return propuesta, respuesta, tiempo_modelo
            await traza("correccion", {"intento": intento, "problemas": correcciones})
        raise PropuestaInvalida(correcciones)
