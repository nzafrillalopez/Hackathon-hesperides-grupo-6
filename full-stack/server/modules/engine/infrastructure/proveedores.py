"""Composición de los proveedores del analista y lectura de credenciales locales."""

import os
from pathlib import Path

from ..application.analista import Calibrador, Pronosticador, PronosticadorEnCadena
from ..application.auditor import Auditor, HerramientasAuditoria
from .cuota import Cuota, PronosticadorLimitado, ruta_cuota
from .instrucciones import SISTEMA_AUDITOR, mensaje_revision
from .pronosticador_claude import PronosticadorClaude
from .pronosticador_gemini import MODELO_GEMINI, MODELO_GEMINI_LIGERO, PronosticadorGemini
from .pronosticador_groq import PronosticadorGroq

# Límites por defecto de cada clave compartida. Una previsión auditada usa unas dos llamadas.
POR_HORA = 10
POR_DIA = 40
# Una respuesta normal de Gemini tarda 4-12 s: más de esto suele ser saturación, y es
# mejor pasar al siguiente que esperar. Peor caso hasta Groq: 25 + 15 s, y solo una vez,
# porque después la cadena salta durante PAUSA_S a los proveedores que acaban de fallar.
ESPERA_GEMINI_S = 25.0
ESPERA_LIGERO_S = 15.0
PAUSA_S = 120
# Peso de la distribución del modelo frente a la inercia (repetir la decisión anterior).
# Se fija con la evaluación histórica (python -m apps.evaluar_historico). Con las mejoras
# de evidencia, en 2025-2026 mezclar no mejoró el Brier de forma apreciable (0,389 con
# 0,75 frente a 0,398 sin mezcla) y empeoró el acierto de dirección (71 % frente a 79 %):
# por defecto no se mezcla. El evento «calibracion» sigue indicando la referencia.
PESO_MODELO = 1.0
CLAVES_PROVEEDORES = ("GEMINI_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY")


def _entero(variable: str, defecto: int) -> int:
    valor = os.environ.get(variable, "").strip()
    if not valor:
        return defecto
    try:
        return int(valor)
    except ValueError as error:
        raise ValueError(f"{variable} debe ser un número entero, no {valor!r}.") from error


def _cuota(prefijo: str) -> Cuota:
    return Cuota(
        ruta_cuota(),
        por_hora=_entero(f"{prefijo}_MAX_LLAMADAS_HORA", POR_HORA),
        por_dia=_entero(f"{prefijo}_MAX_LLAMADAS_DIA", POR_DIA),
    )


def crear_pronosticador() -> PronosticadorEnCadena:
    """Gemini Flash -> Gemini Flash-Lite -> Groq -> Claude, según las claves disponibles.

    1. Gemini 3.5 Flash con razonamiento bajo: el analista principal.
    2. Gemini 3.5 Flash-Lite: cubre la saturación (503) o la cuota agotada del primero,
       que en Gemini va por modelo. Comparte clave: no cubre una clave revocada.
    3. Groq, otro proveedor y otra clave: cubre que Google falle por completo.
    4. Claude Opus 5.5 y Sonnet 5.5, solo si ANTHROPIC_API_KEY está definida: es de pago
       y cada persona usa su propia cuenta de la consola de Anthropic.

    Gemini y Groq usan claves compartidas del equipo y llevan una cuota local cada una
    (GEMINI_MAX_LLAMADAS_*, GROQ_MAX_LLAMADAS_*); los dos modelos Gemini comparten la suya.
    """
    eslabones: list[Pronosticador] = []
    if os.environ.get("GEMINI_API_KEY"):
        cuota = _cuota("GEMINI")
        eslabones += [
            PronosticadorLimitado(
                PronosticadorGemini(modelo=MODELO_GEMINI, espera_s=ESPERA_GEMINI_S),
                cuota,
                clave="gemini",
            ),
            PronosticadorLimitado(
                PronosticadorGemini(
                    modelo=MODELO_GEMINI_LIGERO, max_tokens=4000, espera_s=ESPERA_LIGERO_S
                ),
                cuota,
                clave="gemini",
            ),
        ]
    if os.environ.get("GROQ_API_KEY"):
        eslabones.append(PronosticadorLimitado(PronosticadorGroq(), _cuota("GROQ"), clave="groq"))
    if os.environ.get("ANTHROPIC_API_KEY"):
        eslabones += [
            PronosticadorClaude(modelo="claude-opus-5-5", esfuerzo="high", max_tokens=16000),
            PronosticadorClaude(
                modelo="claude-sonnet-5-5", esfuerzo="low", max_tokens=4000, espera_s=60.0
            ),
        ]
    if not eslabones:
        raise ValueError(
            "No hay ningún proveedor configurado: define GEMINI_API_KEY, GROQ_API_KEY o "
            "ANTHROPIC_API_KEY en full-stack/server/.env (ver .env.example)."
        )
    return PronosticadorEnCadena(eslabones, pausa_s=_entero("PAUSA_PROVEEDOR_S", PAUSA_S))


def crear_auditor(herramientas: HerramientasAuditoria) -> Auditor:
    """Auditor con su propia sesión MCP y, si hay alguna clave, revisión del razonamiento.

    El revisor usa la misma cadena de proveedores que el analista y, por tanto, la misma
    cuota: una previsión auditada gasta normalmente dos llamadas.
    """
    hay_clave = any(os.environ.get(clave) for clave in CLAVES_PROVEEDORES)
    revisor = crear_pronosticador() if hay_clave else None
    return Auditor(
        herramientas, revisor, sistema_revision=SISTEMA_AUDITOR, mensaje_revision=mensaje_revision,
        omitir_revision_si_rechazado=True,
    )


def crear_calibrador() -> Calibrador:
    """CALIBRACION_PESO_MODELO entre 0 y 1; 1 desactiva la mezcla con la inercia."""
    valor = os.environ.get("CALIBRACION_PESO_MODELO", "").strip()
    try:
        peso = float(valor) if valor else PESO_MODELO
    except ValueError as error:
        raise ValueError("CALIBRACION_PESO_MODELO debe ser un número entre 0 y 1.") from error
    return Calibrador(peso)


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
