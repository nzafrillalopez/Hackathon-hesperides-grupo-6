from datetime import date, datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from modules.data_plane.application.obtener_evidencia import filtrar_evidencia
from modules.data_plane.domain.evidencia import ConsultaEvidencia, ResultadoEvidencia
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


def crear_servidor(archivo: Path = ARCHIVO_DEMO) -> MCPServer:
    fecha_copia, registros = leer_copia_local(archivo)
    servidor = MCPServer("hackathon-evidencia")

    def consultar(consulta: ConsultaEvidencia) -> ResultadoEvidencia:
        if consulta.fecha_reunion != fecha_copia:
            return filtrar_evidencia(
                consulta, (), [f"La copia local solo cubre la reunión del {fecha_copia}."]
            )
        return filtrar_evidencia(consulta, registros)

    @servidor.tool()
    def obtener_evidencia(
        banco: str, fecha_reunion: date, as_of: datetime
    ) -> ResultadoEvidencia:
        """Consulta la copia local de datos macro y documentos oficiales de la Fed.

        fecha_reunion es el día de la decisión según la fecha de Nueva York.
        as_of es el corte informativo en ISO 8601 con zona horaria.
        """
        return consultar(ConsultaEvidencia(banco, fecha_reunion, as_of))

    @servidor.tool()
    def verificar_cifra(
        banco: str, fecha_reunion: date, as_of: datetime, afirmacion: AfirmacionCifra
    ) -> ResultadoVerificacion:
        """Compara una cifra citada con el registro identificado en la evidencia del corte.

        La afirmación debe indicar la cifra y sus unidades tal como se citaron.
        Devuelve los campos discrepantes, la URL oficial y el localizador de la cifra.
        """
        resultado = consultar(ConsultaEvidencia(banco, fecha_reunion, as_of))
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
