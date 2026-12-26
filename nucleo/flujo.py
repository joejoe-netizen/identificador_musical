"""
Orquestacion del analisis completo.

Encadena las etapas de menor a mayor costo y se detiene en cuanto una de
ellas resuelve la identificacion:

  1. Ficha musical que el propio YouTube declara en los metadatos.
  2. Shazam sobre ventanas del audio original.
  3. Shazam sobre el stem instrumental que produce Demucs.
  4. Shazam sobre el stem de voces, donde queda la melodia principal
     cuando la cancion de fondo es cantada.

La interfaz llama a ejecutar() desde su hilo trabajador y consume los
avances por el callback. Este modulo no conoce PySide6 ni ninguna otra
interfaz.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import audio, descarga, separacion
from .config import Ajustes, directorio_temporal
from .modelos import (
    Avance,
    Cancelado,
    Coincidencia,
    ErrorAudio,
    ErrorEsperado,
    FuncionProgreso,
    MetadatosVideo,
    PistaAgregada,
    Resultado,
    Ventana,
)
from .reconocimiento import (
    OpcionesReconocimiento,
    agregar,
    fusionar,
    hay_suficiente,
    incorporar_candidatas,
    reconocer_ventanas,
    umbral_corte,
)

log = logging.getLogger(__name__)

MENSAJE_SIN_COINCIDENCIAS = (
    "No se identifico ninguna pista.\n"
    "Puede acotar el rango al tramo donde la musica se oye mas limpia, o "
    "usar un paso menor junto con un tope de ventanas mas alto."
)


@dataclass(slots=True)
class Peticion:
    """Una ejecucion completa tal como la configura quien llama."""

    origen: str
    ajustes: Ajustes = field(default_factory=Ajustes)


# --------------------------------------------------------------------------
# Utilidades internas
# --------------------------------------------------------------------------

def _clave_archivo(ruta: Path) -> str:
    """
    Clave de cache estable para un archivo local.

    Se resume el primer mebibyte junto con el tamano total: leer el
    archivo entero para un video de media hora costaria mas que lo que
    ahorra la cache.
    """
    resumen = hashlib.sha1()
    resumen.update(str(ruta.stat().st_size).encode("ascii"))
    with ruta.open("rb") as flujo:
        resumen.update(flujo.read(1_048_576))
    return "local_" + resumen.hexdigest()[:16]


def _desplazar(coincidencias: list[Coincidencia], desplazamiento: float) -> list[Coincidencia]:
    """
    Devuelve las coincidencias con los tiempos del video original.

    Las ventanas se calculan sobre el archivo ya recortado, que empieza en
    cero. Sin este ajuste, un analisis de 30 a 60 segundos informaria
    coincidencias en 0:00.
    """
    if not desplazamiento:
        return coincidencias
    return [
        Coincidencia(
            pista=c.pista,
            ventana=Ventana(
                c.ventana.indice,
                c.ventana.inicio + desplazamiento,
                c.ventana.fin + desplazamiento,
            ),
            fuente=c.fuente,
        )
        for c in coincidencias
    ]


def _desde_descripcion(metadatos: MetadatosVideo) -> list[PistaAgregada]:
    """Convierte las pistas declaradas por YouTube en el formato comun."""
    return [
        PistaAgregada(
            pista=pista,
            coincidencias=1,
            segundos=[0.0],
            fuentes=["descripcion"],
        )
        for pista in metadatos.pistas_declaradas
    ]


# --------------------------------------------------------------------------
# Flujo principal
# --------------------------------------------------------------------------

def ejecutar(
    peticion: Peticion,
    progreso: FuncionProgreso | None = None,
    cancelado: threading.Event | None = None,
) -> Resultado:
    """
    Identifica la musica de fondo de la fuente indicada.

    Devuelve siempre un Resultado, tambien cuando no hubo ninguna
    coincidencia: quien llama decide si eso es un error a mostrar o una
    salida JSON vacia a encadenar.
    """
    comenzado = time.monotonic()
    ajustes = peticion.ajustes.validar()
    origen = peticion.origen.strip()

    if not origen:
        raise ErrorEsperado("Indique una direccion o seleccione un archivo.")

    # Antes de descargar nada: sin ffmpeg no hay nada que hacer despues.
    audio.comprobar_ffmpeg()

    def avisar(av: Avance) -> None:
        if progreso:
            progreso(av)

    def revisar() -> None:
        if cancelado is not None and cancelado.is_set():
            raise Cancelado()

    metadatos: MetadatosVideo | None = None
    # Pistas anunciadas por el video que no bastaron para saltarse el
    # analisis, pero que igual se muestran junto a lo que halle Shazam.
    candidatas: list[PistaAgregada] = []

    # ---- Origen -----------------------------------------------------
    if descarga.es_url(origen):
        metadatos = descarga.obtener_metadatos(
            origen, progreso, ajustes.navegador_cookies
        )
        revisar()

        declaradas = _desde_descripcion(metadatos)
        if declaradas and ajustes.usar_descripcion and not ajustes.forzar_separacion:
            # Solo los campos track y artist de yt-dlp justifican saltarse
            # el analisis. El texto libre de la descripcion se presta a
            # falsos positivos ('Tema: aprender Python de cero'), asi que
            # se conserva como candidata y el analisis sigue igual.
            fuerte = metadatos.ficha_completa
        else:
            fuerte = False

        if fuerte:
            log.info(
                "El video ya declara la pista. Se omite todo el procesamiento."
            )
            avisar(Avance("metadatos", 1.0, "El video declara la pista"))
            return Resultado(
                origen=origen,
                metadatos=metadatos,
                pistas=declaradas,
                fuente_resuelta="descripcion",
                ventanas_consultadas=0,
                duracion_s=time.monotonic() - comenzado,
                desde_descripcion=True,
            )

        if declaradas and ajustes.usar_descripcion:
            candidatas = declaradas

        ruta_fuente = descarga.descargar_audio(
            metadatos,
            progreso,
            cancelado,
            ajustes.usar_cache,
            ajustes.navegador_cookies,
        )
        clave = metadatos.id
    else:
        ruta_fuente = Path(origen).expanduser()
        if not ruta_fuente.is_file():
            raise ErrorAudio(f"No existe el archivo indicado: {ruta_fuente}")
        clave = _clave_archivo(ruta_fuente)
        avisar(Avance("descarga", 1.0, f"Archivo local: {ruta_fuente.name}"))

    revisar()

    # ---- Preparacion del audio --------------------------------------
    duracion_total = audio.duracion_audio(ruta_fuente)
    if metadatos is not None and not metadatos.duracion_s:
        metadatos.duracion_s = duracion_total

    desde = min(ajustes.desde_s, max(0.0, duracion_total - 1.0))
    hasta = ajustes.hasta_s
    if hasta is not None:
        hasta = min(hasta, duracion_total)

    recortado = desde > 0 or hasta is not None
    duracion_util = (hasta if hasta is not None else duracion_total) - desde
    if duracion_util <= 0:
        raise ErrorAudio(
            "El rango de tiempo pedido queda fuera de la duracion del audio."
        )

    opciones_shazam = OpcionesReconocimiento(
        retardo_s=ajustes.retardo_consulta_s,
        reintentos=ajustes.reintentos,
        retroceso_base_s=ajustes.retroceso_base_s,
        min_coincidencias_corte=ajustes.min_coincidencias_corte,
    )

    # La clave de los stems incluye el rango: separar 0-30 y 0-60 produce
    # audios distintos y no deben compartir entrada en la cache.
    clave_stems = clave
    if recortado:
        clave_stems = f"{clave}_{int(desde)}_{int(hasta) if hasta else 0}"

    acumulado: list[PistaAgregada] = []
    ventanas_totales = 0
    fuente_resuelta: str | None = None

    with directorio_temporal(ajustes.depuracion) as trabajo:
        avisar(Avance("audio", None, "Preparando el audio"))
        preparado = audio.normalizar(
            ruta_fuente,
            trabajo / "fuente.wav",
            desde_s=desde,
            hasta_s=hasta,
        )
        revisar()

        ventanas = audio.calcular_ventanas(
            duracion_s=audio.duracion_audio(preparado),
            ventana_s=ajustes.ventana_s,
            paso_s=ajustes.paso_s,
            maximo=ajustes.max_ventanas,
        )
        log.info(
            "Se analizaran %d ventanas de %.0f s con paso de %.0f s.",
            len(ventanas),
            ajustes.ventana_s,
            ajustes.paso_s,
        )
        avisar(
            Avance("audio", 1.0, f"Audio listo: {len(ventanas)} ventanas")
        )
        umbral = umbral_corte(ajustes.min_coincidencias_corte, len(ventanas))

        def consultar(ruta: Path, fuente: str, prefijo: str) -> list[PistaAgregada]:
            """Trocea una fuente, la consulta y devuelve lo agregado."""
            nonlocal ventanas_totales
            revisar()
            pares = audio.extraer_ventanas(
                ruta, ventanas, trabajo, prefijo, cancelado
            )
            coincidencias = reconocer_ventanas(
                pares, fuente, opciones_shazam, progreso, cancelado
            )
            ventanas_totales += len(pares)
            return agregar(_desplazar(coincidencias, desde))

        # ---- Etapa 1: audio original --------------------------------
        if not ajustes.forzar_separacion:
            log.info("Etapa 1: consultando el audio original.")
            acumulado = consultar(preparado, "original", "orig")
            if hay_suficiente(acumulado, umbral):
                fuente_resuelta = "original"
                log.info("Identificado sin necesidad de separar.")
        else:
            log.info("Separacion forzada: se omite el intento directo.")

        # ---- Etapa 2: stem instrumental -----------------------------
        if fuente_resuelta is None:
            log.info("Etapa 2: separando voz e instrumental.")
            stems = separacion.separar(
                preparado,
                clave_stems,
                modelo=ajustes.modelo_demucs,
                forzar_cpu=ajustes.forzar_cpu,
                progreso=progreso,
                cancelado=cancelado,
                usar_cache=ajustes.usar_cache,
            )
            revisar()

            log.info("Consultando la pista instrumental.")
            acumulado = fusionar(
                acumulado, consultar(stems["no_vocals"], "no_vocals", "inst")
            )
            if hay_suficiente(acumulado, umbral):
                fuente_resuelta = "no_vocals"

            # ---- Etapa 3: stem de voces -----------------------------
            if fuente_resuelta is None:
                log.info(
                    "Sin coincidencia en el instrumental. Se prueba el stem "
                    "de voces, donde queda la melodia si la cancion es "
                    "cantada."
                )
                acumulado = fusionar(
                    acumulado, consultar(stems["vocals"], "vocals", "voz")
                )
                if acumulado:
                    fuente_resuelta = acumulado[0].fuentes[0]

    if fuente_resuelta is None and acumulado:
        # Hubo coincidencias, pero ninguna llego al umbral de corte.
        fuente_resuelta = acumulado[0].fuentes[0]

    # Al final, para que una candidata nunca figure como fuente resuelta.
    acumulado = incorporar_candidatas(acumulado, candidatas)

    resultado = Resultado(
        origen=origen,
        metadatos=metadatos,
        pistas=acumulado,
        fuente_resuelta=fuente_resuelta,
        ventanas_consultadas=ventanas_totales,
        duracion_s=time.monotonic() - comenzado,
    )

    if resultado.identificada:
        log.info(
            "Resultado: %s (%d coincidencias) en %.1f s.",
            resultado.pistas[0].pista.etiqueta,
            resultado.pistas[0].coincidencias,
            resultado.duracion_s,
        )
    else:
        log.info("Sin coincidencias tras %d consultas.", ventanas_totales)

    return resultado
