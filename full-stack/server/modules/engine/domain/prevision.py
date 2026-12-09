"""Contrato de la previsión probabilística que el analista envía al auditor por A2A.

Las reglas viven aquí y no en el prompt: un modelo puede proponer cualquier cosa,
pero solo una propuesta que cumpla estas reglas sale del analista.
"""

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from math import isclose, isfinite
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from modules.data_plane.domain.evidencia import (
    ConsultaEvidencia, DatoMacro, DatoMercado, DocumentoFed, RegistroEvidencia,
)
from modules.data_plane.domain.sensibilidad import ResultadoSensibilidad
from modules.data_plane.domain.verificacion import AfirmacionCifra

PASO_PB = 25
LIMITE_ORDINARIO_PB = 50
LIMITE_EXTREMO_PB = 100
CAMBIOS_ADMITIDOS = tuple(range(-LIMITE_EXTREMO_PB, LIMITE_EXTREMO_PB + 1, PASO_PB))
MIN_FUENTES_EXTREMO = 2
TOLERANCIA_SUMA = 1e-6

Direccion = Literal["subida", "mantener", "bajada"]


class Contrato(BaseModel):
    # Los campos derivados se serializan pero se ignoran al leer y se recalculan.
    model_config = ConfigDict(frozen=True)


def _validar_corte(banco: str, fecha_reunion: date, as_of: datetime) -> None:
    ConsultaEvidencia(banco, fecha_reunion, as_of)


def es_extremo(cambio_pb: int) -> bool:
    return abs(cambio_pb) > LIMITE_ORDINARIO_PB


class Cartera(Contrato):
    """Supuesto del usuario, nunca un dato observado."""

    valor_mercado: float = Field(ge=0, allow_inf_nan=False)
    duracion_modificada: float = Field(allow_inf_nan=False)
    moneda: str = "USD"


class SolicitudPrevision(Contrato):
    run_id: str = Field(min_length=1)
    banco: str
    fecha_reunion: date
    as_of: datetime
    cartera: Cartera
    modo: Literal["local", "hibrido"] = "local"

    @model_validator(mode="after")
    def _corte(self) -> "SolicitudPrevision":
        _validar_corte(self.banco, self.fecha_reunion, self.as_of)
        return self


class Escenario(Contrato):
    cambio_pb: int
    probabilidad: float = Field(ge=0, le=1, allow_inf_nan=False)
    # Lo rellena calcular_sensibilidad del MCP, no el modelo.
    sensibilidad: ResultadoSensibilidad | None = None

    @model_validator(mode="after")
    def _cambio(self) -> "Escenario":
        if self.cambio_pb not in CAMBIOS_ADMITIDOS:
            raise ValueError(
                f"cambio_pb debe ser múltiplo de {PASO_PB} entre "
                f"-{LIMITE_EXTREMO_PB} y +{LIMITE_EXTREMO_PB}."
            )
        return self


class PropuestaProbabilistica(Contrato):
    run_id: str = Field(min_length=1)
    banco: str
    fecha_reunion: date
    as_of: datetime
    escenarios: list[Escenario] = Field(min_length=1)
    referencias: list[str] = Field(min_length=1)
    cifras_citadas: list[AfirmacionCifra] = []
    # source_id que respaldan los escenarios de ±75 o ±100 pb; vacío si no los hay.
    justificacion_extrema: list[str] = []
    razonamiento: str = Field(min_length=1)

    @model_validator(mode="after")
    def _reglas(self) -> "PropuestaProbabilistica":
        _validar_corte(self.banco, self.fecha_reunion, self.as_of)

        cambios = [escenario.cambio_pb for escenario in self.escenarios]
        if len(set(cambios)) != len(cambios):
            raise ValueError("Cada cambio_pb solo puede aparecer en un escenario.")
        if cambios != sorted(cambios):
            object.__setattr__(
                self, "escenarios", sorted(self.escenarios, key=lambda e: e.cambio_pb)
            )
        total = sum(escenario.probabilidad for escenario in self.escenarios)
        if not isclose(total, 1.0, abs_tol=TOLERANCIA_SUMA):
            raise ValueError(f"Las probabilidades deben sumar 1 y suman {total}.")

        if len(set(self.referencias)) != len(self.referencias):
            raise ValueError("Las referencias no pueden repetirse.")
        citadas_sin_referencia = {c.source_id for c in self.cifras_citadas} - set(self.referencias)
        if citadas_sin_referencia:
            raise ValueError(
                f"Cifras citadas sin referencia: {sorted(citadas_sin_referencia)}."
            )

        justificacion = set(self.justificacion_extrema)
        if self.probabilidad_extrema > 0:
            if len(justificacion) < MIN_FUENTES_EXTREMO:
                raise ValueError(
                    f"Un escenario de más de {LIMITE_ORDINARIO_PB} pb requiere al menos "
                    f"{MIN_FUENTES_EXTREMO} fuentes distintas en justificacion_extrema."
                )
        elif justificacion:
            raise ValueError("justificacion_extrema sobra si no hay escenarios extremos.")
        if not justificacion <= set(self.referencias):
            raise ValueError("justificacion_extrema solo puede usar fuentes de referencias.")
        return self

    @computed_field
    @property
    def probabilidad_extrema(self) -> float:
        return sum(e.probabilidad for e in self.escenarios if es_extremo(e.cambio_pb))

    @computed_field
    @property
    def probabilidad_por_direccion(self) -> dict[Direccion, float]:
        suma = {"subida": 0.0, "mantener": 0.0, "bajada": 0.0}
        for escenario in self.escenarios:
            clave = (
                "subida" if escenario.cambio_pb > 0
                else "bajada" if escenario.cambio_pb < 0
                else "mantener"
            )
            suma[clave] += escenario.probabilidad
        return suma

    @computed_field
    @property
    def direccion(self) -> Direccion:
        """La dirección con más probabilidad acumulada; los empates favorecen mantener."""
        por_direccion = self.probabilidad_por_direccion
        maximo = max(por_direccion.values())
        candidatas = [d for d, p in por_direccion.items() if isclose(p, maximo, abs_tol=1e-12)]
        if "mantener" in candidatas:
            return "mantener"
        if len(candidatas) == 1:
            return candidatas[0]
        esperado = self.cambio_esperado_pb
        return "subida" if esperado > 0 else "bajada" if esperado < 0 else "mantener"

    @computed_field
    @property
    def cambio_esperado_pb(self) -> float:
        return sum(e.cambio_pb * e.probabilidad for e in self.escenarios)

    @computed_field
    @property
    def impacto_esperado(self) -> ResultadoSensibilidad | None:
        """Media ponderada del impacto; None hasta que todos los escenarios lo tengan."""
        if any(e.sensibilidad is None for e in self.escenarios):
            return None
        pct = sum(e.probabilidad * e.sensibilidad.impacto_pct for e in self.escenarios)
        monetario = sum(e.probabilidad * e.sensibilidad.impacto_monetario for e in self.escenarios)
        return ResultadoSensibilidad(impacto_pct=pct, impacto_monetario=monetario)

    def con_sensibilidad(
        self, impactos: Mapping[int, ResultadoSensibilidad]
    ) -> "PropuestaProbabilistica":
        faltan = {e.cambio_pb for e in self.escenarios} - set(impactos)
        if faltan:
            raise ValueError(f"Falta la sensibilidad de los escenarios {sorted(faltan)}.")
        return self.model_copy(update={
            "escenarios": [
                e.model_copy(update={"sensibilidad": impactos[e.cambio_pb]})
                for e in self.escenarios
            ]
        })


class EscenarioBorrador(BaseModel):
    cambio_pb: int
    probabilidad: float


# Lo único que escribe el modelo: su esquema JSON es la salida estructurada y su docstring
# llega al modelo como descripción. No lleva reglas cruzadas a propósito: si el modelo se
# equivoca, PropuestaProbabilistica lo detecta y el analista le devuelve el problema concreto.
class BorradorPropuesta(BaseModel):
    """Distribución de probabilidad sobre el cambio del tipo de referencia en la reunión."""

    escenarios: list[EscenarioBorrador]
    referencias: list[str]
    cifras_citadas: list[AfirmacionCifra]
    justificacion_extrema: list[str]
    razonamiento: str

    def a_propuesta(self, solicitud: SolicitudPrevision) -> PropuestaProbabilistica:
        return PropuestaProbabilistica.model_validate({
            **self.model_dump(),
            "run_id": solicitud.run_id,
            "banco": solicitud.banco,
            "fecha_reunion": solicitud.fecha_reunion,
            "as_of": solicitud.as_of,
        })


def problemas_con_evidencia(
    propuesta: PropuestaProbabilistica, evidencia: Iterable[RegistroEvidencia]
) -> list[str]:
    """Reglas que dependen de la evidencia recibida del MCP para el mismo corte.

    Devuelve una lista vacía si la propuesta solo cita evidencia disponible en el corte
    y, cuando hay escenarios extremos, si los respalda al menos un dato macro y un
    documento de la Fed.
    """
    registros = {registro.source_id: registro for registro in evidencia}
    problemas = [
        f"La referencia {source_id} no está en la evidencia del corte."
        for source_id in propuesta.referencias
        if source_id not in registros
    ]
    problemas += [
        f"La cifra citada {cifra.source_id} no es un dato numérico de la evidencia."
        for cifra in propuesta.cifras_citadas
        if not isinstance(registros.get(cifra.source_id), (DatoMacro, DatoMercado))
    ]
    if propuesta.justificacion_extrema:
        respaldo = [registros.get(s) for s in propuesta.justificacion_extrema]
        if not any(isinstance(r, DatoMacro) for r in respaldo) or not any(
            isinstance(r, DocumentoFed) for r in respaldo
        ):
            problemas.append(
                "Un escenario extremo requiere al menos un dato macro y un documento "
                "de la Fed en justificacion_extrema."
            )
    return problemas
