import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from subprocess import run
import sys
from uuid import uuid4

import pytest

from apps.api.ejecuciones import SolicitudesRecientes
from modules.data_plane.infrastructure.paginas import Paginas
from modules.engine.application.analista import ProveedorNoDisponible
from modules.engine.infrastructure.cuota import Cuota
from modules.persistencia import ERRORES_PERSISTENCIA, Persistencia
from tests.test_robustez_web import verificar_reutilizacion_auditada


@pytest.fixture
def postgresql(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Configura TEST_DATABASE_URL para probar con PostgreSQL.")

    import psycopg

    esquema = f"mesa_test_{uuid4().hex}"
    with psycopg.connect(url, sslmode="verify-full", sslrootcert="system") as conexion:
        conexion.execute(f"CREATE SCHEMA {esquema}")

    # Cada prueba usa un esquema aislado y nunca toca las tablas de producción.
    from psycopg.conninfo import make_conninfo

    monkeypatch.setenv("DATABASE_URL", make_conninfo(url))
    monkeypatch.setenv("PGOPTIONS", f"-c search_path={esquema}")
    try:
        yield
    finally:
        with psycopg.connect(url, sslmode="verify-full", sslrootcert="system") as conexion:
            conexion.execute(f"DROP SCHEMA {esquema} CASCADE")


def test_postgresql_cuota_idempotencia_y_capturas(postgresql, tmp_path):
    archivo = tmp_path / "sin-sqlite.db"
    cuota = Cuota(archivo, 3, 6)
    solicitudes = SolicitudesRecientes(archivo)

    def reservar(_):
        try:
            cuota.reservar("gemini")
        except ProveedorNoDisponible:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as paralelo:
        assert sum(paralelo.map(reservar, range(12))) == 3
        assert sum(paralelo.map(lambda _: solicitudes.reservar("mismo"), range(12))) == 1

    # Un proceso nuevo ve las reservas y la idempotencia del anterior.
    run(
        [sys.executable, "-c",
         "from pathlib import Path; from apps.api.ejecuciones import SolicitudesRecientes; "
         "from modules.engine.infrastructure.cuota import Cuota; "
         "ruta = Path('no_se_crea.db'); assert Cuota(ruta, 3, 6).usadas('gemini') == (3, 3); "
         "assert not SolicitudesRecientes(ruta).reservar('mismo')"],
        check=True,
    )
    ahora = datetime.now(UTC)
    anterior, posterior = ahora - timedelta(seconds=1), ahora + timedelta(seconds=1)
    paginas = Paginas(archivo, lambda _: "contenido")
    assert paginas.obtener("fuente", timedelta(minutes=1)) == "contenido"
    paginas.guardar_captura("mercado", anterior, "anterior")
    paginas.guardar_captura("mercado", posterior, "posterior")
    reabierta = Paginas(archivo, lambda _: pytest.fail("No se esperaba una descarga"))
    assert reabierta.obtener("fuente", timedelta(minutes=1)) == "contenido"
    assert reabierta.ultima_captura("mercado", ahora) == (anterior, "anterior")
    assert not archivo.exists()


def test_postgresql_reutiliza_prevision_auditada(postgresql, tmp_path):
    verificar_reutilizacion_auditada(tmp_path)


def test_postgresql_falla_sin_recurrir_a_sqlite(tmp_path, monkeypatch):
    pytest.importorskip("psycopg")
    archivo = tmp_path / "sin-sqlite.db"
    monkeypatch.setenv("DATABASE_URL", "postgresql://127.0.0.1:1/inexistente")
    with pytest.raises(ERRORES_PERSISTENCIA, match="Falló una operación de persistencia"):
        with Persistencia(archivo).conectar(inicializar=True):
            pytest.fail("No se esperaba una conexión")
    assert not archivo.exists()


def test_diagnostico_tls_no_expone_la_uri(monkeypatch, tmp_path):
    psycopg = pytest.importorskip("psycopg")
    uri = "postgresql://rol:secreto@db.example/db?sslmode=require&channel_binding=require"

    def fallo(conexion, **opciones):
        assert conexion == uri
        assert opciones["sslmode"] == "verify-full"
        assert opciones["sslrootcert"] == "system"
        raise psycopg.OperationalError(f"SSL error: certificate verify failed ({uri})")

    monkeypatch.setenv("DATABASE_URL", uri)
    monkeypatch.setattr(psycopg, "connect", fallo)
    with pytest.raises(ERRORES_PERSISTENCIA, match="conexión; categoría: TLS o certificados") as error:
        with Persistencia(tmp_path / "estado.db").conectar():
            pytest.fail("No se esperaba una conexión")
    assert "secreto" not in str(error.value)
    assert "db.example" not in str(error.value)
    assert error.value.__suppress_context__


def test_diagnostico_sql_distingue_permisos_de_inicializacion(monkeypatch, tmp_path):
    from contextlib import contextmanager

    psycopg = pytest.importorskip("psycopg")

    @contextmanager
    def conexion(*args, **kwargs):
        class Conexion:
            def execute(self, sql, parametros):
                if sql.startswith("CREATE TABLE"):
                    raise psycopg.errors.InsufficientPrivilege("Secreto del servidor")

        yield Conexion()

    monkeypatch.setenv("DATABASE_URL", "postgresql://db.example/db")
    monkeypatch.setattr(psycopg, "connect", conexion)
    with pytest.raises(ERRORES_PERSISTENCIA, match="inicialización de tablas; categoría: SQL; SQLSTATE: 42501"):
        SolicitudesRecientes(tmp_path / "estado.db")
