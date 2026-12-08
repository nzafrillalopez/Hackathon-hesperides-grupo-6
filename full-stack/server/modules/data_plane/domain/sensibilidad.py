from dataclasses import dataclass
from decimal import Decimal
from math import isfinite


@dataclass(frozen=True)
class ResultadoSensibilidad:
    impacto_pct: float
    impacto_monetario: float


def calcular_sensibilidad(
    valor_mercado: float,
    duracion_modificada: float,
    shock_rendimiento_pb: float,
) -> ResultadoSensibilidad:
    """Estima el cambio de valor ante un desplazamiento paralelo de rendimientos."""
    if not isfinite(valor_mercado) or valor_mercado < 0:
        raise ValueError("El valor de mercado debe ser finito y mayor o igual que cero.")
    if not isfinite(duracion_modificada):
        raise ValueError("La duración modificada debe ser finita.")
    if not isfinite(shock_rendimiento_pb):
        raise ValueError("El shock de rendimiento debe ser finito.")

    shock_decimal = Decimal(str(shock_rendimiento_pb)) / 10_000
    variacion_relativa = -Decimal(str(duracion_modificada)) * shock_decimal
    impacto_pct = float(variacion_relativa * 100)
    impacto_monetario = float(variacion_relativa * Decimal(str(valor_mercado)))
    if not isfinite(impacto_pct) or not isfinite(impacto_monetario):
        raise ValueError("El impacto supera el rango numérico admitido.")

    return ResultadoSensibilidad(
        impacto_pct=impacto_pct or 0.0,
        impacto_monetario=impacto_monetario or 0.0,
    )
