import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

import httpx

from modules.persistencia import ERRORES_PERSISTENCIA
from ..application.obtener_evidencia import filtrar_evidencia
from ..domain.evidencia import ConsultaEvidencia, FuenteNoDisponible, HORA_FED, ResultadoEvidencia
from ..domain.mercado import PREFIJO_POLYMARKET, DireccionMercado, EscenarioMercado, ExpectativaMercado
from .paginas import Paginas


GAMMA = "https://gamma-api.polymarket.com"
HISTORICO = "https://clob.polymarket.com/batch-prices-history"
VENTANA = timedelta(hours=1)
VIGENCIA = timedelta(minutes=2)
MESES = (
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
)
FECHA_EN_REGLA = re.compile(
    r"scheduled for ([A-Za-z]+) (\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?,? (\d{4})", re.I
)
EVENTOS_ARCHIVADOS = {
    date(2025, 1, 29): "fed-interest-rates-january-2025",
    date(2025, 3, 19): "fed-decision-in-march",
    date(2025, 5, 7): "fed-decision-in-may-2025",
    date(2025, 6, 18): "fed-decision-in-june",
    date(2025, 7, 30): "fed-decision-in-july",
    date(2025, 9, 17): "fed-decision-in-september",
    date(2025, 10, 29): "fed-decision-in-october",
    date(2025, 12, 10): "fed-decision-in-december",
    date(2026, 1, 28): "fed-decision-in-january",
}


def solicitar_json(url: str, cuerpo: dict | None = None) -> dict:
    try:
        respuesta = httpx.request("GET" if cuerpo is None else "POST", url, json=cuerpo, timeout=2.5)
        respuesta.raise_for_status()
        datos = respuesta.json()
    except httpx.HTTPStatusError as error:
        raise FuenteNoDisponible(f"Polymarket devolvió HTTP {error.response.status_code}.") from error
    except (httpx.RequestError, ValueError) as error:
        raise FuenteNoDisponible("Polymarket no devolvió datos legibles.") from error
    if not isinstance(datos, dict):
        raise FuenteNoDisponible("Polymarket devolvió un formato inesperado.")
    return datos


def _fecha_de_reunion(descripcion: str) -> date | None:
    regla = FECHA_EN_REGLA.search(descripcion)
    if regla is None:
        return None
    mes, primer_dia, ultimo_dia, anio = regla.groups()
    return date(int(anio), MESES.index(mes.capitalize()) + 1, int(ultimo_dia or primer_dia))


def _direccion(contrato: str) -> DireccionMercado:
    etiqueta = contrato.lower()
    if etiqueta == "no change":
        return "mantener"
    coincidencia = re.fullmatch(r"\d+\+? bps (decrease|increase)", etiqueta)
    if coincidencia is None:
        raise FuenteNoDisponible("Polymarket cambió las categorías del contrato.")
    return "bajada" if coincidencia[1] == "decrease" else "subida"


class MercadoPolymarket:
    def __init__(self, paginas: Paginas, solicitar: Callable[..., dict] = solicitar_json) -> None:
        self.paginas = paginas
        self.solicitar = solicitar

    def consultar(self, consulta: ConsultaEvidencia) -> ResultadoEvidencia:
        fecha, corte = consulta.fecha_reunion, consulta.as_of
        if corte > datetime.now(UTC):
            return _resultado(consulta, aviso="El corte está en el futuro.")
        # Los comunicados de las reuniones programadas salen a las 14:00 en Nueva York.
        if corte >= datetime.combine(fecha, time(14), HORA_FED):
            return _resultado(consulta, aviso="Usa un corte anterior al anuncio de la Fed.")

        clave = f"polymarket:fomc:{fecha}"
        clave_corte = f"{clave}:{corte.astimezone(UTC).isoformat()}"
        congelada = self._leer_cache(clave_corte, consulta)
        if congelada is not None:
            return _resultado(consulta, congelada)

        expectativa = self._leer_cache(clave, consulta)
        aviso = None
        if expectativa is None or corte - _primera_observacion(expectativa) > VIGENCIA:
            try:
                expectativa = self._descargar(consulta)
            except FuenteNoDisponible as error:
                if expectativa is None:
                    return _resultado(consulta, aviso=str(error))
                aviso = str(error)
        try:
            # El analista y el auditor pueden consultar el mismo corte en procesos distintos.
            self.paginas.guardar_captura(clave_corte, corte, expectativa.model_dump_json())
            expectativa = self._leer_cache(clave_corte, consulta) or expectativa
            observacion = max(e.observado_en for e in expectativa.escenarios)
            self.paginas.guardar_captura(clave, observacion, expectativa.model_dump_json())
        except ERRORES_PERSISTENCIA:
            aviso = "La lectura de mercado no se pudo guardar en caché."
        return _resultado(consulta, expectativa, aviso=aviso)

    def _leer_cache(self, clave: str, consulta: ConsultaEvidencia) -> ExpectativaMercado | None:
        try:
            captura = self.paginas.ultima_captura(clave, consulta.as_of)
            if captura is None:
                return None
            expectativa = ExpectativaMercado.model_validate_json(captura[1])
            if expectativa.fecha_reunion == consulta.fecha_reunion and all(
                consulta.as_of - VENTANA <= e.observado_en <= consulta.as_of for e in expectativa.escenarios
            ):
                return expectativa
        except (*ERRORES_PERSISTENCIA, ValueError):
            return None
        return None

    def _descargar(self, consulta: ConsultaEvidencia) -> ExpectativaMercado:
        fecha, corte = consulta.fecha_reunion, consulta.as_of
        try:
            slug = EVENTOS_ARCHIVADOS.get(fecha)
            if slug is None:
                serie = self.solicitar(f"{GAMMA}/series/35")
                candidatos = [e["slug"] for e in serie["events"] if _fecha_de_reunion(e["description"]) == fecha]
                if len(candidatos) != 1:
                    raise FuenteNoDisponible("No hay un mercado de Polymarket identificado para esa reunión.")
                slug = candidatos[0]
            if not re.fullmatch(r"[a-z0-9-]+", slug):
                raise ValueError("El identificador del evento no es válido.")
            evento = self.solicitar(f"{GAMMA}/events/slug/{slug}")
            if evento["slug"] != slug or (
                fecha not in EVENTOS_ARCHIVADOS and _fecha_de_reunion(evento["description"]) != fecha
            ):
                raise FuenteNoDisponible("Las reglas del contrato no corresponden a la reunión solicitada.")
            contratos = {}
            for mercado in evento["markets"]:
                etiqueta = mercado["groupItemTitle"]
                direccion = _direccion(etiqueta)
                indice = json.loads(mercado["outcomes"]).index("Yes")
                token = json.loads(mercado["clobTokenIds"])[indice]
                if not isinstance(token, str) or not token.isdecimal() or token in contratos:
                    raise ValueError("Identificador de contrato no válido o repetido.")
                contratos[token] = (etiqueta, direccion)
            if not 3 <= len(contratos) <= 20 or len({e[0] for e in contratos.values()}) != len(contratos):
                raise ValueError("Conjunto de contratos inesperado.")

            inicio, fin = int((corte - VENTANA).timestamp()), int(corte.timestamp())
            historico = self.solicitar(HISTORICO, {
                "markets": list(contratos), "start_ts": inicio, "end_ts": fin, "fidelity": 1,
            })["history"]
            puntos = {}
            for token in contratos:
                observaciones = historico.get(token, [])
                punto = max((p for p in observaciones if inicio <= p["t"] <= fin), key=lambda p: p["t"], default=None)
                if punto is None:
                    raise FuenteNoDisponible("El histórico no cubre todos los contratos antes del corte.")
                puntos[token] = punto
            total = sum(p["p"] for p in puntos.values())
            if not 0.9 <= total <= 1.1:
                raise FuenteNoDisponible("Las cotizaciones no forman una distribución coherente.")
            instantes = [p["t"] for p in puntos.values()]
            if max(instantes) - min(instantes) > VIGENCIA.total_seconds():
                raise FuenteNoDisponible("Las cotizaciones de los contratos están demasiado separadas en el tiempo.")
            return ExpectativaMercado(
                source_id=f"{PREFIJO_POLYMARKET}{slug}", url=f"https://polymarket.com/event/{slug}", fecha_reunion=fecha,
                escenarios=[
                    EscenarioMercado(
                        contrato=etiqueta, direccion=direccion, precio=puntos[token]["p"],
                        probabilidad_implicita=puntos[token]["p"] / total,
                        observado_en=datetime.fromtimestamp(puntos[token]["t"], UTC),
                    ) for token, (etiqueta, direccion) in contratos.items()
                ],
            )
        except (KeyError, IndexError, TypeError, ValueError, OverflowError) as error:
            raise FuenteNoDisponible("Polymarket devolvió datos que no se pudieron verificar.") from error


def _primera_observacion(expectativa: ExpectativaMercado) -> datetime:
    return min(e.observado_en for e in expectativa.escenarios)


def _resultado(
    consulta: ConsultaEvidencia, expectativa: ExpectativaMercado | None = None, *, aviso: str | None = None,
) -> ResultadoEvidencia:
    registros = ()
    if expectativa is not None:
        registros = expectativa.registros()
        if aviso is None and consulta.as_of - _primera_observacion(expectativa) > VIGENCIA:
            aviso = "Los últimos precios disponibles tenían más de dos minutos al corte."
    return filtrar_evidencia(consulta, registros, [f"Polymarket: {aviso}"] if aviso is not None else ())
