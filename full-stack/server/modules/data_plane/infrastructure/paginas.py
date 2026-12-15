import gzip
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from modules.persistencia import Persistencia

from ..domain.evidencia import FuenteNoDisponible

VIGENCIA_INDICE = timedelta(minutes=2)
VIGENCIA_DOCUMENTO = timedelta(hours=24)
LIMITE_RESPUESTA = 4 * 1024 * 1024


def descargar_texto(url: str) -> str:
    solicitud = Request(
        url,
        headers={"User-Agent": "HackathonEvidence/1.0"},
    )
    try:
        with urlopen(solicitud, timeout=10) as respuesta:
            if respuesta.headers.get("Content-Encoding") == "gzip":
                with gzip.GzipFile(fileobj=respuesta) as contenido:
                    datos = contenido.read(LIMITE_RESPUESTA + 1)
            else:
                datos = respuesta.read(LIMITE_RESPUESTA + 1)
            if len(datos) > LIMITE_RESPUESTA:
                raise FuenteNoDisponible("La página oficial supera el tamaño admitido.")
            return datos.decode(respuesta.headers.get_content_charset() or "utf-8")
    except HTTPError as error:
        raise FuenteNoDisponible(f"La fuente oficial devolvió HTTP {error.code}.") from error
    except (OSError, HTTPException, EOFError, UnicodeError) as error:
        raise FuenteNoDisponible("No se pudo leer la página oficial.") from error


class Paginas:
    """Caché HTTP e historial de capturas; el dominio decide qué evidencia es elegible."""

    def __init__(
        self, archivo: Path, descargar: Callable[[str], str] = descargar_texto
    ) -> None:
        self.archivo = archivo
        self.persistencia = Persistencia(archivo)
        self.descargar = descargar
        with self.persistencia.conectar(inicializar=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS paginas "
                "(url TEXT PRIMARY KEY, contenido TEXT NOT NULL, descargado DOUBLE PRECISION NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS capturas "
                "(url TEXT NOT NULL, capturada DOUBLE PRECISION NOT NULL, contenido TEXT NOT NULL, "
                "PRIMARY KEY (url, capturada))"
            )

    def ultima_captura(self, url: str, hasta: datetime) -> tuple[datetime, str] | None:
        if self.persistencia.url:
            with self.persistencia.conectar() as db:
                fila = self._captura_hasta(db, url, hasta)
        else:
            fila = self._captura_sqlite(url, hasta)
        if fila is None:
            return None
        return datetime.fromtimestamp(fila[0], UTC), fila[1]

    def _captura_sqlite(self, url, hasta):
        if not self.archivo.is_file():
            return None
        ruta = f"{self.archivo.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(ruta, uri=True)) as db:
            tabla = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'capturas'"
            ).fetchone()
            if tabla is None:
                return None
            return self._captura_hasta(db, url, hasta)

    @staticmethod
    def _captura_hasta(db, url, hasta):
        return db.execute(
            "SELECT capturada, contenido FROM capturas "
            "WHERE url = ? AND capturada <= ? ORDER BY capturada DESC LIMIT 1",
            (url, hasta.timestamp()),
        ).fetchone()

    def guardar_captura(self, url: str, capturada: datetime, contenido: str) -> None:
        with self.persistencia.conectar() as db:
            db.execute(
                "INSERT INTO capturas VALUES (?, ?, ?) ON CONFLICT (url, capturada) DO NOTHING",
                (url, capturada.timestamp(), contenido),
            )

    def obtener(self, url: str, vigencia: timedelta) -> str:
        with self.persistencia.conectar() as db:
            pagina = db.execute(
                "SELECT contenido, descargado FROM paginas WHERE url = ?", (url,)
            ).fetchone()
        inicio = time.time()
        if pagina is not None and inicio - pagina[1] < vigencia.total_seconds():
            return pagina[0]

        contenido = self.descargar(url)
        with self.persistencia.conectar() as db:
            db.execute(
                "INSERT INTO paginas VALUES (?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET "
                "contenido = excluded.contenido, descargado = excluded.descargado "
                "WHERE excluded.descargado >= paginas.descargado",
                (url, contenido, inicio),
            )
        return contenido
