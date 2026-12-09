"""Compara reutilizar la conexión HTTP con el auditor frente a abrir una por petición.

    python -m apps.auditor --puerto 8001          (mejor sin claves, para aislar el protocolo)
    python -m apps.medir_a2a --auditor http://127.0.0.1:8001 --veces 30

Envía la propuesta del ejemplo congelado y mide, por auditoría, la ida y vuelta por A2A,
el tiempo que declara el auditor y la diferencia (coste del protocolo y la conexión).
"""

import argparse
import asyncio
import json
import statistics
import sys
import time

from modules.engine.domain.dictamen import SolicitudAuditoria
from modules.engine.domain.prevision import PropuestaProbabilistica
from modules.engine.infrastructure.a2a_auditor import ClienteAuditorA2A
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR

EJEMPLO = (
    RAIZ_SERVIDOR / "modules/engine/infrastructure/data/ejemplo_flujo_fed_2026-12-09.json"
)


async def medir(url: str, reutilizar: bool, veces: int, solicitud: SolicitudAuditoria) -> dict:
    ida_vuelta, protocolo = [], []
    async with ClienteAuditorA2A(url, reutilizar=reutilizar) as cliente:
        for _ in range(veces):
            inicio = time.perf_counter()
            dictamen = await cliente.auditar(solicitud)
            total = (time.perf_counter() - inicio) * 1000
            ida_vuelta.append(total)
            protocolo.append(total - (dictamen.duracion_ms or 0))
    return {
        "modo": "reutilizar" if reutilizar else "abrir_por_peticion",
        "veces": veces,
        "primera_ms": round(ida_vuelta[0], 1),
        "mediana_ida_vuelta_ms": round(statistics.median(ida_vuelta[1:] or ida_vuelta), 1),
        "mediana_protocolo_ms": round(statistics.median(protocolo[1:] or protocolo), 1),
    }


async def ejecutar(argumentos: argparse.Namespace) -> None:
    datos = json.loads(EJEMPLO.read_text(encoding="utf-8"))
    propuesta = PropuestaProbabilistica.model_validate(datos["propuesta"])
    solicitud = SolicitudAuditoria(propuesta=propuesta)
    for reutilizar in (True, False):
        resultado = await medir(argumentos.auditor, reutilizar, argumentos.veces, solicitud)
        print(json.dumps(resultado, ensure_ascii=False))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--auditor", default="http://127.0.0.1:8001")
    parser.add_argument("--veces", type=int, default=30)
    asyncio.run(ejecutar(parser.parse_args()))


if __name__ == "__main__":
    main()
