"""
Manipulacion de audio con ffmpeg.

Cubre tres cosas: averiguar la duracion real de un archivo, dejarlo en un
formato uniforme y trocearlo en las ventanas que se envian a Shazam.

ffmpeg se invoca como binario del sistema, no por bindings. La unica
funcion que no toca el disco es calcular_ventanas, que es pura y es la
que concentra la logica delicada.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
from collections.abc import Sequence
from pathlib import Path

from .modelos import Cancelado, ErrorAudio, ErrorDependencia, Ventana

log = logging.getLogger(__name__)

# Frecuencia con la que trabaja la huella acustica de Shazam.
FRECUENCIA = 44100

# Margen para comparar tiempos en coma flotante.
EPSILON = 0.05

MENSAJE_SIN_FFMPEG = (
    "No se encontro ffmpeg en el sistema.\n"
    "En openSUSE se instala con: sudo zypper install ffmpeg\n"
    "Necesita la version completa del repositorio Packman."
)


def comprobar_ffmpeg() -> tuple[str, str]:
    """Devuelve las rutas de ffmpeg y ffprobe, o falla con instrucciones."""
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ErrorDependencia(MENSAJE_SIN_FFMPEG)
    return ffmpeg, ffprobe


def _ejecutar(orden: Sequence[str], descripcion: str) -> subprocess.CompletedProcess:
    """Lanza un proceso de ffmpeg y traduce el fallo a ErrorAudio."""
    log.debug("Ejecutando: %s", " ".join(orden))
    proceso = subprocess.run(
        list(orden),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if proceso.returncode != 0:
        detalle = (proceso.stderr or "").strip().splitlines()
        ultimo = detalle[-1] if detalle else "sin detalle"
        raise ErrorAudio(f"{descripcion}: {ultimo}")
    return proceso


# --------------------------------------------------------------------------
# Consulta
# --------------------------------------------------------------------------

def duracion_audio(ruta: Path) -> float:
    """Duracion en segundos segun ffprobe."""
    _, ffprobe = comprobar_ffmpeg()

    if not ruta.is_file():
        raise ErrorAudio(f"No existe el archivo de audio: {ruta}")

    proceso = _ejecutar(
        [
            ffprobe,
            "-v", "error",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            "-select_streams", "a:0",
            str(ruta),
        ],
        "No se pudo leer la duracion del archivo",
    )

    try:
        datos = json.loads(proceso.stdout)
    except json.JSONDecodeError as e:
        raise ErrorAudio("ffprobe devolvio una respuesta ilegible.") from e

    flujos = datos.get("streams") or []
    if not flujos:
        raise ErrorAudio(
            "El archivo no contiene ninguna pista de audio. Compruebe que no "
            "sea un video mudo."
        )

    for origen in (flujos[0], datos.get("format") or {}):
        valor = origen.get("duration")
        if valor:
            try:
                return float(valor)
            except (TypeError, ValueError):
                continue

    raise ErrorAudio("No se pudo determinar la duracion del audio.")


# --------------------------------------------------------------------------
# Conversion
# --------------------------------------------------------------------------

def normalizar(
    origen: Path,
    destino: Path,
    frecuencia: int = FRECUENCIA,
    canales: int = 2,
    desde_s: float = 0.0,
    hasta_s: float | None = None,
) -> Path:
    """
    Deja el audio en WAV PCM de 16 bits, opcionalmente recortado.

    Se conservan dos canales porque Demucs separa bastante mejor en
    estereo; el paso a monofonico se hace despues, al extraer cada
    ventana, que es donde de verdad conviene para la huella acustica.

    Acepta tambien archivos de video: se descarta el flujo de imagen.
    """
    ffmpeg, _ = comprobar_ffmpeg()
    destino.parent.mkdir(parents=True, exist_ok=True)

    orden = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
    if desde_s > 0:
        # La busqueda antes de -i es la rapida, y con WAV de salida no hay
        # riesgo de desfase por fotogramas clave.
        orden += ["-ss", f"{desde_s:.3f}"]
    orden += ["-i", str(origen)]
    if hasta_s is not None:
        orden += ["-t", f"{max(0.0, hasta_s - desde_s):.3f}"]
    orden += [
        "-vn",
        "-map", "0:a:0",
        "-ac", str(canales),
        "-ar", str(frecuencia),
        "-c:a", "pcm_s16le",
        str(destino),
    ]

    _ejecutar(orden, "No se pudo convertir el audio")

    if not destino.is_file() or destino.stat().st_size == 0:
        raise ErrorAudio("La conversion no produjo audio. Revise el rango pedido.")

    return destino


# --------------------------------------------------------------------------
# Ventanas
# --------------------------------------------------------------------------

def calcular_ventanas(
    duracion_s: float,
    ventana_s: float,
    paso_s: float,
    desde_s: float = 0.0,
    hasta_s: float | None = None,
    maximo: int | None = None,
) -> list[Ventana]:
    """
    Reparte el tramo pedido en ventanas solapadas.

    El paso menor que el largo es lo que da el solapamiento: con 12 y 6,
    cada instante del audio cae dentro de dos ventanas, y asi ninguna
    frase del hablante puede tapar por completo un fragmento de musica.

    La ultima ventana se ancla al final del tramo aunque eso la solape mas
    de lo pedido, para no dejar sin analizar la cola del audio.

    Con maximo se limita el numero de consultas repartiendo las ventanas
    de forma pareja por todo el tramo, en vez de quedarse con las
    primeras: la musica de fondo puede entrar tarde.

    Funcion pura. No toca disco ni red.
    """
    if ventana_s <= 0 or paso_s <= 0:
        raise ErrorAudio("El largo y el paso de ventana deben ser positivos.")
    if duracion_s <= 0:
        raise ErrorAudio("La duracion del audio no es valida.")

    inicio = max(0.0, desde_s)
    fin = duracion_s if hasta_s is None else min(hasta_s, duracion_s)

    if fin - inicio <= EPSILON:
        raise ErrorAudio(
            "El rango de tiempo pedido esta fuera de la duracion del audio."
        )

    disponible = fin - inicio

    if disponible <= ventana_s + EPSILON:
        # El tramo cabe entero en una sola consulta.
        return [Ventana(0, inicio, fin)]

    crudas: list[tuple[float, float]] = []
    posicion = inicio
    while posicion + ventana_s <= fin + EPSILON:
        crudas.append((posicion, min(posicion + ventana_s, fin)))
        posicion += paso_s

    ultimo_fin = crudas[-1][1] if crudas else inicio
    if fin - ultimo_fin > EPSILON:
        crudas.append((fin - ventana_s, fin))

    if maximo is not None and len(crudas) > maximo:
        crudas = _repartir(crudas, maximo)

    return [Ventana(i, a, b) for i, (a, b) in enumerate(crudas)]


def _repartir(crudas: list[tuple[float, float]], maximo: int) -> list[tuple[float, float]]:
    """
    Elige 'maximo' elementos repartidos de forma pareja, extremos incluidos.

    Con maximo de 1 se queda con el primero, que es el criterio menos malo
    cuando solo cabe una consulta.
    """
    if maximo <= 1:
        return crudas[:1]
    ultimo = len(crudas) - 1
    indices = sorted({round(i * ultimo / (maximo - 1)) for i in range(maximo)})
    return [crudas[i] for i in indices]


def extraer_ventana(
    origen: Path,
    ventana: Ventana,
    destino_dir: Path,
    prefijo: str = "v",
) -> Path:
    """
    Corta una ventana a WAV monofonico, listo para la huella acustica.

    El paso a un canal reduce a la mitad lo que se sube en cada consulta y
    no perjudica al reconocimiento, que trabaja sobre el espectrograma de
    la mezcla.
    """
    ffmpeg, _ = comprobar_ffmpeg()
    destino_dir.mkdir(parents=True, exist_ok=True)
    destino = destino_dir / f"{prefijo}_{ventana.indice:03d}.wav"

    orden = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
        "-ss", f"{ventana.inicio:.3f}",
        "-i", str(origen),
        "-t", f"{ventana.duracion:.3f}",
        "-vn",
        "-map", "0:a:0",
        "-ac", "1",
        "-ar", str(FRECUENCIA),
        "-c:a", "pcm_s16le",
        str(destino),
    ]
    _ejecutar(orden, f"No se pudo extraer la ventana {ventana.etiqueta}")

    if not destino.is_file() or destino.stat().st_size == 0:
        raise ErrorAudio(f"La ventana {ventana.etiqueta} quedo vacia.")

    return destino


def extraer_ventanas(
    origen: Path,
    ventanas: Sequence[Ventana],
    destino_dir: Path,
    prefijo: str = "v",
    cancelado: threading.Event | None = None,
) -> list[tuple[Ventana, Path]]:
    """Corta todas las ventanas y devuelve los pares (ventana, archivo)."""
    pares: list[tuple[Ventana, Path]] = []
    for ventana in ventanas:
        if cancelado is not None and cancelado.is_set():
            raise Cancelado()
        pares.append((ventana, extraer_ventana(origen, ventana, destino_dir, prefijo)))
    return pares
