"""Cálculos deterministas sobre la evidencia que el modelo no debe hacer por su cuenta.

- Equivalente anual de las variaciones mensuales: el modelo tiende a comparar un 0,2 %
  mensual con el objetivo del 2 % anual y a leerlo como inflación baja.
- Detección de esa lectura equivocada en el razonamiento, para el auditor.
- Referencia de inercia (repetir la decisión anterior) y su mezcla con la distribución del
  modelo. En la evaluación histórica la inercia acertó más que el modelo solo.
"""

import re
from collections.abc import Iterable
from datetime import date, timedelta

from modules.data_plane.domain.evidencia import DatoMacro, DocumentoFed

from .prevision import LIMITE_ORDINARIO_PB, Escenario, PropuestaProbabilistica

OBJETIVO_INFLACION = 2.0
# Por encima de esto, describir la inflación como baja es una lectura equivocada.
UMBRAL_LECTURA_BAJA = 2.5
# Indicador del registro de ALFRED con el último cambio del techo del rango objetivo.
ULTIMO_CAMBIO = "Último cambio del techo del rango objetivo"
# El nuevo techo rige al día siguiente de la decisión (o pocos días después).
DIAS_ENTRADA_EN_VIGOR = 3

Registro = DatoMacro | DocumentoFed


def equivalente_anual(dato: DatoMacro) -> float | None:
    """Tasa anual compuesta de una variación mensual en %, o None si no aplica."""
    if dato.unidad != "%" or dato.base_comparacion != "mensual":
        return None
    return round(((1 + dato.valor / 100) ** 12 - 1) * 100, 1)


_MENCIONA_INFLACION = re.compile(r"inflaci[oó]n|\bipc\b|\bcpi\b|precios", re.I)
_LA_LLAMA_BAJA = re.compile(
    r"(?<!a la )\b(?:muy baja|baja|d[eé]bil|tenue|contenida|muy por debajo|"
    r"por debajo del objetivo)\b",
    re.I,
)


def lecturas_dudosas(
    razonamiento: str, evidencia: Iterable[Registro]
) -> list[tuple[DatoMacro, float]]:
    """Datos de inflación mensual altos en términos anuales que el razonamiento llama bajos."""
    altos = [
        (dato, anual)
        for dato in evidencia
        if isinstance(dato, DatoMacro)
        and _MENCIONA_INFLACION.search(dato.indicador)
        and (anual := equivalente_anual(dato)) is not None
        and anual >= UMBRAL_LECTURA_BAJA
    ]
    if not altos:
        return []
    frases = re.split(r"(?<=[.;:])\s+", razonamiento)
    if any(_MENCIONA_INFLACION.search(f) and _LA_LLAMA_BAJA.search(f) for f in frases):
        return altos
    return []


def cambio_reunion_anterior(evidencia: Iterable[Registro]) -> int | None:
    """Lo que decidió la reunión anterior, en pb, o None si la evidencia no lo permite saber.

    Se cruza la fecha del último comunicado con la entrada en vigor del último cambio del
    techo del rango objetivo: si el cambio rigió justo después de esa reunión, fue suyo.
    """
    registros = list(evidencia)
    comunicados = [
        r for r in registros if isinstance(r, DocumentoFed) and r.tipo == "comunicado"
    ]
    cambio = next(
        (r for r in registros if isinstance(r, DatoMacro) and r.indicador == ULTIMO_CAMBIO),
        None,
    )
    if not comunicados or cambio is None:
        return None
    reunion = max(c.fecha_reunion for c in comunicados)
    vigor = date.fromisoformat(cambio.periodo)
    if reunion < vigor <= reunion + timedelta(days=DIAS_ENTRADA_EN_VIGOR):
        return int(cambio.valor)
    return 0


def inercia(cambio_anterior: int) -> dict[int, float]:
    """Repetir la decisión anterior, con margen para lo contrario."""
    if cambio_anterior == 0:
        return {0: 0.8, -25: 0.1, 25: 0.1}
    return {0: 0.4, cambio_anterior: 0.6}


def mezclar(
    propuesta: PropuestaProbabilistica, referencia: dict[int, float], peso_modelo: float
) -> PropuestaProbabilistica:
    """peso_modelo * modelo + (1 - peso_modelo) * referencia, con las mismas citas."""
    if not 0 <= peso_modelo <= 1:
        raise ValueError("peso_modelo debe estar entre 0 y 1.")
    modelo = {e.cambio_pb: e.probabilidad for e in propuesta.escenarios}
    mezcla = {
        cambio: round(
            peso_modelo * modelo.get(cambio, 0.0)
            + (1 - peso_modelo) * referencia.get(cambio, 0.0), 6,
        )
        for cambio in sorted(set(modelo) | set(referencia))
    }
    mezcla = {cambio: p for cambio, p in mezcla.items() if p > 0}
    # El redondeo puede dejar la suma a una millonésima de 1: se ajusta en el mayor.
    mayor = max(mezcla, key=mezcla.get)
    mezcla[mayor] = round(mezcla[mayor] + 1 - sum(mezcla.values()), 6)

    extremos = any(abs(cambio) > LIMITE_ORDINARIO_PB for cambio in mezcla)
    campos = {nombre: getattr(propuesta, nombre) for nombre in type(propuesta).model_fields}
    return PropuestaProbabilistica(**{
        **campos,
        "escenarios": [Escenario(cambio_pb=c, probabilidad=p) for c, p in mezcla.items()],
        "justificacion_extrema": propuesta.justificacion_extrema if extremos else [],
    })
