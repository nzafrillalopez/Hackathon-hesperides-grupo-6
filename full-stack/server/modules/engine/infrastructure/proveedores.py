"""Composición de los proveedores del analista y lectura de credenciales locales."""

import os
from pathlib import Path

from ..application.analista import Pronosticador, PronosticadorEnCadena
from .pronosticador_claude import PronosticadorClaude
from .pronosticador_groq import PronosticadorGroq


def crear_pronosticador() -> PronosticadorEnCadena:
    """Opus 5.5 -> Sonnet 5.5 con menos esfuerzo y tokens -> Groq, si hay clave.

    1. Claude Opus 5.5 con esfuerzo alto: el analista principal.
    2. Claude Sonnet 5.5 con esfuerzo bajo y menos tokens: responde antes y tiene su
       propio límite de uso, así que cubre la saturación o el límite agotado de Opus.
       Comparte API y credenciales con el primero: no cubre una caída de Anthropic.
    3. Groq, otro proveedor y otra clave: cubre la caída o la falta de credenciales
       de Claude. Solo se añade si GROQ_API_KEY está definida.
    """
    eslabones: list[Pronosticador] = [
        PronosticadorClaude(modelo="claude-opus-5-5", esfuerzo="high", max_tokens=16000),
        PronosticadorClaude(
            modelo="claude-sonnet-5-5", esfuerzo="low", max_tokens=4000, espera_s=60.0
        ),
    ]
    if os.environ.get("GROQ_API_KEY"):
        eslabones.append(PronosticadorGroq())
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
