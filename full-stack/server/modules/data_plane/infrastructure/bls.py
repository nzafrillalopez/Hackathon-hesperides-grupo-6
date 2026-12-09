import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..domain.evidencia import ConsultaEvidencia, DatoMacro, FuenteNoDisponible, HORA_FED
from .paginas import VIGENCIA_DOCUMENTO, VIGENCIA_INDICE, Paginas

ARCHIVO_CPI = "https://www.bls.gov/bls/news-release/cpi.htm"
RUTA_BOLETIN = re.compile(r"/news\.release/archives/cpi_(\d{8})\.htm", re.I)
EMBARGO = re.compile(
    r"embargoed until\s+(\d{1,2}:\d{2})\s*([ap])\.m\.\s*\(E(?:[DS])?T\)"
    r"\s+[A-Za-z]+,\s+([A-Za-z]+ \d{1,2}, \d{4})",
    re.I,
)
PERIODO = re.compile(r"\bCONSUMER PRICE INDEX\s*[-–—]\s*([A-Za-z]+ \d{4})\b", re.I)
FILA_SUBYACENTE = "all items less food and energy"
IPC_SUBYACENTE = "IPC subyacente de EE. UU."
REEDICION = re.compile(r"\b(?:this|the) (?:news )?release (?:was|has been) (?:reissued|corrected)\b", re.I)


def _texto(elemento) -> str:
    return " ".join(elemento.get_text(" ", strip=True).split())


def _variacion_mensual(pagina: BeautifulSoup, periodo: datetime) -> float | None:
    columna_mes = re.compile(
        rf"^(?:{periodo:%b}|{periodo:%B})\.?\s+{periodo:%Y}$", re.I
    )
    for tabla in pagina.find_all("table"):
        if "seasonally adjusted changes from preceding month" not in _texto(tabla).lower():
            continue
        filas = tabla.find_all("tr")
        for fila in filas:
            celdas = [_texto(celda) for celda in fila.find_all(["th", "td"], recursive=False)]
            if not celdas:
                continue
            meses = [celda for celda in celdas if re.fullmatch(r"[A-Za-z]+\.? \d{4}", celda)]
            if meses and columna_mes.fullmatch(meses[-1]):
                ultima_columna_mensual = len(meses)
                break
        else:
            continue
        for fila in filas:
            celdas = [_texto(celda) for celda in fila.find_all(["th", "td"], recursive=False)]
            if len(celdas) <= ultima_columna_mensual or celdas[0].lower() != FILA_SUBYACENTE:
                continue
            valor = celdas[ultima_columna_mensual].replace("−", "-")
            if valor in {"-", "–", "—"}:
                return None
            if re.fullmatch(r"-?\d+(?:\.\d+)?", valor):
                return float(valor)
    raise FuenteNoDisponible("El boletín del BLS no contiene una cifra mensual verificable.")


def _leer_boletin(html: str, url: str, consulta: ConsultaEvidencia) -> DatoMacro | None:
    pagina = BeautifulSoup(html, "html.parser")
    texto = _texto(pagina)
    if REEDICION.search(texto):
        raise FuenteNoDisponible("El boletín reeditado no identifica la hora de esta versión.")
    fecha = EMBARGO.search(texto)
    mes = PERIODO.search(texto)
    if fecha is None or mes is None:
        raise FuenteNoDisponible("El boletín del BLS no identifica el periodo o la hora de publicación.")

    hora, meridiano, dia = fecha.groups()
    publicado = datetime.strptime(
        f"{dia} {hora} {meridiano.upper()}M", "%B %d, %Y %I:%M %p"
    ).replace(tzinfo=HORA_FED)
    if publicado > consulta.as_of:
        return None
    periodo = datetime.strptime(mes[1], "%B %Y")
    valor = _variacion_mensual(pagina, periodo)
    if valor is None:
        return None
    return DatoMacro(
        source_id=f"bls-cpi-subyacente-{periodo:%Y-%m}-mensual-{publicado:%Y%m%d}",
        indicador=IPC_SUBYACENTE,
        periodo=f"{periodo:%Y-%m}",
        unidad="%",
        valor=valor,
        fecha_publicacion=publicado,
        url=url,
        localizador="Tabla A, fila All items less food and energy, variación mensual.",
        base_comparacion="mensual",
        desestacionalizado=True,
        fecha_version=publicado.date(),
    )


def ipc_subyacente(consulta: ConsultaEvidencia, paginas: Paginas) -> DatoMacro | None:
    archivo = BeautifulSoup(paginas.obtener(ARCHIVO_CPI, VIGENCIA_INDICE), "html.parser")
    corte = consulta.as_of.astimezone(HORA_FED).date()
    boletines = {}
    for enlace in archivo.select("a[href]"):
        url = urlsplit(urljoin(ARCHIVO_CPI, enlace["href"]))
        ruta = RUTA_BOLETIN.fullmatch(url.path)
        if url.scheme == "https" and url.netloc == "www.bls.gov" and ruta:
            fecha_archivo = datetime.strptime(ruta[1], "%m%d%Y").date()
            boletines[fecha_archivo] = url._replace(query="", fragment="").geturl()
    if not boletines:
        raise FuenteNoDisponible("El archivo oficial del BLS no devolvió enlaces a boletines del IPC.")

    for fecha_archivo in sorted(boletines, reverse=True):
        if fecha_archivo <= corte:
            url = boletines[fecha_archivo]
            dato = _leer_boletin(paginas.obtener(url, VIGENCIA_DOCUMENTO), url, consulta)
            if dato is not None:
                return dato
    return None
