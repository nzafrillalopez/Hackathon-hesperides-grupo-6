"""Evaluación histórica del analista: predice reuniones pasadas de la Fed sin ver su resultado.

    python -m apps.evaluar_historico --desde 2025-01-01 --hasta 2026-11-30 --proveedor groq

Para cada reunión del calendario oficial del FOMC en el intervalo:
1. Pide la evidencia en modo híbrido con corte la víspera a las 23:59 (hora de Nueva York):
   comunicado y acta anteriores e IPC en la versión que existía entonces (ALFRED). El MCP
   descarta todo lo publicado después del corte.
2. El analista propone la distribución; el auditor determinista la comprueba (sin modelo).
3. Compara con lo que pasó: el techo del rango objetivo (serie DFEDTARU de FRED) antes y
   después de la reunión.

Métricas por reunión: acierto de dirección, probabilidad dada al resultado real, Brier
multiclase sobre la rejilla, error del cambio esperado. Se comparan con dos referencias
sin modelo: «persistencia» (siempre mantener) e «inercia» (repetir el último movimiento).

Aviso: el modelo puede recordar decisiones anteriores a su fecha de corte de
entrenamiento. Se informa por año para poder separar lo que pudo memorizar.
"""

import argparse
import asyncio
import csv
import json
import math
import re
import sys
import time
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from apps.data_mcp import _ruta_cache, crear_servidor
from modules.data_plane.infrastructure.paginas import VIGENCIA_INDICE, Paginas
from modules.engine.application.analista import (
    Analista,
    Calibrador,
    ErrorAnalista,
    PronosticadorEnCadena,
)
from modules.engine.application.auditor import Auditor
from modules.engine.domain.dictamen import SolicitudAuditoria
from modules.engine.domain.lectura import inercia as inercia_evidencia
from modules.engine.domain.prevision import CAMBIOS_ADMITIDOS, SolicitudPrevision
from modules.engine.infrastructure.cuota import Cuota, PronosticadorLimitado, ruta_cuota
from modules.engine.infrastructure.herramientas_mcp import RAIZ_SERVIDOR, HerramientasMCP
from modules.engine.infrastructure.pronosticador_gemini import (
    MODELO_GEMINI,
    MODELO_GEMINI_LIGERO,
    PronosticadorGemini,
)
from modules.engine.infrastructure.pronosticador_groq import PronosticadorGroq
from modules.engine.infrastructure.proveedores import cargar_entorno

NUEVA_YORK = ZoneInfo("America/New_York")
CALENDARIO_FOMC = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
COMUNICADO = re.compile(r"/newsevents/pressreleases/monetary(\d{8})a\.htm", re.I)
CONFERENCIA = re.compile(r"/monetarypolicy/fomcpres+conf(\d{8})\.htm", re.I)
FRED_TECHO = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFEDTARU&cosd={desde}"
SALIDA = RAIZ_SERVIDOR.parent / "evals" / "resultados"


def reuniones(paginas: Paginas, desde: date, hasta: date) -> list[date]:
    """Fechas de decisión: comunicado y rueda de prensa el mismo día en el calendario oficial.

    Exigir la rueda de prensa descarta comunicados que no son decisiones de tipos, como el
    del marco de política de agosto de 2025.
    """
    calendario = BeautifulSoup(paginas.obtener(CALENDARIO_FOMC, VIGENCIA_INDICE), "html.parser")

    def fechas(patron: re.Pattern) -> set[date]:
        return {
            datetime.strptime(marca[1], "%Y%m%d").date()
            for enlace in calendario.select("a[href]")
            if (marca := patron.search(enlace["href"]))
        }

    return sorted(f for f in fechas(COMUNICADO) & fechas(CONFERENCIA) if desde <= f <= hasta)


def techo_diario(paginas: Paginas, desde: date) -> dict[date, float]:
    texto = paginas.obtener(FRED_TECHO.format(desde=desde - timedelta(days=60)), VIGENCIA_INDICE)
    return {
        date.fromisoformat(fila["observation_date"]): float(fila["DFEDTARU"])
        for fila in csv.DictReader(StringIO(texto))
        if fila["DFEDTARU"] not in ("", ".")
    }


def cambio_real(techo: dict[date, float], reunion: date) -> int | None:
    """Puntos básicos entre la víspera y tres días después (el cambio rige al día siguiente)."""
    antes, despues = techo.get(reunion - timedelta(days=1)), techo.get(reunion + timedelta(days=3))
    if antes is None or despues is None:
        return None
    return round((despues - antes) * 100)


def direccion(cambio: int) -> str:
    return "subida" if cambio > 0 else "bajada" if cambio < 0 else "mantener"


def metricas(distribucion: dict[int, float], real: int) -> dict:
    esperado = sum(c * p for c, p in distribucion.items())
    p_real = distribucion.get(real, 0.0)
    por_direccion = {"subida": 0.0, "mantener": 0.0, "bajada": 0.0}
    for c, p in distribucion.items():
        por_direccion[direccion(c)] += p
    # Dirección con más probabilidad; empate a favor de mantener, como en el contrato.
    elegida = max(por_direccion, key=lambda d: (por_direccion[d], d == "mantener"))
    return {
        "acierto_direccion": elegida == direccion(real),
        "prob_real": round(p_real, 4),
        "brier": round(sum(
            (distribucion.get(c, 0.0) - (c == real)) ** 2 for c in CAMBIOS_ADMITIDOS
        ), 4),
        "log": round(-math.log(max(p_real, 0.01)), 4),
        "error_esperado_pb": round(abs(esperado - real), 2),
    }


def persistencia(_: int | None) -> dict[int, float]:
    return {0: 1.0}


def inercia(anterior: int | None) -> dict[int, float]:
    if not anterior:
        return {0: 0.8, -25: 0.1, 25: 0.1}
    return {0: 0.4, anterior: 0.6}


def crear_modelo(proveedor: str, cuota: Cuota) -> PronosticadorEnCadena:
    if proveedor == "groq":
        eslabones = [PronosticadorLimitado(PronosticadorGroq(), cuota, clave="groq")]
    else:
        eslabones = [
            PronosticadorLimitado(PronosticadorGemini(modelo=MODELO_GEMINI, espera_s=25), cuota,
                                  clave="gemini"),
            PronosticadorLimitado(
                PronosticadorGemini(modelo=MODELO_GEMINI_LIGERO, max_tokens=4000, espera_s=15),
                cuota, clave="gemini",
            ),
        ]
    return PronosticadorEnCadena(eslabones)


def comparar_pesos(filas: list[dict]) -> dict[str, dict]:
    """Métricas de la mezcla modelo/inercia para varios pesos, con lo ya obtenido."""
    resultados = {}
    for peso in (0.0, 0.25, 0.5, 0.75, 1.0):
        metricas_peso = []
        for fila in filas:
            anterior = fila.get("cambio_anterior_segun_evidencia")
            if "distribucion" not in fila or anterior is None:
                continue
            modelo = {int(c): p for c, p in fila["distribucion"].items()}
            referencia = inercia_evidencia(anterior)
            mezcla = {
                c: peso * modelo.get(c, 0) + (1 - peso) * referencia.get(c, 0)
                for c in set(modelo) | set(referencia)
            }
            metricas_peso.append({"m": metricas(mezcla, fila["real_pb"])})
        resultados[f"{peso:g}"] = resumen(metricas_peso, "m")
    return resultados


def resumen(filas: list[dict], clave: str) -> dict:
    validas = [f for f in filas if f.get(clave)]
    if not validas:
        return {"n": 0}
    m = [f[clave] for f in validas]
    return {
        "n": len(m),
        "acierto_direccion": round(sum(x["acierto_direccion"] for x in m) / len(m), 3),
        "prob_real_media": round(sum(x["prob_real"] for x in m) / len(m), 3),
        "brier_medio": round(sum(x["brier"] for x in m) / len(m), 3),
        "log_medio": round(sum(x["log"] for x in m) / len(m), 3),
        "error_esperado_medio_pb": round(sum(x["error_esperado_pb"] for x in m) / len(m), 2),
    }


async def evaluar(argumentos: argparse.Namespace) -> Path:
    paginas = Paginas(_ruta_cache())
    fechas = reuniones(paginas, argumentos.desde, argumentos.hasta)
    techo = techo_diario(paginas, argumentos.desde)
    cuota = Cuota(ruta_cuota(), por_hora=argumentos.max_llamadas, por_dia=argumentos.max_llamadas)
    modelo = crear_modelo(argumentos.proveedor, cuota)
    print(f"{len(fechas)} reuniones, proveedor {modelo.nombre}", file=sys.stderr)
    archivo = SALIDA / (
        f"historico_{argumentos.proveedor}_{argumentos.desde}_{argumentos.hasta}_con_polymarket.json"
    )
    hechas: dict[str, dict] = {}
    if argumentos.reanudar and archivo.is_file():
        previas = json.loads(archivo.read_text(encoding="utf-8"))["reuniones"]
        hechas = {f["reunion"]: f for f in previas if "analista" in f}
        print(f"Reanudando: {len(hechas)} reuniones ya evaluadas.", file=sys.stderr)

    filas: list[dict] = []
    anterior: int | None = None
    primera = True
    try:
        async with HerramientasMCP(crear_servidor()) as herramientas:
            # Peso 1: la propuesta queda sin mezclar, pero el evento de calibración dice
            # qué decidió la reunión anterior según la evidencia. Los pesos se comparan
            # después sin volver a llamar al modelo.
            analista = Analista(herramientas, modelo, calibrador=Calibrador(1.0))
            auditor = Auditor(herramientas)
            for reunion in fechas:
                real = cambio_real(techo, reunion)
                if reunion.isoformat() in hechas:
                    filas.append(hechas[reunion.isoformat()])
                    anterior = real
                    continue
                if not primera:
                    # Los planes gratuitos limitan tokens por minuto (Groq: ~8.000).
                    await asyncio.sleep(argumentos.espera)
                primera = False
                corte = datetime.combine(reunion - timedelta(days=1), datetime.max.time(),
                                         tzinfo=NUEVA_YORK).replace(second=0, microsecond=0)
                fila: dict = {"reunion": reunion.isoformat(), "real_pb": real,
                              "as_of": corte.isoformat()}
                fila["persistencia"] = metricas(persistencia(anterior), real)
                fila["inercia"] = metricas(inercia(anterior), real)
                solicitud = SolicitudPrevision(
                    run_id=f"eval-{reunion.isoformat()}", banco="Fed", fecha_reunion=reunion,
                    as_of=corte, modo="hibrido",
                    cartera={"valor_mercado": 10_000_000, "duracion_modificada": 6.5},
                )
                eventos: list = []
                inicio = time.perf_counter()
                try:
                    propuesta = await analista.prever(solicitud, eventos.append)
                except ErrorAnalista as error:
                    fila["error"] = f"{type(error).__name__}: {error}"
                else:
                    distribucion = {e.cambio_pb: e.probabilidad for e in propuesta.escenarios}
                    dictamen = await auditor.auditar(
                        SolicitudAuditoria(propuesta=propuesta, modo="hibrido")
                    )
                    datos = next(e.datos for e in eventos if e.tipo == "propuesta")
                    calibracion = next(e.datos for e in eventos if e.tipo == "calibracion")
                    fila |= {
                        "analista": metricas(distribucion, real),
                        "distribucion": {str(c): p for c, p in sorted(distribucion.items())},
                        "cambio_esperado_pb": propuesta.cambio_esperado_pb,
                        "cambio_anterior_segun_evidencia": calibracion[
                            "cambio_reunion_anterior_pb"
                        ],
                        "modelo": datos["modelo"],
                        "tokens": datos["tokens_entrada"] + datos["tokens_salida"],
                        "correcciones": sum(e.tipo == "correccion" for e in eventos),
                        "dictamen": dictamen.estado,
                        "observaciones": [o.mensaje for o in dictamen.observaciones],
                        "evidencia": propuesta.referencias,
                        "razonamiento": propuesta.razonamiento,
                    }
                fila["segundos"] = round(time.perf_counter() - inicio, 1)
                avisos = next((e.datos["avisos"] for e in eventos if e.tipo == "evidencia"), [])
                fila["avisos_evidencia"] = avisos
                filas.append(fila)
                _linea(fila)
                anterior = real
    finally:
        await modelo.cerrar()

    informe = {
        "pesos": comparar_pesos(filas),
        "generado": datetime.now(NUEVA_YORK).isoformat(timespec="seconds"),
        "proveedor": argumentos.proveedor,
        "intervalo": [argumentos.desde.isoformat(), argumentos.hasta.isoformat()],
        "resumen": {
            nombre: resumen(filas, nombre) for nombre in ("analista", "persistencia", "inercia")
        },
        "resumen_por_anio": {
            str(anio): {
                nombre: resumen([f for f in filas if f["reunion"].startswith(str(anio))], nombre)
                for nombre in ("analista", "persistencia", "inercia")
            }
            for anio in sorted({int(f["reunion"][:4]) for f in filas})
        },
        "reuniones": filas,
    }
    SALIDA.mkdir(parents=True, exist_ok=True)
    archivo.write_text(json.dumps(informe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(informe["resumen"], ensure_ascii=False, indent=2))
    return archivo


def _linea(fila: dict) -> None:
    if "analista" in fila:
        a = fila["analista"]
        texto = (f"esperado {fila['cambio_esperado_pb']:+6.1f} | P(real) {a['prob_real']:.2f} | "
                 f"{'ok ' if a['acierto_direccion'] else 'MAL'} | dictamen {fila['dictamen']}")
    else:
        texto = fila.get("error", "")[:120]
    print(f"{fila['reunion']} real {fila['real_pb']:+4d} pb | {texto} | {fila['segundos']} s",
          file=sys.stderr, flush=True)


def main() -> None:
    for flujo in (sys.stdout, sys.stderr):
        flujo.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--desde", type=date.fromisoformat, default=date(2025, 1, 1))
    parser.add_argument("--hasta", type=date.fromisoformat, default=date(2026, 11, 30))
    parser.add_argument("--proveedor", choices=("gemini", "groq"), default="groq")
    parser.add_argument(
        "--max-llamadas", type=int, default=25,
        help="Tope de llamadas al modelo para esta evaluación (por hora y por día).",
    )
    parser.add_argument(
        "--espera", type=float, default=30.0,
        help="Segundos entre reuniones, para no superar el límite por minuto del proveedor.",
    )
    parser.add_argument(
        "--reanudar", action="store_true",
        help="Reutiliza las reuniones ya evaluadas del informe anterior y repite las demás.",
    )
    cargar_entorno(RAIZ_SERVIDOR / ".env")
    asyncio.run(evaluar(parser.parse_args()))


if __name__ == "__main__":
    main()
