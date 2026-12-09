"""Ejecuta el agente analista de principio a fin desde la terminal.

    python -m apps.analista --reunion 2026-12-09 --as-of 2026-12-08T19:00:00+01:00 \\
        --valor 10000000 --duracion 6.5

Proveedores, en orden y según las claves definidas en el entorno o en full-stack/server/.env:
Gemini 3.5 Flash y Flash-Lite (GEMINI_API_KEY), Groq (GROQ_API_KEY) y Claude
(ANTHROPIC_API_KEY, opcional y de pago).
Con --auditor URL (por ejemplo http://127.0.0.1:8001, tras `python -m apps.auditor`) envía
la propuesta al auditor por A2A y, si la rechaza, corrige una vez con sus observaciones.
Los eventos salen por stderr, uno por línea; el resultado final, por stdout en JSON.
"""

import argparse
import asyncio
import json
import sys
from uuid import uuid4

from modules.engine.application.analista import Analista, ErrorAnalista
from modules.engine.application.coordinador import Coordinador
from modules.engine.domain.eventos import Evento
from modules.engine.domain.prevision import SolicitudPrevision
from modules.engine.infrastructure.a2a_auditor import ClienteAuditorA2A
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR, HerramientasMCP
from modules.engine.infrastructure.proveedores import (
    cargar_entorno,
    crear_calibrador,
    crear_pronosticador,
)


def _argumentos() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--banco", default="Fed")
    parser.add_argument("--reunion", required=True, help="Fecha de la decisión, AAAA-MM-DD.")
    parser.add_argument("--as-of", required=True, help="Corte informativo ISO 8601 con zona.")
    parser.add_argument("--valor", type=float, required=True, help="Valor de mercado.")
    parser.add_argument("--duracion", type=float, required=True, help="Duración modificada.")
    parser.add_argument("--modo", choices=("local", "hibrido"), default="local")
    parser.add_argument("--auditor", help="URL base del auditor A2A; sin ella no se audita.")
    parser.add_argument(
        "--abrir-por-peticion",
        action="store_true",
        help="Abre una conexión HTTP nueva con el auditor en cada auditoría (para comparar).",
    )
    return parser.parse_args()


def _mostrar(evento: Evento) -> None:
    print(evento.model_dump_json(), file=sys.stderr, flush=True)


async def ejecutar(argumentos: argparse.Namespace) -> int:
    solicitud = SolicitudPrevision(
        run_id=f"run-{uuid4().hex[:12]}",
        banco=argumentos.banco,
        fecha_reunion=argumentos.reunion,
        as_of=argumentos.as_of,
        modo=argumentos.modo,
        cartera={"valor_mercado": argumentos.valor, "duracion_modificada": argumentos.duracion},
    )
    try:
        pronosticador = crear_pronosticador()
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Proveedores: {pronosticador.nombre}", file=sys.stderr)
    mercado = None

    def emitir(evento: Evento) -> None:
        nonlocal mercado
        if evento.tipo == "mercado":
            mercado = evento.datos
        _mostrar(evento)

    try:
        async with HerramientasMCP() as herramientas:
            analista = Analista(
                herramientas, pronosticador, calibrador=crear_calibrador(),
                mercado=herramientas if solicitud.modo == "hibrido" else None,
            )
            if argumentos.auditor is None:
                resultado = await analista.prever(solicitud, emitir)
            else:
                async with ClienteAuditorA2A(
                    argumentos.auditor, reutilizar=not argumentos.abrir_por_peticion
                ) as auditor:
                    resultado = await Coordinador(analista, auditor).ejecutar(solicitud, emitir)
    except ErrorAnalista as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    finally:
        await pronosticador.cerrar()
    salida = resultado.model_dump(mode="json")
    if mercado is not None:
        salida["mercado"] = mercado
    print(json.dumps(salida, ensure_ascii=False, indent=2))
    return 0


def main() -> None:
    # La consola de Windows no usa UTF-8 por defecto y estropea los acentos.
    for flujo in (sys.stdout, sys.stderr):
        flujo.reconfigure(encoding="utf-8")
    cargar_entorno(RAIZ_SERVIDOR / ".env")
    sys.exit(asyncio.run(ejecutar(_argumentos())))


if __name__ == "__main__":
    main()
