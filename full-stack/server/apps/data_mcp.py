import os
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from modules.persistencia import ERRORES_PERSISTENCIA
from modules.data_plane.application.obtener_evidencia import combinar_evidencia, filtrar_evidencia
from modules.data_plane.domain.evidencia import ConsultaEvidencia, ResultadoEvidencia
from modules.data_plane.domain.mercado import PREFIJO_POLYMARKET
from modules.data_plane.domain.sensibilidad import (
    ResultadoSensibilidad,
    calcular_sensibilidad as estimar_sensibilidad,
)
from modules.data_plane.domain.verificacion import (
    AfirmacionCifra,
    ResultadoVerificacion,
    verificar_cifra as contrastar_cifra,
)
from modules.data_plane.infrastructure.evidencia_local import ARCHIVO_DEMO, leer_copia_local
from modules.data_plane.infrastructure.fuentes_fed import consultar_fuentes_fed
from modules.data_plane.infrastructure.paginas import Paginas
from modules.data_plane.infrastructure.polymarket import MercadoPolymarket


ModoConsulta = Literal["local", "hibrido"]


def _ruta_cache() -> Path:
    directorio = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return Path(os.environ.get("DATA_PLANE_CACHE", directorio / "hackathon" / "fuentes.sqlite3"))


def crear_servidor(
    archivo: Path = ARCHIVO_DEMO,
    paginas: Paginas | None = None,
    *,
    mercado: MercadoPolymarket | None = None,
) -> MCPServer:
    fecha_copia, registros = leer_copia_local(archivo)
    servidor = MCPServer("hackathon-evidencia")

    def consultar(consulta: ConsultaEvidencia, modo: ModoConsulta) -> ResultadoEvidencia:
        locales = registros if consulta.fecha_reunion == fecha_copia else ()
        if modo == "local":
            avisos = [] if locales else [f"La copia local solo cubre la reunión del {fecha_copia}."]
            return filtrar_evidencia(consulta, locales, avisos)

        try:
            en_linea = consultar_fuentes_fed(consulta, paginas or Paginas(_ruta_cache()))
        except (OSError, *ERRORES_PERSISTENCIA):
            return filtrar_evidencia(
                consulta, locales, ["No se pudo abrir la caché de fuentes en línea."]
            )
        return combinar_evidencia(consulta, locales, en_linea)

    def consultar_mercado(consulta: ConsultaEvidencia) -> ResultadoEvidencia:
        try:
            proveedor = mercado if mercado is not None else MercadoPolymarket(paginas or Paginas(_ruta_cache()))
            return proveedor.consultar(consulta)
        except (OSError, *ERRORES_PERSISTENCIA):
            return filtrar_evidencia(
                consulta, (), ["Polymarket: no se pudo abrir la caché de mercado."],
            )

    @servidor.tool()
    def obtener_evidencia(
        banco: str, fecha_reunion: date, as_of: datetime, modo: ModoConsulta = "local"
    ) -> ResultadoEvidencia:
        """Consulta datos macro, documentos de la Fed y probabilidades de mercado.

        fecha_reunion es el día de la decisión según la fecha de Nueva York.
        as_of es el corte informativo en ISO 8601 con zona horaria.
        En modo hibrido, la respuesta incluye las probabilidades disponibles al corte.
        """
        consulta = ConsultaEvidencia(banco, fecha_reunion, as_of)
        if modo == "local":
            return consultar(consulta, modo)
        mercado = consultar_mercado(consulta)
        oficial = consultar(consulta, modo)
        return combinar_evidencia(
            consulta, oficial.evidencia, replace(mercado, avisos=[*oficial.avisos, *mercado.avisos]),
        )

    @servidor.tool()
    def verificar_cifra(
        banco: str, fecha_reunion: date, as_of: datetime, afirmacion: AfirmacionCifra,
        modo: ModoConsulta = "local",
    ) -> ResultadoVerificacion:
        """Compara una cifra citada con el registro identificado en la evidencia del corte.

        La afirmación debe indicar la cifra y sus unidades tal como se citaron.
        Devuelve los campos discrepantes, la URL de la fuente y el localizador de la cifra.
        Usa el mismo modo y corte que en obtener_evidencia.
        """
        consulta = ConsultaEvidencia(banco, fecha_reunion, as_of)
        if modo == "hibrido" and afirmacion.source_id.startswith(PREFIJO_POLYMARKET):
            resultado = consultar_mercado(consulta)
        else:
            resultado = consultar(consulta, modo)
        return contrastar_cifra(afirmacion, resultado.evidencia)

    @servidor.tool()
    def calcular_sensibilidad(
        valor_mercado: float, duracion_modificada: float, shock_rendimiento_pb: float
    ) -> ResultadoSensibilidad:
        """Estima el impacto de un pequeño cambio paralelo de los rendimientos.

        Introduce el valor de mercado de la cartera, su duración modificada y el
        cambio de rendimiento en puntos básicos con signo. Devuelve el cambio
        en porcentaje y en la misma moneda que el valor de mercado.
        """
        try:
            return estimar_sensibilidad(valor_mercado, duracion_modificada, shock_rendimiento_pb)
        except ValueError as error:
            raise ToolError(str(error)) from error

    return servidor


def main() -> None:
    crear_servidor().run(transport="stdio")


if __name__ == "__main__":
    main()
