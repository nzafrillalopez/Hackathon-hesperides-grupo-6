"""Entrada Docker para alojar la API y un auditor privado en la misma instancia."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from re import sub
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

HOST_AUDITOR = "127.0.0.1"
PUERTO_AUDITOR = 8001
ESPERA_AUDITOR_S = 60


def directorio_persistente():
    ruta = Path(os.environ.get("MESA_DATA_DIR", "/var/lib/hesperides")).resolve()
    montajes = Path("/proc/self/mountinfo")
    entradas = montajes.read_text().splitlines() if montajes.is_file() else []
    persistente = False
    for linea in entradas:
        atributos, _, fs = linea.partition(" - ")
        campos = atributos.split()
        if len(campos) > 4 and fs:
            punto = sub(r"\\([0-7]{3})", lambda x: chr(int(x[1], 8)), campos[4])
            if punto == str(ruta) and fs.split()[0] not in {"overlay", "tmpfs", "ramfs"}:
                persistente = True
                break
    if ruta == Path("/") or not persistente or not ruta.is_dir() or not os.access(ruta, os.W_OK):
        raise SystemExit("El modo en vivo necesita un disco montado y escribible en MESA_DATA_DIR.")
    return ruta


def esperar_auditor(proceso, url, espera=ESPERA_AUDITOR_S):
    abrir = build_opener(ProxyHandler({})).open
    limite = time.monotonic() + espera
    ultimo = "sin respuesta"
    while (restante := limite - time.monotonic()) > 0:
        codigo = proceso.poll()
        if codigo is not None:
            raise RuntimeError(
                f"El auditor A2A terminó antes de estar listo (código {codigo}). "
                "Revisa los registros del subproceso auditor."
            )
        try:
            with abrir(f"{url}/.well-known/agent-card.json", timeout=min(1, restante)) as respuesta:
                if respuesta.status == 200 and proceso.poll() is None:
                    return
                ultimo = f"HTTP {respuesta.status}"
        except HTTPError as error:
            ultimo = f"HTTP {error.code}"
            error.close()
        except (URLError, TimeoutError) as error:
            ultimo = type(getattr(error, "reason", error)).__name__
        time.sleep(min(.25, max(0, limite - time.monotonic())))
    raise RuntimeError(f"El auditor A2A no estuvo listo en {espera}s (última sonda: {ultimo}).")


def main():
    url_auditor = f"http://{HOST_AUDITOR}:{PUERTO_AUDITOR}"
    entorno = dict(os.environ, AUDITOR_URL=url_auditor)
    puerto = int(entorno.get("PORT", "8000"))
    web = [
        sys.executable, "-m", "uvicorn", "apps.api:app_desde_entorno",
        "--factory", "--host", "0.0.0.0", "--port", str(puerto), "--workers", "1",
        "--timeout-graceful-shutdown", "10",
    ]
    if not entorno.get("WEB_LIVE_TOKEN"):
        os.execve(sys.executable, web, entorno)
    if puerto == PUERTO_AUDITOR:
        raise SystemExit("PORT debe ser distinto del puerto interno del auditor A2A.")
    if not entorno.get("GEMINI_API_KEY"):
        raise SystemExit("Configura GEMINI_API_KEY antes de habilitar el modo en vivo.")

    if not entorno.get("DATABASE_URL"):
        estado = directorio_persistente()
        entorno.update(
            CUOTA_LLM=str(estado / "cuota.sqlite3"),
            DATA_PLANE_CACHE=str(estado / "fuentes.sqlite3"),
        )
    entorno.update(GROQ_API_KEY="", ANTHROPIC_API_KEY="")
    procesos = []

    def terminar(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminar)
    try:
        auditor = subprocess.Popen(
            [sys.executable, "-m", "apps.auditor", "--host", HOST_AUDITOR,
             "--puerto", str(PUERTO_AUDITOR)], env=entorno,
        )
        procesos.append(auditor)
        esperar_auditor(auditor, url_auditor)
        procesos.append(subprocess.Popen(web, env=entorno))
        while all(proceso.poll() is None for proceso in procesos):
            time.sleep(.5)
        raise SystemExit("Un servicio de Mesa de Tipos terminó inesperadamente.")
    except KeyboardInterrupt:
        pass
    finally:
        for proceso in procesos:
            if proceso.poll() is None:
                proceso.terminate()
        for proceso in procesos:
            try:
                proceso.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proceso.kill()
                proceso.wait()


if __name__ == "__main__":
    main()
