"""Caso de uso del agente analista: evidencia del MCP -> modelo -> reglas -> sensibilidad.

El modelo solo propone la distribución. La evidencia, la validación, las correcciones,
los cálculos de impacto y los eventos los controla este código.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from modules.data_plane.domain.evidencia import ResultadoEvidencia
from modules.data_plane.domain.mercado import ResultadoMercado
from modules.data_plane.domain.sensibilidad import ResultadoSensibilidad

from ..domain.eventos import Evento, TipoEvento, instante_utc
from ..domain.lectura import cambio_reunion_anterior, inercia, mezclar
from ..domain.prevision import (
    LIMITE_ORDINARIO_PB,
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


M = TypeVar("M", bound=BaseModel)
R = TypeVar("R", "RespuestaModelo", "Generacion[Any]")


@dataclass(frozen=True)
class Generacion(Generic[M]):
    """Respuesta estructurada de un modelo con cualquier esquema de salida."""

    objeto: M
    modelo: str
    tokens_entrada: int = 0
    tokens_salida: int = 0
    fallos_previos: tuple[str, ...] = ()


class ModeloEstructurado(Protocol):
    """Un proveedor que devuelve un objeto que cumple el esquema `formato`."""

    async def generar(self, sistema: str, texto: str, formato: type[M]) -> Generacion[M]: ...


class HerramientasEvidencia(Protocol):
    async def obtener_evidencia(self, solicitud: SolicitudPrevision) -> ResultadoEvidencia: ...

    async def calcular_sensibilidad(
        self, cartera: Cartera, cambio_pb: int
    ) -> ResultadoSensibilidad: ...


class ConsultaMercado(Protocol):
    async def obtener_expectativa_mercado(self, solicitud: SolicitudPrevision) -> ResultadoMercado: ...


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

    def __init__(
        self,
        eslabones: Sequence[Pronosticador],
        pausa_s: float = 120.0,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        """`pausa_s`: tras fallar, un proveedor se salta durante ese tiempo para no volver a
        esperar su error en cada llamada. El último eslabón nunca se salta."""
        if not eslabones:
            raise ValueError("La cadena necesita al menos un proveedor.")
        self.eslabones = list(eslabones)
        self.pausa_s = pausa_s
        self.reloj = reloj
        # run_id -> posición del último proveedor que respondió en esa ejecución.
        self._respondio: dict[str, int] = {}
        # posición -> instante (según `reloj`) hasta el que se salta ese proveedor.
        self._pausado_hasta: dict[int, float] = {}

    @property
    def nombre(self) -> str:
        return " -> ".join(_nombre(eslabon) for eslabon in self.eslabones)

    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo:
        return await self._en_cadena(
            lambda eslabon: eslabon.proponer(solicitud, evidencia, correcciones),
            run_id=solicitud.run_id,
            reanudar=bool(correcciones),
        )

    async def generar(
        self, sistema: str, texto: str, formato: type[M], run_id: str | None = None
    ) -> Generacion[M]:
        """La misma cadena para otros encargos, como la revisión del auditor."""
        return await self._en_cadena(
            lambda eslabon: eslabon.generar(sistema, texto, formato),
            run_id=run_id,
            reanudar=False,
        )

    async def _en_cadena(
        self, llamar: Callable[[Any], Awaitable[R]], run_id: str | None, reanudar: bool
    ) -> R:
        inicio = self._respondio.get(run_id, 0) if reanudar and run_id else 0
        fallos: list[str] = []
        ultimo = len(self.eslabones) - 1
        for posicion in range(inicio, len(self.eslabones)):
            eslabon = self.eslabones[posicion]
            restante = self._pausado_hasta.get(posicion, 0.0) - self.reloj()
            if restante > 0 and posicion < ultimo:
                fallos.append(f"{_nombre(eslabon)}: en pausa {restante:.0f} s tras un fallo.")
                continue
            try:
                respuesta = await llamar(eslabon)
            except ProveedorNoDisponible as error:
                fallos.append(f"{_nombre(eslabon)}: {error}")
                if self.pausa_s > 0:
                    self._pausado_hasta[posicion] = self.reloj() + self.pausa_s
                continue
            self._pausado_hasta.pop(posicion, None)
            if run_id:
                self._recordar(run_id, posicion)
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


class Calibrador:
    """Mezcla la distribución del modelo con la inercia (repetir la decisión anterior).

    En la evaluación histórica el modelo solo quedó por detrás de esa referencia sin modelo.
    peso_modelo=1 deja la propuesta del modelo tal cual; 0 la sustituye por la referencia.
    """

    def __init__(self, peso_modelo: float = 0.5) -> None:
        if not 0 <= peso_modelo <= 1:
            raise ValueError("peso_modelo debe estar entre 0 y 1.")
        self.peso_modelo = peso_modelo

    def aplicar(
        self, propuesta: PropuestaProbabilistica, evidencia: ResultadoEvidencia
    ) -> tuple[PropuestaProbabilistica, dict[str, Any]]:
        anterior = cambio_reunion_anterior(evidencia.evidencia)
        datos: dict[str, Any] = {
            "peso_modelo": self.peso_modelo,
            "cambio_reunion_anterior_pb": anterior,
            "modelo": _distribucion(propuesta),
        }
        if anterior is None or abs(anterior) > LIMITE_ORDINARIO_PB or self.peso_modelo == 1:
            datos["aplicada"] = False
            return propuesta, datos
        referencia = inercia(anterior)
        calibrada = mezclar(propuesta, referencia, self.peso_modelo)
        datos |= {
            "aplicada": True,
            "referencia": {str(c): p for c, p in referencia.items()},
            "final": _distribucion(calibrada),
            "direccion": calibrada.direccion,
            "cambio_esperado_pb": calibrada.cambio_esperado_pb,
        }
        return calibrada, datos


def _distribucion(propuesta: PropuestaProbabilistica) -> dict[str, float]:
    return {str(e.cambio_pb): e.probabilidad for e in propuesta.escenarios}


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
        calibrador: Calibrador | None = None,
        mercado: ConsultaMercado | None = None,
    ) -> None:
        if intentos < 1:
            raise ValueError("El analista necesita al menos un intento.")
        self.herramientas = herramientas
        self.pronosticador = pronosticador
        self.intentos = intentos
        self.calibrador = calibrador
        self.mercado = mercado

    async def prever(
        self, solicitud: SolicitudPrevision, emitir: Emisor | None = None
    ) -> PropuestaProbabilistica:
        traza = Traza(solicitud.run_id, emitir)
        await traza("solicitud", solicitud.model_dump(mode="json"))
        try:
            return await self.ejecutar(solicitud, traza)
        except ErrorAnalista as error:
            await traza("error", {"tipo": type(error).__name__, "mensaje": str(error)})
            raise

    async def ejecutar(
        self, solicitud: SolicitudPrevision, traza: Traza, correcciones: Sequence[str] = ()
    ) -> PropuestaProbabilistica:
        """Evidencia, propuesta validada y sensibilidad, sobre una traza ya abierta.

        `correcciones` son problemas que la nueva propuesta debe resolver, como las
        observaciones graves de un dictamen del auditor.
        """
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

        if self.mercado is not None and not correcciones:
            inicio = time.perf_counter()
            try:
                mercado = await self.mercado.obtener_expectativa_mercado(solicitud)
            except ErrorHerramienta as error:
                mercado = ResultadoMercado(
                    fecha_reunion=solicitud.fecha_reunion, as_of=solicitud.as_of,
                    estado="no_disponible", aviso=str(error),
                )
            await traza("mercado", mercado.model_dump(mode="json"), _ms(inicio))

        propuesta, respuesta, tiempo_modelo = await self._proponer(
            solicitud, evidencia, traza, list(correcciones)
        )
        await traza("propuesta", {
            "direccion": propuesta.direccion,
            "cambio_esperado_pb": propuesta.cambio_esperado_pb,
            "probabilidad_por_direccion": propuesta.probabilidad_por_direccion,
            "probabilidad_extrema": propuesta.probabilidad_extrema,
            "modelo": respuesta.modelo,
            "tokens_entrada": respuesta.tokens_entrada,
            "tokens_salida": respuesta.tokens_salida,
        }, tiempo_modelo)

        if self.calibrador is not None:
            propuesta, datos = self.calibrador.aplicar(propuesta, evidencia)
            await traza("calibracion", datos)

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
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        traza: Traza,
        correcciones: list[str],
    ) -> tuple[PropuestaProbabilistica, RespuestaModelo, float]:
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
