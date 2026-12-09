import re
from datetime import date, datetime
from typing import Literal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..domain.evidencia import ConsultaEvidencia, DocumentoFed, FuenteNoDisponible, HORA_FED
from .paginas import VIGENCIA_DOCUMENTO, VIGENCIA_INDICE, Paginas

CALENDARIO_FOMC = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
# La Fed escribe «fomcpresconf» hasta 2025 y «fomcpressconf» desde enero de 2026.
RUTA_CONFERENCIA = re.compile(r"/monetarypolicy/fomcpres+conf(\d{8})\.htm", re.I)
RUTAS_DOCUMENTO = {
    "acta": re.compile(r"/monetarypolicy/fomcminutes(\d{8})\.htm", re.I),
    "comunicado": re.compile(r"/newsevents/pressreleases/monetary(\d{8})a\.htm", re.I),
}
PUBLICACION = re.compile(
    r"Released\s+([A-Za-z]+ \d{1,2}, \d{4}) at (\d{1,2}:\d{2})\s*([ap])\.m\.",
    re.I,
)
LIMITE_FRAGMENTO = 3500
TEMAS_ACTA = ("policymakers' discussion", "outlook for monetary policy", "consideration of monetary policy")


def _enlace_oficial(enlace: str, patron: re.Pattern) -> tuple[date, str] | None:
    url = urlsplit(urljoin(CALENDARIO_FOMC, enlace))
    ruta = patron.fullmatch(url.path)
    if url.scheme != "https" or url.netloc != "www.federalreserve.gov" or ruta is None:
        return None
    return datetime.strptime(ruta[1], "%Y%m%d").date(), url._replace(query="", fragment="").geturl()


def _fecha_publicacion(html: str, url_documento: str) -> datetime:
    conferencia = BeautifulSoup(html, "html.parser")
    for parrafo in conferencia.select("#article p"):
        for enlace in parrafo.select("a[href]"):
            if urljoin(CALENDARIO_FOMC, enlace["href"]) != url_documento:
                continue
            marca = PUBLICACION.search(" ".join(parrafo.get_text(" ", strip=True).split()))
            if marca is not None:
                dia, hora, meridiano = marca.groups()
                return datetime.strptime(
                    f"{dia} {hora} {meridiano.upper()}M", "%B %d, %Y %I:%M %p"
                ).replace(tzinfo=HORA_FED)
    raise FuenteNoDisponible("La Fed no muestra una hora de publicación verificable.")


def _fragmento(html: str, tipo: Literal["acta", "comunicado"]) -> tuple[str, str]:
    pagina = BeautifulSoup(html, "html.parser")
    articulo = pagina.select_one("#article")
    if articulo is None:
        raise FuenteNoDisponible("La página de la Fed no contiene el documento esperado.")
    titulo = articulo.select_one("h3")
    parrafos = [
        " ".join(parrafo.stripped_strings)
        for parrafo in articulo.select("p")
        if parrafo.find_parent(class_="heading") is None
    ]
    if tipo == "acta":
        bloques = [
            parrafo
            for parrafo in parrafos
            if any(tema in parrafo.lower() for tema in TEMAS_ACTA)
        ]
    else:
        bloques = parrafos[:6]
    contenido = "\n\n".join(bloque for bloque in bloques if bloque)
    if not contenido:
        raise FuenteNoDisponible("La página de la Fed no contiene un fragmento utilizable.")
    if len(contenido) > LIMITE_FRAGMENTO:
        contenido = contenido[:LIMITE_FRAGMENTO].rsplit(" ", 1)[0] + "…"
    return titulo.get_text(" ", strip=True) if titulo else tipo.title() + " del FOMC", contenido


def documento_fed(
    consulta: ConsultaEvidencia, paginas: Paginas, tipo: Literal["acta", "comunicado"]
) -> DocumentoFed | None:
    calendario = BeautifulSoup(paginas.obtener(CALENDARIO_FOMC, VIGENCIA_INDICE), "html.parser")
    conferencias: dict[date, str] = {}
    documentos: dict[date, str] = {}
    for enlace in calendario.select(".fomc-meeting a[href]"):
        href = enlace["href"]
        conferencia = _enlace_oficial(href, RUTA_CONFERENCIA)
        documento = _enlace_oficial(href, RUTAS_DOCUMENTO[tipo])
        if conferencia is not None:
            conferencias[conferencia[0]] = conferencia[1]
        if documento is not None:
            documentos[documento[0]] = documento[1]
    if not documentos:
        raise FuenteNoDisponible("El calendario oficial de la Fed no devolvió los documentos esperados.")

    corte = consulta.as_of.astimezone(HORA_FED).date()
    for reunion in sorted(documentos, reverse=True):
        if reunion >= consulta.fecha_reunion or reunion > corte:
            continue
        conferencia_url = conferencias.get(reunion)
        if conferencia_url is None:
            # Sin rueda de prensa no es una reunión de decisión (p. ej. el comunicado del
            # marco de política del 22-08-2025): se sigue con el documento anterior.
            continue
        url = documentos[reunion]
        publicado = _fecha_publicacion(paginas.obtener(conferencia_url, VIGENCIA_INDICE), url)
        if publicado > consulta.as_of:
            continue
        titulo, fragmento = _fragmento(paginas.obtener(url, VIGENCIA_DOCUMENTO), tipo)
        return DocumentoFed(
            source_id=f"fed-{tipo}-{reunion.isoformat()}",
            fecha_reunion=reunion,
            fecha_publicacion=publicado,
            url=url,
            titulo=titulo,
            fragmento=fragmento,
            tipo=tipo,
            localizador="Cuerpo del comunicado" if tipo == "comunicado" else "Pasajes de discusión monetaria del acta",
        )
    return None
