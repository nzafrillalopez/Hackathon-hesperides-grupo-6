from datetime import date
from math import isclose
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator


DireccionMercado = Literal["bajada", "mantener", "subida"]


class EscenarioMercado(BaseModel):
    contrato: str
    direccion: DireccionMercado
    precio: float = Field(ge=0, le=1, allow_inf_nan=False)
    probabilidad_implicita: float = Field(ge=0, le=1, allow_inf_nan=False)
    observado_en: AwareDatetime


class ExpectativaMercado(BaseModel):
    source_id: str
    url: str
    fecha_reunion: date
    escenarios: list[EscenarioMercado] = Field(min_length=3)

    @model_validator(mode="after")
    def validar_distribucion(self) -> "ExpectativaMercado":
        if {e.direccion for e in self.escenarios} != {"bajada", "mantener", "subida"}:
            raise ValueError("El mercado debe cubrir bajada, pausa y subida.")
        if not isclose(sum(e.probabilidad_implicita for e in self.escenarios), 1.0):
            raise ValueError("Las probabilidades implícitas deben sumar 1.")
        return self

    @property
    def probabilidad_por_direccion(self) -> dict[DireccionMercado, float]:
        totales: dict[DireccionMercado, float] = {"bajada": 0.0, "mantener": 0.0, "subida": 0.0}
        for escenario in self.escenarios:
            totales[escenario.direccion] += escenario.probabilidad_implicita
        return totales


class ResultadoMercado(BaseModel):
    proveedor: Literal["Polymarket"] = "Polymarket"
    fecha_reunion: date
    as_of: AwareDatetime
    estado: Literal["disponible", "cache", "no_disponible"]
    expectativa: ExpectativaMercado | None = None
    probabilidad_por_direccion: dict[DireccionMercado, float] | None = None
    antiguedad_segundos: float | None = None
    aviso: str | None = None
