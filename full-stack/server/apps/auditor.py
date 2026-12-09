"""Servidor A2A del agente auditor.

    python -m apps.auditor --puerto 8001

Publica su agent card en /.well-known/agent-card.json y atiende JSON-RPC en /a2a.
Tiene su propia sesión MCP con el servidor de evidencia y, si hay claves en el entorno o
en full-stack/server/.env, revisa el razonamiento con la misma cadena de modelos que el
analista (y la misma cuota).
"""

import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from starlette.applications import Starlette

from modules.engine.infrastructure.a2a_auditor import crear_app_auditor
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR, HerramientasMCP
from modules.engine.infrastructure.proveedores import cargar_entorno, crear_auditor


def crear_app(url_publica: str) -> Starlette:
    herramientas = HerramientasMCP()
    auditor = crear_auditor(herramientas)

    @asynccontextmanager
    async def ciclo_de_vida(_: Starlette) -> AsyncIterator[None]:
        async with herramientas:
            yield
        if auditor.revisor is not None:
            await auditor.revisor.cerrar()

    return crear_app_auditor(auditor, url_publica, lifespan=ciclo_de_vida)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--puerto", type=int, default=8001)
    parser.add_argument(
        "--url-publica",
        help="URL con la que lo ven los clientes, si no es http://host:puerto.",
    )
    argumentos = parser.parse_args()
    cargar_entorno(RAIZ_SERVIDOR / ".env")
    url = argumentos.url_publica or f"http://{argumentos.host}:{argumentos.puerto}"
    uvicorn.run(crear_app(url), host=argumentos.host, port=argumentos.puerto)


if __name__ == "__main__":
    main()
