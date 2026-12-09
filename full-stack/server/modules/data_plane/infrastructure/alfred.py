"""Series históricas de ALFRED (Archival FRED) en la versión que existía el día del corte.

ALFRED guarda cada versión publicada de una serie. Pedir la versión de la víspera del
corte garantiza que no entra ninguna revisión ni publicación posterior.
"""

import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import StringIO
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from ..domain.evidencia import ConsultaEvidencia, DatoMacro, FuenteNoDisponible
from .bls import IPC_SUBYACENTE
from .paginas import VIGENCIA_DOCUMENTO, Paginas

SERIE_IPC = "CPILFESL"
SERIE_EMPLEO = "PAYEMS"
SERIE_PARO = "UNRATE"
SERIE_TECHO = "DFEDTARU"
EMPLEO = "Empleo no agrícola de EE. UU."
PARO = "Tasa de paro de EE. UU."
TECHO = "Techo del rango objetivo de los fondos federales"
ULTIMO_CAMBIO = "Último cambio del techo del rango objetivo"
# Para obtener información macroeconómica histórica de la Fed se usa ALFRED (Archival
# Federal Reserve Economic Data).
CSV_ALFRED = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
HORA_ALFRED = ZoneInfo("America/Chicago")


class _Version:
    """Una serie de ALFRED tal como estaba publicada la víspera del corte."""

    def __init__(
        self, consulta: ConsultaEvidencia, paginas: Paginas, serie: str, dias: int,
        mensual: bool = True,
    ) -> None:
        self.serie = serie
        self.dia_corte = consulta.as_of.astimezone(HORA_ALFRED).date()
        # ALFRED identifica la versión por día, sin hora de disponibilidad dentro de ese día.
        self.version = self.dia_corte - timedelta(days=1)
        inicio = self.version - timedelta(days=dias)
        if mensual:
            inicio = inicio.replace(day=1)
        query = urlencode({
            "id": serie, "cosd": inicio, "coed": self.version, "vintage_date": self.version,
        })
        self.url = f"{CSV_ALFRED}?{query}"
        filas = csv.DictReader(StringIO(paginas.obtener(self.url, VIGENCIA_DOCUMENTO)))
        columna = f"{serie}_{self.version:%Y%m%d}"
        if filas.fieldnames != ["observation_date", columna]:
            raise FuenteNoDisponible("ALFRED no devolvió la versión histórica solicitada.")

        self.niveles: dict[date, Decimal] = {}
        try:
            for fila in filas:
                periodo = date.fromisoformat(fila["observation_date"])
                valor = fila[columna]
                if (mensual and periodo.day != 1) or periodo > self.version:
                    raise ValueError("Periodo inválido para la serie histórica.")
                if valor and valor != ".":
                    nivel = Decimal(valor)
                    if not nivel.is_finite() or nivel < 0:
                        raise ValueError("Nivel inválido.")
                    self.niveles[periodo] = nivel
        except (ValueError, TypeError, InvalidOperation, csv.Error) as error:
            raise FuenteNoDisponible(
                f"La versión histórica de {serie} contiene observaciones inválidas."
            ) from error

    def ultimo_y_anterior(self) -> tuple[date, Decimal, Decimal] | None:
        """Último mes con dato y el nivel del mes anterior, si ambos existen."""
        if not self.niveles:
            return None
        periodo = max(self.niveles)
        anterior = (periodo - timedelta(days=1)).replace(day=1)
        if anterior not in self.niveles:
            return None
        return periodo, self.niveles[periodo], self.niveles[anterior]

    def dato(self, source_id: str, localizador: str, **campos) -> DatoMacro:
        return DatoMacro(
            source_id=source_id,
            fecha_publicacion=None,
            url=self.url,
            localizador=f"{self.serie}, versión del {self.version}. {localizador}",
            fecha_version=self.version,
            disponible_desde=datetime.combine(self.dia_corte, time.min, tzinfo=HORA_ALFRED),
            **campos,
        )


def _redondear(valor: Decimal, paso: str = "0.1") -> float:
    return float(valor.quantize(Decimal(paso), rounding=ROUND_HALF_UP))


def ipc_subyacente_alfred(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    serie = _Version(consulta, paginas, SERIE_IPC, dias=130)
    if serie.niveles and min(serie.niveles.values()) <= 0:
        raise FuenteNoDisponible("La versión histórica contiene observaciones del IPC inválidas.")
    ultimos = serie.ultimo_y_anterior()
    if ultimos is None:
        return None
    periodo, nivel, anterior = ultimos
    return serie.dato(
        source_id=f"alfred-cpilfesl-{periodo:%Y-%m}-mensual-{serie.version:%Y%m%d}",
        indicador=IPC_SUBYACENTE,
        periodo=f"{periodo:%Y-%m}",
        unidad="%",
        valor=_redondear((nivel / anterior - 1) * 100),
        localizador=f"Variación de {anterior_mes(periodo):%Y-%m} a {periodo:%Y-%m}.",
        base_comparacion="mensual",
        desestacionalizado=True,
    )


def empleo_alfred(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    """Variación mensual del empleo no agrícola en puestos (PAYEMS está en miles)."""
    serie = _Version(consulta, paginas, SERIE_EMPLEO, dias=100)
    ultimos = serie.ultimo_y_anterior()
    if ultimos is None:
        return None
    periodo, nivel, anterior = ultimos
    return serie.dato(
        source_id=f"alfred-payems-{periodo:%Y-%m}-mensual-{serie.version:%Y%m%d}",
        indicador=EMPLEO,
        periodo=f"{periodo:%Y-%m}",
        unidad="puestos",
        valor=_redondear((nivel - anterior) * 1000, "1"),
        localizador=(
            f"Diferencia de {anterior_mes(periodo):%Y-%m} a {periodo:%Y-%m}, en miles x 1000."
        ),
        base_comparacion="mensual",
        desestacionalizado=True,
    )


def paro_alfred(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    serie = _Version(consulta, paginas, SERIE_PARO, dias=100)
    if not serie.niveles:
        return None
    periodo = max(serie.niveles)
    return serie.dato(
        source_id=f"alfred-unrate-{periodo:%Y-%m}-nivel-{serie.version:%Y%m%d}",
        indicador=PARO,
        periodo=f"{periodo:%Y-%m}",
        unidad="%",
        valor=_redondear(serie.niveles[periodo]),
        localizador=f"Nivel de {periodo:%Y-%m}.",
        base_comparacion="nivel",
        desestacionalizado=True,
    )


def techo_objetivo_alfred(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    """Techo del rango objetivo vigente la víspera del corte (serie diaria)."""
    serie = _Version(consulta, paginas, SERIE_TECHO, dias=730, mensual=False)
    if not serie.niveles:
        return None
    dia = max(serie.niveles)
    return serie.dato(
        source_id=f"alfred-dfedtaru-{dia:%Y-%m-%d}-nivel",
        indicador=TECHO,
        periodo=f"{dia:%Y-%m-%d}",
        unidad="%",
        valor=_redondear(serie.niveles[dia], "0.01"),
        localizador=f"Nivel vigente el {dia}.",
        base_comparacion="nivel",
        desestacionalizado=False,
    )


def ultimo_cambio_alfred(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    """Tamaño (pb) y fecha de entrada en vigor del último cambio del techo en dos años."""
    serie = _Version(consulta, paginas, SERIE_TECHO, dias=730, mensual=False)
    dias = sorted(serie.niveles)
    for dia, previo in zip(reversed(dias), reversed(dias[:-1])):
        if serie.niveles[dia] != serie.niveles[previo]:
            cambio = (serie.niveles[dia] - serie.niveles[previo]) * 100
            return serie.dato(
                source_id=f"alfred-dfedtaru-cambio-{dia:%Y-%m-%d}",
                indicador=ULTIMO_CAMBIO,
                periodo=f"{dia:%Y-%m-%d}",
                unidad="pb",
                valor=_redondear(cambio, "1"),
                localizador=(
                    f"De {serie.niveles[previo]} % a {serie.niveles[dia]} %, vigente desde {dia}."
                ),
                base_comparacion="cambio",
                desestacionalizado=False,
            )
    return None


def anterior_mes(periodo: date) -> date:
    return (periodo - timedelta(days=1)).replace(day=1)
