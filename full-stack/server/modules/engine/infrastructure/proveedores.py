"""Composición de los proveedores del analista y lectura de credenciales locales."""

import os
from pathlib import Path

from ..application.analista import Pronosticador, PronosticadorEnCadena
from .cuota import Cuota, PronosticadorLimitado, ruta_cuota
from .pronosticador_claude import PronosticadorClaude
from .pronosticador_groq import PronosticadorGroq

# Límites por defecto de la clave de Groq compartida. Una previsión usa una o dos llamadas.
GROQ_POR_HORA = 10
GROQ_POR_DIA = 40


def _entero(variable: str, defecto: int) -> int:
    valor = os.environ.get(variable, "").strip()
    if not valor:
        return defecto
    try:
        return int(valor)
    except ValueError as error:
        raise ValueError(f"{variable} debe ser un número entero, no {valor!r}.") from error


def crear_pronosticador() -> PronosticadorEnCadena:
    """Opus 5.5 -> Sonnet 5.5 con menos esfuerzo y tokens -> Groq con cuota, si hay clave.

    1. Claude Opus 5.5 con esfuerzo alto: el analista principal.
    2. Claude Sonnet 5.5 con esfuerzo bajo y menos tokens: responde antes y tiene su
       propio límite de uso, así que cubre la saturación o el límite agotado de Opus.
       Comparte API y credenciales con el primero: no cubre una caída de Anthropic.
    3. Groq, otro proveedor y otra clave: cubre la caída o la falta de credenciales
       de Claude. Solo se añade si GROQ_API_KEY está definida, y con una cuota local
       (GROQ_MAX_LLAMADAS_HORA, GROQ_MAX_LLAMADAS_DIA) porque la clave es compartida.
    """
    eslabones: list[Pronosticador] = [
        PronosticadorClaude(modelo="claude-opus-5-5", esfuerzo="high", max_tokens=16000),
        PronosticadorClaude(
            modelo="claude-sonnet-5-5", esfuerzo="low", max_tokens=4000, espera_s=60.0
        ),
    ]
    if os.environ.get("GROQ_API_KEY"):
        cuota = Cuota(
            ruta_cuota(),
            por_hora=_entero("GROQ_MAX_LLAMADAS_HORA", GROQ_POR_HORA),
            por_dia=_entero("GROQ_MAX_LLAMADAS_DIA", GROQ_POR_DIA),
        )
        eslabones.append(PronosticadorLimitado(PronosticadorGroq(), cuota))
    return PronosticadorEnCadena(eslabones)


def cargar_entorno(archivo: Path) -> None:
    """Lee un .env de líneas CLAVE=valor sin pisar las variables ya definidas."""
    if not archivo.is_file():
        return
    for linea in archivo.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip("\"'"))
