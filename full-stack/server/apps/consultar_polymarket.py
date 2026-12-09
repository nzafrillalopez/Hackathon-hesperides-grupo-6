"""Consulta los precios de Polymarket para una reunión de la Fed por MCP."""

import argparse
import asyncio
import json
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp.client import Client

from modules.engine.infrastructure.herramientas_mcp import servidor_stdio


async def consultar(reunion: date, corte: datetime) -> int:
    with TemporaryDirectory() as cache:
        servidor = servidor_stdio()
        servidor.env = {**(servidor.env or {}), "DATA_PLANE_CACHE": str(Path(cache) / "fuentes.sqlite3")}
        async with Client(servidor) as cliente:
            respuesta = await cliente.call_tool("obtener_evidencia", {
                "banco": "Fed", "fecha_reunion": reunion.isoformat(), "as_of": corte.isoformat(),
                "modo": "hibrido",
            })

    if respuesta.is_error or respuesta.structured_content is None:
        raise SystemExit(" ".join(getattr(bloque, "text", "") for bloque in respuesta.content))
    datos = respuesta.structured_content
    datos["evidencia"] = [registro for registro in datos["evidencia"] if registro["tipo"] == "mercado"]
    print(json.dumps(datos, ensure_ascii=False, indent=2))
    return int(not datos["evidencia"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reunion", required=True, type=date.fromisoformat, help="Fecha de la decisión.")
    parser.add_argument("--as-of", required=True, type=datetime.fromisoformat, help="Corte ISO 8601 con zona horaria.")
    argumentos = parser.parse_args()
    if argumentos.as_of.utcoffset() is None:
        parser.error("--as-of debe incluir zona horaria o desfase UTC.")
    raise SystemExit(asyncio.run(consultar(argumentos.reunion, argumentos.as_of)))


if __name__ == "__main__":
    main()
