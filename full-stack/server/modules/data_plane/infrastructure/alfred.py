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
# Para obterner infromación macroeconomica histórica de la Fed, se puede usar la API de ALFRED (Archival Federal Reserve Economic Data).
CSV_ALFRED = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
HORA_ALFRED = ZoneInfo("America/Chicago")


def ipc_subyacente_alfred(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    dia_corte = consulta.as_of.astimezone(HORA_ALFRED).date()
    # ALFRED identifica la versión por día, sin hora de disponibilidad dentro de ese día.
    version = dia_corte - timedelta(days=1)
    inicio = (version - timedelta(days=130)).replace(day=1)
    query = urlencode({"id": SERIE_IPC, "cosd": inicio, "coed": version, "vintage_date": version})
    url = f"{CSV_ALFRED}?{query}"
    filas = csv.DictReader(StringIO(paginas.obtener(url, VIGENCIA_DOCUMENTO)))
    columna = f"{SERIE_IPC}_{version:%Y%m%d}"
    if filas.fieldnames != ["observation_date", columna]:
        raise FuenteNoDisponible("ALFRED no devolvió la versión histórica solicitada.")

    niveles: dict[date, Decimal] = {}
    try:
        for fila in filas:
            periodo = date.fromisoformat(fila["observation_date"])
            valor = fila[columna]
            if periodo.day != 1 or periodo > version:
                raise ValueError("Periodo inválido para una serie mensual histórica.")
            if valor and valor != ".":
                nivel = Decimal(valor)
                if not nivel.is_finite() or nivel <= 0:
                    raise ValueError("Nivel del índice inválido.")
                niveles[periodo] = nivel
    except (ValueError, TypeError, InvalidOperation, csv.Error) as error:
        raise FuenteNoDisponible("La versión histórica contiene observaciones del IPC inválidas.") from error

    if not niveles:
        return None
    periodo = max(niveles)
    anterior = (periodo - timedelta(days=1)).replace(day=1)
    if anterior not in niveles:
        return None
    variacion = ((niveles[periodo] / niveles[anterior] - 1) * 100).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_UP
    )
    return DatoMacro(
        source_id=f"alfred-cpilfesl-{periodo:%Y-%m}-mensual-{version:%Y%m%d}",
        indicador=IPC_SUBYACENTE,
        periodo=f"{periodo:%Y-%m}",
        unidad="%",
        valor=float(variacion),
        fecha_publicacion=None,
        url=url,
        localizador=f"{SERIE_IPC}, versión del {version}, variación de {anterior:%Y-%m} a {periodo:%Y-%m}.",
        base_comparacion="mensual",
        desestacionalizado=True,
        fecha_version=version,
        disponible_desde=datetime.combine(dia_corte, time.min, tzinfo=HORA_ALFRED),
    )
