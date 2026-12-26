"""
Acceso a YouTube y a otras fuentes mediante yt-dlp.

Responsabilidades: extraer el identificador, consultar los metadatos sin
descargar, traer el audio a la cache y leer las pistas que el propio
YouTube declara. No convierte ni recorta: de eso se ocupa audio.py.

La autenticacion sale integra del modulo compartido comun/yt_cookies.py.
Aqui no se duplica ni una linea de esa logica: todo diccionario de
opciones pasa por aplicar_cookies() antes de llegar a YoutubeDL.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yt_dlp

try:
    from yt_dlp.cookies import CookieLoadError
except ImportError:  # pragma: no cover - depende de la version de yt-dlp
    CookieLoadError = None  # type: ignore[assignment]

from . import config
from .modelos import (
    Avance,
    Cancelado,
    ErrorCookies,
    ErrorDependencia,
    ErrorVideo,
    FuncionProgreso,
    MetadatosVideo,
    Pista,
)

log = logging.getLogger(__name__)

# El paquete 'comun' vive en ~/Desktop/Python, dos niveles por encima de la
# raiz de este programa, y no esta instalado en el entorno.
RAIZ_COMUN = Path(__file__).resolve().parents[2]
RUTA_ESPERADA = RAIZ_COMUN / "comun" / "yt_cookies.py"

if str(RAIZ_COMUN) not in sys.path:
    sys.path.insert(0, str(RAIZ_COMUN))

try:
    from comun.yt_cookies import aplicar_cookies  # type: ignore[import-not-found]
except ImportError as e:  # pragma: no cover - depende del entorno
    _ERROR_IMPORTACION: ImportError | None = e
    aplicar_cookies = None  # type: ignore[assignment]
else:
    _ERROR_IMPORTACION = None


MENSAJE_SIN_MODULO = (
    "No se encontro el modulo compartido de cookies.\n"
    f"Se esperaba en: {RUTA_ESPERADA}\n"
    "Sin el, YouTube responde 403 Forbidden por SABR. Restaure el archivo "
    "o agregue su directorio a PYTHONPATH."
)

MENSAJE_FIREFOX = (
    "No se pudo leer la base de cookies de Firefox porque el navegador la "
    "tiene bloqueada.\n"
    "Cierre Firefox por completo y vuelva a intentarlo, o exporte las "
    "cookies a ~/.config/yt-dlp/cookies.txt, que es la fuente que el modulo "
    "compartido prefiere."
)

MENSAJE_COOKIES_VENCIDAS = (
    "YouTube rechazo la sesion. Lo habitual es que las cookies hayan "
    "caducado.\n"
    "Vuelva a exportarlas a ~/.config/yt-dlp/cookies.txt desde una sesion "
    "iniciada."
)

EXTENSIONES_AUDIO = (".opus", ".webm", ".m4a", ".mp3", ".ogg", ".aac", ".wav", ".flac")

PATRONES_ID = (
    re.compile(r"(?:v=|/v/)([0-9A-Za-z_-]{11})"),
    re.compile(r"youtu\.be/([0-9A-Za-z_-]{11})"),
    re.compile(r"/embed/([0-9A-Za-z_-]{11})"),
    re.compile(r"/shorts/([0-9A-Za-z_-]{11})"),
    re.compile(r"/live/([0-9A-Za-z_-]{11})"),
)

SOLO_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")

ESQUEMA = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


# --------------------------------------------------------------------------
# Dependencia del modulo compartido
# --------------------------------------------------------------------------

def comprobar_modulo_cookies() -> None:
    """
    Falla con un mensaje explicito si el modulo compartido no se importo.

    Se llama antes de cualquier operacion de red, para no terminar en un
    403 sin causa aparente.
    """
    if aplicar_cookies is None:
        raise ErrorDependencia(MENSAJE_SIN_MODULO) from _ERROR_IMPORTACION


def _opciones(extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Opciones base de yt-dlp, ya con la fuente de cookies inyectada."""
    comprobar_modulo_cookies()
    opciones: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _RegistroSilencioso(),
        # Deliberadamente sin ignoreerrors: preferimos una excepcion clara
        # a un resultado vacio sin causa.
        "noplaylist": True,
    }
    if extra:
        opciones.update(extra)
    return aplicar_cookies(opciones)


class _RegistroSilencioso:
    """Redirige la salida de yt-dlp al logging en lugar de stdout."""

    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug] "):
            log.debug(msg)

    def info(self, msg: str) -> None:
        log.debug(msg)

    def warning(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        log.error("yt-dlp: %s", msg)


# --------------------------------------------------------------------------
# Traduccion de errores
# --------------------------------------------------------------------------

_SENALES_FIREFOX = (
    "could not copy firefox",
    "database is locked",
    "unable to open cookies database",
    "failed to read cookies",
    "failed to load cookies",
)

_SENALES_SESION = (
    "sign in to confirm",
    "http error 403",
    "confirm you're not a bot",
    "confirm you are not a bot",
    "account cookies are no longer valid",
    "please sign in",
)


def _traducir_error(e: Exception) -> Exception:
    """
    Convierte un fallo de yt-dlp en el error especifico que corresponde.

    Distinguir estos tres casos es lo que separa un mensaje accionable de
    una traza que no le dice nada al usuario.
    """
    texto = str(e).lower()

    # CookieLoadError solo se lanza al abrir la fuente de cookies, y su
    # mensaje ('failed to load cookies') no dice nada util por si solo. El
    # caso frecuente es Firefox abierto, que bloquea su base de datos.
    if CookieLoadError is not None and isinstance(e, CookieLoadError):
        return ErrorCookies(MENSAJE_FIREFOX)

    if any(s in texto for s in _SENALES_FIREFOX):
        return ErrorCookies(MENSAJE_FIREFOX)
    if any(s in texto for s in _SENALES_SESION):
        return ErrorCookies(MENSAJE_COOKIES_VENCIDAS)
    if "video unavailable" in texto or "private video" in texto:
        return ErrorVideo("El video no esta disponible o es privado.")
    if "members-only" in texto:
        return ErrorVideo("El video es exclusivo para miembros del canal.")
    if "is not a valid url" in texto or "unsupported url" in texto:
        return ErrorVideo("La direccion indicada no es compatible con yt-dlp.")

    return ErrorVideo(f"No se pudo obtener el video: {e}")


# --------------------------------------------------------------------------
# Identificacion de la fuente
# --------------------------------------------------------------------------

def es_url(texto: str) -> bool:
    """Distingue una direccion de red de una ruta de archivo local."""
    limpio = texto.strip()
    if not limpio:
        return False
    if ESQUEMA.match(limpio):
        return True
    # Forma abreviada frecuente al pegar desde el navegador movil.
    return limpio.startswith(("www.", "youtu.be/", "youtube.com/"))


def extraer_id(url: str) -> str:
    """
    Devuelve el identificador de 11 caracteres del video de YouTube.

    Acepta la direccion completa, la abreviada, la de Shorts y el
    identificador suelto.
    """
    limpio = url.strip()
    if SOLO_ID.match(limpio):
        return limpio
    for patron in PATRONES_ID:
        encontrado = patron.search(limpio)
        if encontrado:
            return encontrado.group(1)
    raise ErrorVideo(
        "No se reconocio un identificador de video en la direccion indicada."
    )


def clave_de_url(url: str) -> str:
    """
    Clave de cache para una direccion.

    Para YouTube es el identificador del video. Para el resto de sitios se
    usa un resumen de la direccion, que es estable entre ejecuciones.
    """
    try:
        return extraer_id(url)
    except ErrorVideo:
        import hashlib

        return "url_" + hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# Pistas declaradas por YouTube
# --------------------------------------------------------------------------

def pistas_desde_metadatos(info: Mapping[str, Any]) -> list[Pista]:
    """
    Lee la ficha musical que YouTube adjunta a algunos videos.

    Cuando el sistema de derechos reconoce la cancion, yt-dlp expone los
    campos track, artist y album. Es la via mas barata de todas: no hay
    que descargar ni un octeto de audio.
    """
    titulo = (info.get("track") or "").strip()
    if not titulo:
        # Sin 'track' no hay ficha musical. El campo 'creator' por si solo
        # no sirve: YouTube lo rellena con los titulares de derechos de
        # cualquier video, y tomarlo por una cancion haria que el programa
        # se saltara todo el analisis con una pista inventada.
        return []

    artista = (info.get("artist") or info.get("creator") or "").strip()

    anio = info.get("release_year")
    log.debug("Ficha musical declarada: %s - %s", artista, titulo)
    return [
        Pista(
            titulo=titulo,
            artista=artista,
            album=(info.get("album") or "").strip(),
            anio=str(anio) if anio else "",
            origen="descripcion",
        )
    ]


def tiene_ficha_completa(info: Mapping[str, Any]) -> bool:
    """
    Indica si yt-dlp entrego la cancion con titulo y artista propios.

    Es la unica declaracion que justifica saltarse el analisis. No basta
    con 'creator', que YouTube rellena con los titulares de derechos.
    """
    return all((info.get(campo) or "").strip() for campo in ("track", "artist"))


# Prefijos con que suele anunciarse la cancion en una descripcion.
_PREFIJOS = (
    "musica",
    "music",
    "song",
    "cancion",
    "canción",
    "track",
    "tema",
    "bso",
    "soundtrack",
    "audio",
    "beat",
)

# Separadores entre titulo y artista, del mas especifico al mas ambiguo.
_SEPARADORES = ("·", "—", "–", " - ", " by ", " de ", "|")

_LINEA_PREFIJO = re.compile(
    r"^\s*[^A-Za-z0-9]{0,3}\s*(" + "|".join(_PREFIJOS) + r")\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)

# "Provided to YouTube by ..." encabeza las descripciones automaticas.
_AUTOMATICA = re.compile(r"^provided to youtube by", re.IGNORECASE)


def _partir(texto: str) -> tuple[str, str] | None:
    """Parte 'Titulo - Artista' en sus dos mitades, si hay separador."""
    for separador in _SEPARADORES:
        if separador in texto:
            izquierda, _, derecha = texto.partition(separador)
            izquierda = izquierda.strip(" \t-–—·|")
            derecha = derecha.strip(" \t-–—·|")
            if izquierda and derecha and len(izquierda) < 120 and len(derecha) < 120:
                return izquierda, derecha
    return None


def pistas_desde_descripcion(descripcion: str) -> list[Pista]:
    """
    Busca menciones de la cancion en el texto de la descripcion.

    Es deliberadamente conservadora: solo acepta lineas que anuncian la
    pista con un prefijo reconocible, o el formato 'Titulo . Artista' de
    las descripciones que genera YouTube. Una pista candidata de mas es un
    ruido menor; una interpretacion libre de cualquier linea con guion
    llenaria la tabla de basura.

    Funcion pura: no toca la red ni el disco.
    """
    if not descripcion:
        return []

    encontradas: list[Pista] = []
    vistas: set[str] = set()
    lineas = descripcion.splitlines()
    automatica = any(_AUTOMATICA.match(linea) for linea in lineas[:3])

    for numero, linea in enumerate(lineas):
        cruda = linea.strip()
        if not cruda or len(cruda) > 200:
            continue

        cuerpo: str | None = None

        coincide = _LINEA_PREFIJO.match(cruda)
        if coincide:
            cuerpo = coincide.group(2).strip()
        elif "·" in cruda and len(cruda) < 120:
            # Formato de la ficha musical de YouTube: 'Titulo . Artista'.
            cuerpo = cruda
        elif automatica and numero == 1 and cruda:
            # En las descripciones automaticas la segunda linea es el titulo
            # y la tercera el artista.
            siguiente = lineas[2].strip() if len(lineas) > 2 else ""
            if siguiente and len(siguiente) < 120:
                pista = Pista(titulo=cruda, artista=siguiente, origen="descripcion")
                if pista.clave not in vistas:
                    vistas.add(pista.clave)
                    encontradas.append(pista)
            continue

        if not cuerpo:
            continue

        partes = _partir(cuerpo)
        if partes:
            primero, segundo = partes
            pista = Pista(titulo=primero, artista=segundo, origen="descripcion")
        else:
            pista = Pista(titulo=cuerpo, artista="", origen="descripcion")

        if pista.clave in vistas:
            continue
        vistas.add(pista.clave)
        encontradas.append(pista)

    return encontradas


# --------------------------------------------------------------------------
# Metadatos y descarga
# --------------------------------------------------------------------------

def obtener_metadatos(
    url: str,
    progreso: FuncionProgreso | None = None,
) -> MetadatosVideo:
    """Consulta la ficha del video sin descargar el audio."""
    if progreso:
        progreso(Avance("metadatos", None, "Consultando el video"))

    opciones = _opciones({"skip_download": True})

    try:
        with yt_dlp.YoutubeDL(opciones) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.YoutubeDLError as e:
        raise _traducir_error(e) from e

    if not info:
        raise ErrorVideo("yt-dlp no devolvio informacion del video.")

    if info.get("is_live"):
        raise ErrorVideo(
            "El video esta emitiendose en directo. Espere a que finalice."
        )

    descripcion = info.get("description") or ""
    declaradas = pistas_desde_metadatos(info)
    if not declaradas:
        declaradas = pistas_desde_descripcion(descripcion)

    metadatos = MetadatosVideo(
        id=info.get("id") or clave_de_url(url),
        url=info.get("webpage_url") or url,
        titulo=info.get("title") or "",
        canal=info.get("uploader") or info.get("channel") or "",
        descripcion=descripcion,
        duracion_s=float(info.get("duration") or 0.0),
        fecha_subida=info.get("upload_date") or "",
        pistas_declaradas=declaradas,
        ficha_completa=tiene_ficha_completa(info),
    )

    log.info(
        "Video: %s (%s, %.0f s)",
        metadatos.titulo,
        metadatos.canal,
        metadatos.duracion_s,
    )
    if declaradas:
        log.info(
            "El video declara %d pista(s) candidata(s) en sus metadatos.",
            len(declaradas),
        )
    return metadatos


def _audio_en_cache(directorio: Path) -> Path | None:
    """Busca un audio ya descargado para esta fuente."""
    if not directorio.is_dir():
        return None
    for archivo in sorted(directorio.iterdir()):
        if archivo.is_file() and archivo.suffix.lower() in EXTENSIONES_AUDIO:
            return archivo
    return None


def descargar_audio(
    metadatos: MetadatosVideo,
    progreso: FuncionProgreso | None = None,
    cancelado: threading.Event | None = None,
    usar_cache: bool = True,
) -> Path:
    """
    Trae el audio del video a la cache y devuelve su ruta.

    No convierte el formato: ffmpeg decodifica opus y m4a sin problema, y
    la conversion aqui solo gastaria tiempo y disco. Si el audio ya esta
    en la cache se reutiliza, que es lo que permite reintentar con otros
    parametros de ventana sin volver a descargar.
    """
    destino = config.ruta_audio_cache(metadatos.id)

    if usar_cache:
        existente = _audio_en_cache(destino)
        if existente:
            log.info("Audio recuperado de la cache: %s", existente.name)
            if progreso:
                progreso(Avance("descarga", 1.0, "Audio ya presente en la cache"))
            return existente

    destino.mkdir(parents=True, exist_ok=True)

    def enganche(estado: dict[str, Any]) -> None:
        if cancelado is not None and cancelado.is_set():
            # yt-dlp no tiene cancelacion propia: la excepcion la aborta.
            raise Cancelado()
        if not progreso:
            return
        if estado.get("status") == "downloading":
            total = estado.get("total_bytes") or estado.get("total_bytes_estimate")
            bajado = estado.get("downloaded_bytes") or 0
            fraccion = (bajado / total) if total else None
            progreso(Avance("descarga", fraccion, "Descargando el audio"))
        elif estado.get("status") == "finished":
            progreso(Avance("descarga", 1.0, "Descarga completada"))

    opciones = _opciones(
        {
            "format": "bestaudio/best",
            "outtmpl": str(destino / "%(id)s.%(ext)s"),
            "progress_hooks": [enganche],
            "overwrites": True,
        }
    )

    if progreso:
        progreso(Avance("descarga", 0.0, "Iniciando la descarga"))

    try:
        with yt_dlp.YoutubeDL(opciones) as ydl:
            info = ydl.extract_info(metadatos.url, download=True)
    except Cancelado:
        raise
    except yt_dlp.utils.YoutubeDLError as e:
        raise _traducir_error(e) from e

    archivo = _audio_en_cache(destino)
    if archivo is None:
        # Ruta rara: yt-dlp dijo que termino pero no dejo un archivo util.
        nombre = (info or {}).get("_filename")
        if nombre and Path(nombre).is_file():
            archivo = Path(nombre)
        else:
            raise ErrorVideo(
                "La descarga termino sin dejar un archivo de audio utilizable."
            )

    log.info("Audio descargado: %s", archivo.name)
    return archivo
