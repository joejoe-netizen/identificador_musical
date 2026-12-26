#!/usr/bin/env python3
"""
Interfaz de consola del identificador musical.

Expone la misma funcionalidad que la ventana grafica y esta pensada para
encadenarse con otras herramientas.

Uso:
    uv run cli.py URL --ventana 10 --paso 5 --desde 0 --hasta 60 --json

Codigos de salida:
    0  se identifico al menos una pista
    1  no hubo coincidencias o se produjo un error previsto
    2  la ejecucion se interrumpio
    3  error inesperado, con traza en el registro
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path

from nucleo import config
from nucleo.config import Ajustes
from nucleo.flujo import MENSAJE_SIN_COINCIDENCIAS, Peticion, ejecutar
from nucleo.modelos import (
    Cancelado,
    ErrorEsperado,
    Resultado,
    formatear_duracion,
)
from nucleo.yt_cookies import NAVEGADORES

log = logging.getLogger("cli")

SALIDA_OK = 0
SALIDA_ERROR = 1
SALIDA_CANCELADO = 2
SALIDA_INESPERADO = 3


def construir_parser(por_defecto: Ajustes) -> argparse.ArgumentParser:
    """Arma el analizador de argumentos con los valores del TOML."""
    parser = argparse.ArgumentParser(
        prog="identificador_musical",
        description=(
            "Identifica la musica de fondo de un video aunque haya una voz "
            "hablando encima."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument(
        "origen",
        nargs="?",
        help="Direccion del video o ruta de un archivo local de audio o video.",
    )
    parser.add_argument(
        "--ventana",
        type=float,
        default=por_defecto.ventana_s,
        metavar="SEGUNDOS",
        help="Largo de cada ventana enviada a Shazam, de 3 a 10.",
    )
    parser.add_argument(
        "--paso",
        type=float,
        default=por_defecto.paso_s,
        metavar="SEGUNDOS",
        help="Separacion entre el inicio de una ventana y la siguiente.",
    )
    parser.add_argument(
        "--desde",
        type=float,
        default=por_defecto.desde_s,
        metavar="SEGUNDOS",
        help="Instante del video donde comienza el analisis.",
    )
    parser.add_argument(
        "--hasta",
        type=float,
        default=por_defecto.hasta_s,
        metavar="SEGUNDOS",
        help="Instante donde termina el analisis. Sin indicar, hasta el final.",
    )
    parser.add_argument(
        "--max-ventanas",
        type=int,
        default=por_defecto.max_ventanas,
        metavar="N",
        help="Tope de consultas por etapa, repartidas por todo el tramo.",
    )
    parser.add_argument(
        "--modelo",
        default=por_defecto.modelo_demucs,
        choices=config.MODELOS_DEMUCS,
        help="Modelo de Demucs para la separacion.",
    )
    parser.add_argument(
        "--forzar-separacion",
        action="store_true",
        default=por_defecto.forzar_separacion,
        help="Separa desde el inicio, sin probar antes con el audio original.",
    )
    parser.add_argument(
        "--cpu",
        action="store_true",
        default=por_defecto.forzar_cpu,
        help="Usa la CPU para la separacion aunque haya CUDA disponible.",
    )
    parser.add_argument(
        "--sin-descripcion",
        action="store_true",
        help="No usa la ficha musical que declara el video como atajo.",
    )
    parser.add_argument(
        "--navegador",
        choices=NAVEGADORES,
        default=por_defecto.navegador_cookies,
        help="Navegador con la sesion de YouTube iniciada.",
    )
    parser.add_argument(
        "--sin-cache",
        action="store_true",
        help="Vuelve a descargar y a separar aunque exista copia en la cache.",
    )
    parser.add_argument(
        "--limpiar-cache",
        choices=("todo", "audio", "stems"),
        help="Borra la cache indicada y termina.",
    )
    parser.add_argument(
        "--depurar",
        action="store_true",
        help="Conserva los archivos temporales y sube el detalle del registro.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emite solo el resultado estructurado por la salida estandar.",
    )
    parser.add_argument(
        "-v", "--verboso",
        action="store_true",
        help="Muestra el avance con detalle en la salida de error.",
    )

    return parser


def ajustes_desde_argumentos(args: argparse.Namespace, base: Ajustes) -> Ajustes:
    """Aplica los argumentos de consola sobre los ajustes del TOML."""
    return Ajustes(
        ventana_s=args.ventana,
        paso_s=args.paso,
        desde_s=args.desde,
        hasta_s=args.hasta,
        max_ventanas=args.max_ventanas,
        forzar_separacion=args.forzar_separacion,
        forzar_cpu=args.cpu,
        modelo_demucs=args.modelo,
        retardo_consulta_s=base.retardo_consulta_s,
        reintentos=base.reintentos,
        retroceso_base_s=base.retroceso_base_s,
        min_coincidencias_corte=base.min_coincidencias_corte,
        usar_descripcion=not args.sin_descripcion,
        navegador_cookies=args.navegador,
        usar_cache=not args.sin_cache,
        depuracion=args.depurar,
        nivel_log="DEBUG" if args.depurar else base.nivel_log,
    )


def imprimir_resultado(resultado: Resultado) -> None:
    """Tabla legible para la consola."""
    salida = sys.stdout

    if resultado.metadatos and resultado.metadatos.titulo:
        print(f"Video: {resultado.metadatos.titulo}", file=salida)
        if resultado.metadatos.canal:
            print(f"Canal: {resultado.metadatos.canal}", file=salida)

    if resultado.desde_descripcion:
        print(
            "Origen: ficha musical declarada por el video, sin procesar audio.",
            file=salida,
        )
    else:
        print(
            f"Consultas realizadas: {resultado.ventanas_consultadas}",
            file=salida,
        )
    print(f"Tiempo total: {formatear_duracion(resultado.duracion_s)}", file=salida)
    print(file=salida)

    for numero, agregada in enumerate(resultado.pistas, start=1):
        pista = agregada.pista
        print(f"{numero}. {pista.etiqueta}", file=salida)
        detalles = []
        if pista.album:
            detalles.append(f"album: {pista.album}")
        if pista.anio:
            detalles.append(f"anio: {pista.anio}")
        if pista.sello:
            detalles.append(f"sello: {pista.sello}")
        if detalles:
            print("   " + ", ".join(detalles), file=salida)
        if agregada.coincidencias:
            print(
                f"   coincidencias: {agregada.coincidencias}"
                f" | segundos: {agregada.segundos_texto or 'n/d'}"
                f" | fuente: {agregada.fuentes_texto}",
                file=salida,
            )
        else:
            print(
                "   candidata sin confirmar, leida de la descripcion",
                file=salida,
            )
        if pista.url_shazam:
            print(f"   {pista.url_shazam}", file=salida)
        print(file=salida)


def main(argv: list[str] | None = None) -> int:
    base = config.cargar_ajustes()
    parser = construir_parser(base)
    args = parser.parse_args(argv)

    if args.limpiar_cache:
        archivos, octetos = config.limpiar_cache(args.limpiar_cache)
        print(
            f"Cache liberada: {archivos} archivos, "
            f"{config.formatear_tamano(octetos)}."
        )
        return SALIDA_OK

    if not args.origen:
        parser.error("Indique una direccion o la ruta de un archivo.")

    # En modo JSON la salida estandar queda reservada para el resultado.
    nivel = "DEBUG" if args.depurar else ("INFO" if args.verboso else "WARNING")
    config.configurar_logging(nivel=nivel, a_archivo=True, a_consola=True)
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler) and not hasattr(handler, "baseFilename"):
            handler.setStream(sys.stderr)

    ajustes = ajustes_desde_argumentos(args, base)
    cancelado = threading.Event()

    def interrumpir(*_: object) -> None:
        # La segunda pulsacion deja que la excepcion por defecto corte.
        if cancelado.is_set():
            raise KeyboardInterrupt
        print("Cancelando. Espere a que termine la etapa actual.", file=sys.stderr)
        cancelado.set()

    signal.signal(signal.SIGINT, interrumpir)

    def avance(av) -> None:
        if args.verboso or args.depurar:
            print(f"[{av.fase}] {av.detalle}", file=sys.stderr)

    try:
        resultado = ejecutar(Peticion(args.origen, ajustes), avance, cancelado)
    except Cancelado:
        print("Ejecucion cancelada.", file=sys.stderr)
        return SALIDA_CANCELADO
    except KeyboardInterrupt:
        print("Ejecucion interrumpida.", file=sys.stderr)
        return SALIDA_CANCELADO
    except ErrorEsperado as e:
        print(str(e), file=sys.stderr)
        return SALIDA_ERROR
    except Exception:
        log.exception("Error inesperado durante el analisis.")
        print(
            "Se produjo un error inesperado. El detalle quedo en "
            f"{config.ARCHIVO_REGISTRO}",
            file=sys.stderr,
        )
        return SALIDA_INESPERADO

    if args.json:
        print(resultado.a_json())
        return SALIDA_OK if resultado.identificada else SALIDA_ERROR

    if not resultado.identificada:
        if resultado.hay_pistas:
            imprimir_resultado(resultado)
        print(MENSAJE_SIN_COINCIDENCIAS, file=sys.stderr)
        return SALIDA_ERROR

    imprimir_resultado(resultado)
    return SALIDA_OK


if __name__ == "__main__":
    sys.exit(main())
