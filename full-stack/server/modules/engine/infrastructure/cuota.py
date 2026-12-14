"""Cuota de uso de un proveedor compartido, como la clave de Groq del equipo.

Protege de agotar la cuota por accidente (bucles, pruebas repetidas, varias personas a la
vez). No protege de alguien que tenga la clave y la use fuera de este código: para eso la
clave debe vivir solo en el servidor desplegado.

En una máquina cuenta las llamadas de esa máquina; en el servidor desplegado, las de todos
sus usuarios, y así funciona como presupuesto total de la clave.
"""

import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from modules.data_plane.domain.evidencia import ResultadoEvidencia
from modules.persistencia import Persistencia

from ..application.analista import (
    Generacion,
    M,
    Pronosticador,
    ProveedorNoDisponible,
    RespuestaModelo,
)
from ..domain.prevision import SolicitudPrevision
from ..domain.uso_modelo import medir_llamada

HORA = 3600
DIA = 24 * HORA


def ruta_cuota() -> Path:
    directorio = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return Path(os.environ.get("CUOTA_LLM", directorio / "hackathon" / "cuota_llm.sqlite3"))


class Cuota:
    def __init__(
        self,
        archivo: Path,
        por_hora: int,
        por_dia: int,
        reloj: Callable[[], float] = time.time,
    ) -> None:
        if por_hora < 0 or por_dia < 0:
            raise ValueError("Los límites de la cuota no pueden ser negativos.")
        self.persistencia = Persistencia(archivo)
        self.por_hora = por_hora
        self.por_dia = por_dia
        self.reloj = reloj
        with self.persistencia.conectar(inicializar=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS llamadas "
                "(proveedor TEXT NOT NULL, instante DOUBLE PRECISION NOT NULL)"
            )

    def reservar(self, proveedor: str) -> None:
        """Anota una llamada si cabe en la cuota; si no, lanza ProveedorNoDisponible.

        La llamada cuenta aunque luego falle: un proveedor que falla también gasta cuota.
        """
        ahora = self.reloj()
        with self.persistencia.conectar(cuota=True) as db:
            db.execute("DELETE FROM llamadas WHERE instante <= ?", (ahora - DIA,))
            en_hora, en_dia = db.execute(
                "SELECT COUNT(CASE WHEN instante > ? THEN 1 END), COUNT(*) FROM llamadas "
                "WHERE proveedor = ?",
                (ahora - HORA, proveedor),
            ).fetchone()
            if en_hora >= self.por_hora:
                raise ProveedorNoDisponible(
                    f"Cuota local de {proveedor} agotada: {self.por_hora} llamadas por hora."
                )
            if en_dia >= self.por_dia:
                raise ProveedorNoDisponible(
                    f"Cuota local de {proveedor} agotada: {self.por_dia} llamadas al día."
                )
            db.execute("INSERT INTO llamadas VALUES (?, ?)", (proveedor, ahora))

    def usadas(self, proveedor: str) -> tuple[int, int]:
        ahora = self.reloj()
        with self.persistencia.conectar() as db:
            return db.execute(
                "SELECT COUNT(CASE WHEN instante > ? THEN 1 END), COUNT(CASE WHEN instante > ? THEN 1 END) "
                "FROM llamadas WHERE proveedor = ?",
                (ahora - HORA, ahora - DIA, proveedor),
            ).fetchone()


class PronosticadorLimitado:
    """Envuelve a un proveedor y consume cuota antes de cada llamada, sea cual sea el encargo."""

    def __init__(self, interno: Pronosticador, cuota: Cuota, clave: str | None = None) -> None:
        self.interno = interno
        self.cuota = cuota
        # Contador de la cuota: varios modelos con la misma clave de API comparten uno.
        self.clave = clave

    @property
    def nombre(self) -> str:
        return getattr(self.interno, "nombre", type(self.interno).__name__)

    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo:
        self.cuota.reservar(self.clave or self.nombre)
        return await medir_llamada(self.nombre, lambda: self.interno.proponer(solicitud, evidencia, correcciones))

    async def generar(self, sistema: str, texto: str, formato: type[M]) -> Generacion[M]:
        self.cuota.reservar(self.clave or self.nombre)
        return await medir_llamada(self.nombre, lambda: self.interno.generar(sistema, texto, formato))

    async def cerrar(self) -> None:
        cerrar = getattr(self.interno, "cerrar", None)
        if cerrar is not None:
            await cerrar()
