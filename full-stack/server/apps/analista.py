"""Ejecuta el agente analista de principio a fin desde la terminal.

    python -m apps.analista --reunion 2026-12-09 --as-of 2026-12-08T19:00:00+01:00 \\
        --valor 10000000 --duracion 6.5

Los eventos salen por stderr, uno por línea; la propuesta final, por stdout en JSON.
"""

import argparse
import asyncio
import json
import sys
from uuid import uuid4

from modules.engine.application.analista import Analista, ErrorAnalista
from modules.engine.domain.eventos import Evento
from modules.engine.domain.prevision import SolicitudPrevision
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP
from modules.engine.infrastructure.pronosticador_claude import MODELO, PronosticadorClaude


def _argumentos() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--banco", default="Fed")
    parser.add_argument("--reunion", required=True, help="Fecha de la decisión, AAAA-MM-DD.")
    parser.add_argument("--as-of", required=True, help="Corte informativo ISO 8601 con zona.")
    parser.add_argument("--valor", type=float, required=True, help="Valor de mercado.")
    parser.add_argument("--duracion", type=float, required=True, help="Duración modificada.")
    parser.add_argument("--modo", choices=("local", "hibrido"), default="local")
    parser.add_argument("--modelo", default=MODELO)
    parser.add_argument("--esfuerzo", default="high")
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
    pronosticador = PronosticadorClaude(modelo=argumentos.modelo, esfuerzo=argumentos.esfuerzo)
    async with HerramientasMCP() as herramientas:
        try:
            propuesta = await Analista(herramientas, pronosticador).prever(solicitud, _mostrar)
        except ErrorAnalista as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
    print(json.dumps(propuesta.model_dump(mode="json"), ensure_ascii=False, indent=2))
    return 0


def main() -> None:
    sys.exit(asyncio.run(ejecutar(_argumentos())))


if __name__ == "__main__":
    main()
