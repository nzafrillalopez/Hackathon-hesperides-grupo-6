from datetime import date
from math import isclose
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from .evidencia import DatoMercado


DireccionMercado = Literal["bajada", "mantener", "subida"]
PREFIJO_POLYMARKET = "polymarket-"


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

    def registros(self) -> list[DatoMercado]:
        return [
            DatoMercado(
                source_id=f"{self.source_id}-{escenario.contrato.lower().replace('+', '-plus').replace(' ', '-')}",
                indicador=f"Probabilidad implícita de Polymarket de {_descripcion(escenario)}",
                periodo=self.fecha_reunion.isoformat(), unidad="%",
                valor=round(escenario.probabilidad_implicita * 100, 4),
                fecha_publicacion=escenario.observado_en, url=self.url,
                localizador=f"Contrato «{escenario.contrato}», probabilidad normalizada",
            )
            for escenario in self.escenarios
        ]


def _descripcion(escenario: EscenarioMercado) -> str:
    if escenario.direccion == "mantener":
        return "que la Fed mantenga el tipo"
    magnitud = escenario.contrato.split()[0]
    intervalo = " o más" if magnitud.endswith("+") else ""
    return f"una {escenario.direccion} de {magnitud.rstrip('+')} pb{intervalo}"
