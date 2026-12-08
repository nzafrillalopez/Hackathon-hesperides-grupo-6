import json
from datetime import date, datetime
from pathlib import Path

from ..domain.evidencia import DatoMacro, DocumentoFed

ARCHIVO_DEMO = Path(__file__).with_name("data") / "fed_2026-12-09.json"


def _leer_registro(registro: dict) -> DatoMacro | DocumentoFed:
    publicado = datetime.fromisoformat(registro["fecha_publicacion"].replace("Z", "+00:00"))
    if publicado.utcoffset() is None:
        raise ValueError(f"La publicación de {registro['source_id']} requiere zona horaria.")
    tipo = registro["tipo"]

    if tipo == "cifra":
        return DatoMacro(
            source_id=registro["source_id"],
            indicador=registro["indicador"],
            periodo=registro["periodo"],
            unidad=registro["unidad"],
            valor=registro["valor"],
            fecha_publicacion=publicado,
            url=registro["url"],
            localizador=registro["localizador"],
            base_comparacion=registro["base_comparacion"],
            desestacionalizado=registro["desestacionalizado"],
        )

    if tipo not in {"acta", "comunicado"}:
        raise ValueError(f"Tipo de evidencia local desconocido: {tipo}.")
    return DocumentoFed(
        source_id=registro["source_id"],
        fecha_reunion=date.fromisoformat(registro["reunion_fin"]),
        fecha_publicacion=publicado,
        url=registro["url"],
        titulo=f"{tipo.capitalize()} del FOMC",
        fragmento=registro["fragmento"],
        tipo=tipo,
        localizador=registro["localizador"],
        reunion_inicio=date.fromisoformat(registro["reunion_inicio"]),
    )


def leer_copia_local(archivo: Path) -> tuple[date, list[DatoMacro | DocumentoFed]]:
    copia = json.loads(archivo.read_text(encoding="utf-8"))
    if copia["banco"] != "Fed":
        raise ValueError(f"La copia local {archivo} debe corresponder a la Fed.")
    registros = [_leer_registro(registro) for registro in copia["evidencias"]]
    return date.fromisoformat(copia["fecha_reunion"]), registros
