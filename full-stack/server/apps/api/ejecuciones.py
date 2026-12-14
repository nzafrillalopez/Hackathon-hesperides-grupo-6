"""Resguardo persistente de reenvíos y resumen de la ejecución."""

import time
from hashlib import sha256
from typing import Annotated

from pydantic import Field, TypeAdapter

from modules.persistencia import Persistencia

Tarifa = Annotated[float, Field(ge=0, allow_inf_nan=False)]
TARIFAS = TypeAdapter(dict[str, tuple[Tarifa, Tarifa]])


class SolicitudesRecientes:
    def __init__(self, archivo):
        self.persistencia = Persistencia(archivo)
        with self.persistencia.conectar(inicializar=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS solicitudes_web "
                "(clave TEXT PRIMARY KEY, instante DOUBLE PRECISION NOT NULL)"
            )

    def reservar(self, clave):
        ahora = time.time()
        huella = sha256(clave.encode()).hexdigest()
        with self.persistencia.conectar() as db:
            db.execute("DELETE FROM solicitudes_web WHERE instante <= ?", (ahora - 3600,))
            return db.execute(
                "INSERT INTO solicitudes_web VALUES (?, ?) ON CONFLICT (clave) DO NOTHING", (huella, ahora),
            ).rowcount == 1


def resumen_medicion(analista, auditorias, reutilizaciones, inicio, tarifas):
    todas = [*analista, *(llamada for ronda in auditorias for llamada in ronda)]
    medibles = [c for c in todas if c.tokens_entrada is not None and c.tokens_salida is not None]
    estimacion = None
    if todas and len(medibles) == len(todas) and all(c.modelo in tarifas for c in medibles):
        estimacion = sum(
            c.tokens_entrada * tarifas[c.modelo][0] + c.tokens_salida * tarifas[c.modelo][1]
            for c in medibles
        ) / 1_000_000
    return {
        "llamadas_analista": len(analista),
        "llamadas_auditor": sum(map(len, auditorias)),
        "reintentos": max(0, len(analista) - 1) + sum(max(0, len(ronda) - 1) for ronda in auditorias),
        "tokens_entrada": sum(c.tokens_entrada for c in medibles),
        "tokens_salida": sum(c.tokens_salida for c in medibles),
        "llamadas_sin_tokens": len(todas) - len(medibles),
        "duracion_modelos_ms": round(sum(c.duracion_ms for c in todas), 1),
        "duracion_total_ms": round((time.perf_counter() - inicio) * 1000, 1),
        "evidencia_reutilizada": reutilizaciones,
        "coste_estimado_usd": estimacion,
    }


class PrevisionesAuditadas:
    """Instantáneas favorables, indexadas por evidencia y configuración, sin cartera."""

    def __init__(self, archivo):
        self.persistencia = Persistencia(archivo)
        with self.persistencia.conectar(inicializar=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS previsiones_web "
                "(huella TEXT PRIMARY KEY, vence DOUBLE PRECISION NOT NULL, resultado TEXT NOT NULL)"
            )

    def leer(self, huella):
        from modules.engine.application.coordinador import ResultadoFlujo

        with self.persistencia.conectar() as db:
            fila = db.execute(
                "SELECT resultado FROM previsiones_web WHERE huella = ? AND vence > ?",
                (huella, time.time()),
            ).fetchone()
        if fila is None:
            return None
        resultado = ResultadoFlujo.model_validate_json(fila[0])
        return resultado if resultado.dictamen and resultado.estado in {"aprobado", "con_observaciones"} else None

    def guardar(self, huella, resultado):
        if resultado.dictamen is None or resultado.estado not in {"aprobado", "con_observaciones"}:
            return
        ahora = time.time()
        with self.persistencia.conectar() as db:
            db.execute("DELETE FROM previsiones_web WHERE vence <= ?", (ahora,))
            db.execute(
                "INSERT INTO previsiones_web VALUES (?, ?, ?) ON CONFLICT (huella) DO UPDATE SET vence = excluded.vence, resultado = excluded.resultado",
                (huella, ahora + 86_400, resultado.model_dump_json()),
            )
