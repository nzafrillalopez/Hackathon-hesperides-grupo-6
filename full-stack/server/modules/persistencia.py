"""Conexiones transaccionales para el estado local o compartido."""

import os
import sqlite3
from contextlib import closing, contextmanager


class ErrorPostgreSQL(RuntimeError):
    """Error de almacenamiento apto para registros sin credenciales."""


ERRORES_PERSISTENCIA = (sqlite3.Error, ErrorPostgreSQL)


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

        try:
            with psycopg.connect(
                self.url, connect_timeout=5, sslmode="verify-full", sslrootcert="system",
            ) as conexion:
                db = ConexionPostgreSQL(conexion)
                db.execute("SET LOCAL statement_timeout = 5000")
                db.execute("SET LOCAL lock_timeout = 5000")
                if inicializar:
                    db.execute("SELECT pg_advisory_xact_lock(56541967812073551)")
                if cuota:
                    db.execute("LOCK TABLE llamadas IN SHARE ROW EXCLUSIVE MODE")
                yield db
        except psycopg.Error:
            raise ErrorPostgreSQL("Falló una operación de persistencia en PostgreSQL.") from None
