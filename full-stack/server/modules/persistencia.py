"""Conexiones transaccionales para el estado local o compartido."""

import os
import sqlite3
from contextlib import closing, contextmanager
from re import fullmatch


class ErrorPostgreSQL(RuntimeError):
    """Error de almacenamiento apto para registros sin credenciales."""


ERRORES_PERSISTENCIA = (sqlite3.Error, ErrorPostgreSQL)


def _categoria_conexion(error):
    mensaje = str(error).lower()
    categorias = (
        ("URI inválida", ("invalid connection option", "invalid uri", 'missing "="', "percent-encoded")),
        ("DNS", ("could not translate host", "name or service not known", "getaddrinfo")),
        ("channel binding", ("channel binding", "invalid channel_binding", "connection is insecure")),
        ("TLS o certificados", ("certificate", "ssl error", "tls error", "sslrootcert")),
        ("autenticación", ("password authentication failed", "no password supplied", "role does not exist")),
        ("tiempo de conexión agotado", ("timeout", "timed out")),
        ("conectividad", ("connection refused", "network is unreachable", "no route to host")),
    )
    for categoria, indicios in categorias:
        if any(indicio in mensaje for indicio in indicios):
            return categoria
    return "sin categoría"


class ConexionPostgreSQL:
    def __init__(self, conexion):
        self.conexion = conexion

    def execute(self, sql, parametros=()):
        return self.conexion.execute(sql.replace("?", "%s"), parametros)


class Persistencia:
    def __init__(self, archivo):
        self.archivo = archivo
        self.url = os.getenv("DATABASE_URL")

    @contextmanager
    def conectar(self, *, inicializar=False, cuota=False):
        if not self.url:
            if inicializar:
                self.archivo.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.archivo, timeout=10)) as db, db:
                if cuota:
                    db.execute("BEGIN IMMEDIATE")
                yield db
            return

        import psycopg

        fase = "URI"
        try:
            if not self.url.strip():
                raise psycopg.ProgrammingError("invalid URI")
            psycopg.conninfo.conninfo_to_dict(self.url.strip())
            fase = "conexión"
            with psycopg.connect(
                self.url.strip(), connect_timeout=15, sslmode="verify-full", sslrootcert="system",
            ) as conexion:
                fase = "configuración de transacción"
                db = ConexionPostgreSQL(conexion)
                db.execute("SET LOCAL statement_timeout = 5000")
                db.execute("SET LOCAL lock_timeout = 5000")
                if inicializar:
                    fase = "bloqueo de inicialización"
                    db.execute("SELECT pg_advisory_xact_lock(56541967812073551)")
                if cuota:
                    fase = "bloqueo de cuota"
                    db.execute("LOCK TABLE llamadas IN SHARE ROW EXCLUSIVE MODE")
                fase = "inicialización de tablas" if inicializar else "operación"
                yield db
                fase = "cierre de transacción"
        except psycopg.Error as error:
            estado = error.sqlstate if fullmatch(r"[0-9A-Z]{5}", error.sqlstate or "") else "no disponible"
            categoria = _categoria_conexion(error) if fase in {"URI", "conexión"} else "SQL"
            raise ErrorPostgreSQL(
                f"Falló una operación de persistencia en PostgreSQL. Fase: {fase}; "
                f"categoría: {categoria}; SQLSTATE: {estado}; "
                f"psycopg: {psycopg.__version__}; libpq: {psycopg.pq.version()} ({psycopg.pq.__impl__})."
            ) from None
