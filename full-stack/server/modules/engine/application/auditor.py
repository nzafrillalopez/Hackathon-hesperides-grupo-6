"""Caso de uso del agente auditor: comprueba una propuesta y publica un dictamen.

Dos niveles de comprobación:
- Deterministas, con su propia sesión MCP: referencias en la evidencia del corte, cada
  cifra citada contra la fuente (verificar_cifra) y las reglas de escenarios extremos.
  Son las únicas que pueden rechazar una propuesta.
- Revisión del razonamiento con un LLM: detecta malas interpretaciones (una variación
  mensual leída como anual, un signo invertido) e incoherencias. Solo puede avisar, para
  que un error del propio revisor no bloquee una propuesta correcta.
"""

import asyncio
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Protocol

from modules.data_plane.domain.evidencia import ResultadoEvidencia
from modules.data_plane.domain.verificacion import AfirmacionCifra, ResultadoVerificacion

from ..domain.dictamen import Dictamen, Observacion, RevisionRazonamiento, SolicitudAuditoria
from ..domain.lectura import OBJETIVO_INFLACION, lecturas_dudosas
from ..domain.prevision import PropuestaProbabilistica, problemas_con_evidencia
from ..domain.uso_modelo import medir_modelos
from .analista import Generacion, M, ProveedorNoDisponible

# Una distribución que concentra casi todo en un escenario no refleja incertidumbre.
CONFIANZA_EXCESIVA = 0.95
# Que lo extremo sea lo más probable exige una justificación excepcional.
EXTREMO_DOMINANTE = 0.5


class Corte(Protocol):
    banco: str
    fecha_reunion: date
    as_of: datetime
    modo: str


class HerramientasAuditoria(Protocol):
    async def obtener_evidencia(self, corte: Corte) -> ResultadoEvidencia: ...

    async def verificar_cifra(
        self, corte: Corte, afirmacion: AfirmacionCifra
    ) -> ResultadoVerificacion: ...


class Revisor(Protocol):
    async def generar(self, sistema: str, texto: str, formato: type[M]) -> Generacion[M]: ...


class AuditorNoDisponible(Exception):
    """No se pudo obtener un dictamen del auditor (red, protocolo o error interno)."""


MensajeRevision = Callable[[PropuestaProbabilistica, ResultadoEvidencia], str]


class Auditor:
    def __init__(
        self,
        herramientas: HerramientasAuditoria,
        revisor: Revisor | None = None,
        sistema_revision: str = "",
        mensaje_revision: MensajeRevision | None = None,
        omitir_revision_si_rechazado: bool = False,
    ) -> None:
        """Sin revisor (o sin instrucciones) solo se hacen las comprobaciones deterministas."""
        self.herramientas = herramientas
        self.revisor = revisor
        self.sistema_revision = sistema_revision
        self.mensaje_revision = mensaje_revision
        self.omitir_revision_si_rechazado = omitir_revision_si_rechazado

    async def auditar(self, solicitud: SolicitudAuditoria) -> Dictamen:
        inicio = time.perf_counter()
        propuesta = solicitud.propuesta
        evidencia = await self.herramientas.obtener_evidencia(solicitud)

        observaciones = [
            Observacion(
                tipo="extremo" if "extremo" in problema.lower() else "referencia",
                severidad="grave",
                mensaje=problema,
            )
            for problema in problemas_con_evidencia(propuesta, evidencia.evidencia)
        ]
        verificaciones = list(await asyncio.gather(*(
            self.herramientas.verificar_cifra(solicitud, cifra)
            for cifra in propuesta.cifras_citadas
        )))
        observaciones += [
            _observacion_cifra(v) for v in verificaciones if v.estado != "verificada"
        ]
        observaciones += _calibracion(propuesta)
        observaciones += [
            Observacion(
                tipo="interpretacion", severidad="aviso", source_id=dato.source_id,
                mensaje=(
                    f"El razonamiento describe la inflación como baja, pero {dato.indicador} "
                    f"de {dato.periodo} ({dato.valor:g} % mensual) equivale a un {anual:.1f} % "
                    f"anual, por encima del objetivo del {OBJETIVO_INFLACION:g} %."
                ),
            )
            for dato, anual in lecturas_dudosas(propuesta.razonamiento, evidencia.evidencia)
        ]

        modelo_revision = None
        rechazado = any(observacion.severidad == "grave" for observacion in observaciones)
        with medir_modelos() as llamadas:
            if self.revisor is not None and self.mensaje_revision is not None:
                if not (rechazado and self.omitir_revision_si_rechazado):
                    revision, modelo_revision = await self._revisar(propuesta, evidencia)
                    observaciones += revision

        return Dictamen(
            run_id=propuesta.run_id,
            observaciones=observaciones,
            verificaciones=verificaciones,
            modelo_revision=modelo_revision,
            llamadas_modelo=llamadas,
            duracion_ms=round((time.perf_counter() - inicio) * 1000, 1),
        )

    async def _revisar(
        self, propuesta: PropuestaProbabilistica, evidencia: ResultadoEvidencia
    ) -> tuple[list[Observacion], str | None]:
        try:
            generacion = await self.revisor.generar(
                self.sistema_revision,
                self.mensaje_revision(propuesta, evidencia),
                RevisionRazonamiento,
            )
        except ProveedorNoDisponible as error:
            return [Observacion(
                tipo="revision", severidad="info",
                mensaje=f"Revisión del razonamiento no disponible: {error}",
            )], None
        conocidos = {registro.source_id for registro in evidencia.evidencia}
        respaldo = [Observacion(
            tipo="revision", severidad="info",
            mensaje=(
                f"Revisión hecha con {generacion.modelo} porque antes fallaron: "
                + " | ".join(generacion.fallos_previos)
            ),
        )] if generacion.fallos_previos else []
        return respaldo + [
            Observacion(
                tipo=o.tipo,
                severidad=o.severidad,
                mensaje=o.mensaje,
                # Solo se enlaza a la evidencia si el revisor cita un registro real.
                source_id=o.source_id if o.source_id in conocidos else None,
            )
            for o in generacion.objeto.observaciones
            if o.mensaje.strip()
        ], generacion.modelo


def _observacion_cifra(verificacion: ResultadoVerificacion) -> Observacion:
    if verificacion.estado == "sin_evidencia":
        mensaje = (
            f"La cifra citada de {verificacion.source_id} no está en la evidencia del corte."
        )
    else:
        detalles = "; ".join(
            f"{d.campo}: citado {d.valor_citado!r}, fuente {d.valor_fuente!r}"
            for d in verificacion.diferencias
        )
        mensaje = (
            f"La cifra citada de {verificacion.source_id} no coincide con la fuente "
            f"({detalles})."
        )
    return Observacion(
        tipo="cifra", severidad="grave", mensaje=mensaje, source_id=verificacion.source_id
    )


def _calibracion(propuesta: PropuestaProbabilistica) -> Sequence[Observacion]:
    observaciones = []
    maximo = max(propuesta.escenarios, key=lambda e: e.probabilidad)
    if maximo.probabilidad >= CONFIANZA_EXCESIVA:
        observaciones.append(Observacion(
            tipo="calibracion", severidad="aviso",
            mensaje=(
                f"El escenario de {maximo.cambio_pb:+d} pb concentra el "
                f"{maximo.probabilidad:.0%} de la probabilidad: con evidencia de una sola "
                "reunión es una confianza difícil de justificar."
            ),
        ))
    if propuesta.probabilidad_extrema > EXTREMO_DOMINANTE:
        observaciones.append(Observacion(
            tipo="extremo", severidad="aviso",
            mensaje=(
                f"Los movimientos de más de 50 pb suman un {propuesta.probabilidad_extrema:.0%}:"
                " que lo extremo sea lo más probable requiere una justificación excepcional."
            ),
        ))
    return observaciones
