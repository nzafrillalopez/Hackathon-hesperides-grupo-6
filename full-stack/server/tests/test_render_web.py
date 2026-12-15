import os
import socket
import subprocess
import sys
import time
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from apps import render_web


def _puerto_libre():
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _arrancar(env):
    web, auditor = _puerto_libre(), _puerto_libre()
    entorno = {
        **os.environ,
        **env,
        "PORT": str(web),
        "GEMINI_API_KEY": "clave-ficticia-sin-llamadas-al-modelo",
        "WEB_LIVE_TOKEN": "token-ficticio-de-integracion",
    }
    # Solo cambia el puerto interno para no interferir con un auditor local.
    codigo = f"from apps import render_web; render_web.PUERTO_AUDITOR = {auditor}; render_web.main()"
    proceso = subprocess.Popen(
        [sys.executable, "-c", codigo], env=entorno, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True,
    )
    return proceso, web, auditor


def test_arranque_render_con_postgresql_y_proxy():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Configura TEST_DATABASE_URL para arrancar el backend con PostgreSQL.")
    env = {clave: "http://127.0.0.1:1" for clave in ("http_proxy", "HTTP_PROXY", "ALL_PROXY")}
    env.update(DATABASE_URL=url, no_proxy="", NO_PROXY="")
    proceso, web, auditor = _arrancar(env)
    abrir = build_opener(ProxyHandler({})).open
    try:
        limite = time.monotonic() + 25
        while time.monotonic() < limite and proceso.poll() is None:
            try:
                with abrir(f"http://127.0.0.1:{web}/api/health", timeout=1) as respuesta:
                    assert b'"vivo_habilitado":true' in respuesta.read()
                break
            except URLError:
                time.sleep(.1)
        else:
            pytest.fail("La API no arrancó con el auditor y PostgreSQL.")
        with abrir(f"http://127.0.0.1:{auditor}/.well-known/agent-card.json", timeout=2) as respuesta:
            assert b"auditar_propuesta" in respuesta.read()
        with pytest.raises(HTTPError, match="401") as error:
            abrir(Request(f"http://127.0.0.1:{web}/api/previsiones", method="POST"), timeout=2)
        error.value.close()
    finally:
        if proceso.poll() is None:
            proceso.terminate()
        salida, _ = proceso.communicate(timeout=20)
        if proceso.returncode not in (0, -15):
            pytest.fail(salida)


def test_render_no_arranca_la_api_si_falla_postgresql():
    proceso, _, _ = _arrancar({"DATABASE_URL": "postgresql://127.0.0.1:1/ausente"})
    try:
        salida, _ = proceso.communicate(timeout=20)
    finally:
        if proceso.poll() is None:
            proceso.kill()
            proceso.communicate()
    assert proceso.returncode != 0
    assert "Fase: conexión" in salida
    assert "El auditor A2A terminó antes de estar listo" in salida


def test_sonda_distingue_auditor_lento_de_auditor_que_termino():
    class AuditorLento:
        def poll(self):
            return None

    with pytest.raises(RuntimeError, match="no estuvo listo.*ConnectionRefusedError"):
        render_web.esperar_auditor(AuditorLento(), "http://127.0.0.1:1", espera=.1)
