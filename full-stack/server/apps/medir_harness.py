"""Comparación pareada, sin red, con las distribuciones de las reuniones archivadas."""

import asyncio
import json
from datetime import datetime, timedelta
from time import perf_counter
from unittest.mock import patch

from apps.api import FULL_STACK, INFORME, EvidenciaParaWeb, leer_json
from modules.data_plane.domain.evidencia import DatoMacro, DocumentoFed, ResultadoEvidencia
from modules.data_plane.domain.sensibilidad import calcular_sensibilidad
from modules.data_plane.domain.verificacion import verificar_cifra
from modules.engine.application.analista import Analista, Generacion, RespuestaModelo
from modules.engine.application.auditor import Auditor
from modules.engine.application.coordinador import Coordinador
from modules.engine.domain.dictamen import RevisionRazonamiento
from modules.engine.domain.prevision import BorradorPropuesta, SolicitudPrevision, es_extremo
from modules.engine.infrastructure.herramientas_mcp import HerramientasMCP


class FuentesGuionadas:
    def __init__(self, solicitud):
        publicado = solicitud.as_of - timedelta(minutes=1)
        self.cifra = DatoMacro(
            source_id="macro-ensayo", indicador="Indicador de ensayo", periodo="ensayo",
            unidad="%", valor=1, fecha_publicacion=publicado, url="https://example.invalid/macro",
            localizador="Ensayo", base_comparacion="mensual", desestacionalizado=False,
        )
        acta = DocumentoFed("acta-ensayo", solicitud.fecha_reunion - timedelta(days=30), publicado,
                            "https://example.invalid/acta", "Acta de ensayo", "Documento de ensayo", "acta")
        self.evidencia = ResultadoEvidencia(
            "Fed", solicitud.fecha_reunion, solicitud.as_of, [self.cifra, acta], [],
        )
        self.consultas = 0

    async def obtener_evidencia(self, _):
        self.consultas += 1
        return self.evidencia

    async def calcular_sensibilidad(self, cartera, cambio):
        return calcular_sensibilidad(cartera.valor_mercado, cartera.duracion_modificada, cambio)

    async def verificar_cifra(self, _, afirmacion):
        return verificar_cifra(afirmacion, self.evidencia.evidencia)


class ModeloGuionado:
    def __init__(self, distribucion, dato):
        self.distribucion = distribucion
        self.dato = dato
        self.propuestas = 0
        self.revisiones = 0

    async def proponer(self, solicitud, evidencia, correcciones):
        self.propuestas += 1
        referencias = [registro.source_id for registro in evidencia.evidencia]
        cita = {nombre: getattr(self.dato, nombre) for nombre in (
            "source_id", "indicador", "periodo", "unidad", "base_comparacion", "desestacionalizado",
        )}
        propuesta = BorradorPropuesta(
            escenarios=[{"cambio_pb": cambio, "probabilidad": prob} for cambio, prob in self.distribucion.items()],
            referencias=referencias, cifras_citadas=[dict(cita, valor=1 if correcciones else 2)],
            justificacion_extrema=referencias if any(es_extremo(c) and p for c, p in self.distribucion.items()) else [],
            razonamiento="Propuesta guionada para medir el circuito de corrección.",
        )
        return RespuestaModelo(propuesta, "guionado")

    async def generar(self, *_):
        self.revisiones += 1
        return Generacion(RevisionRazonamiento(observaciones=[]), "guionado")


async def correr(fila, optimizado):
    solicitud = SolicitudPrevision(
        run_id=f"bench-{fila['reunion']}", banco="Fed",
        fecha_reunion=fila["reunion"], as_of=datetime.fromisoformat(fila["as_of"]),
        cartera={"valor_mercado": 10_000_000, "duracion_modificada": 6.5},
    )
    primaria, independiente = FuentesGuionadas(solicitud), FuentesGuionadas(solicitud)
    modelo = ModeloGuionado({int(c): p for c, p in fila["distribucion"].items()}, primaria.cifra)
    auditor = Auditor(independiente, modelo, mensaje_revision=lambda *_: "",
                      omitir_revision_si_rechazado=optimizado)
    inicio = perf_counter()
    with (
        patch.object(HerramientasMCP, "obtener_evidencia", side_effect=primaria.obtener_evidencia),
        patch.object(HerramientasMCP, "calcular_sensibilidad", side_effect=primaria.calcular_sensibilidad),
    ):
        fuente = EvidenciaParaWeb() if optimizado else primaria
        resultado = await Coordinador(Analista(fuente, modelo), auditor).ejecutar(solicitud)
    return resultado, {
        "consultas_analista": primaria.consultas,
        "consultas_auditor": independiente.consultas,
        "propuestas": modelo.propuestas,
        "revisiones": modelo.revisiones,
        "ms_locales": (perf_counter() - inicio) * 1000,
    }


async def main():
    filas = leer_json(FULL_STACK / "evals" / "resultados" / f"{INFORME}.json")["reuniones"]
    totales = {"base": {}, "optimizado": {}}
    for fila in filas:
        base, a = await correr(fila, False)
        optimizado, b = await correr(fila, True)
        assert base.estado == optimizado.estado != "rechazado" and base.rondas == optimizado.rondas == 2
        assert base.propuesta == optimizado.propuesta
        for nombre, datos in (("base", a), ("optimizado", b)):
            for clave, valor in datos.items():
                totales[nombre][clave] = totales[nombre].get(clave, 0) + valor
    print(json.dumps({"casos": len(filas), "replay": "rechazo inicial guionado por caso",
                      "totales": totales}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
