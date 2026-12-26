"""
Rutas, parametros por defecto y servicios de proceso.

Reune todo lo que depende del sistema de archivos del usuario: el TOML de
configuracion, la cache de audio y de stems, el registro rotativo y el
directorio temporal de trabajo.

El TOML se escribe a mano en lugar de con una biblioteca porque los
ajustes son escalares planos y no justifican una dependencia mas.
"""

from __future__ import annotations

import contextlib
import logging
import logging.handlers
import os
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Literal

from .modelos import ErrorEsperado
from .yt_cookies import NAVEGADORES

log = logging.getLogger(__name__)

NOMBRE = "identificador_musical"

DIR_CACHE: Path = Path(
    os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")
) / NOMBRE
DIR_CONFIG: Path = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / NOMBRE

ARCHIVO_CONFIG: Path = DIR_CONFIG / "config.toml"
DIR_AUDIO: Path = DIR_CACHE / "audio"
DIR_STEMS: Path = DIR_CACHE / "stems"
DIR_REGISTRO: Path = DIR_CACHE / "registro"
ARCHIVO_REGISTRO: Path = DIR_REGISTRO / "identificador_musical.log"

MODELOS_DEMUCS: tuple[str, ...] = ("htdemucs", "htdemucs_ft", "mdx_extra", "mdx_extra_q")


# --------------------------------------------------------------------------
# Ajustes
# --------------------------------------------------------------------------

# Tramo mas largo que conviene enviar a Shazam en una sola consulta. Medido:
# desde 15 segundos no devuelve ninguna coincidencia, ni con la cancion
# limpia, y con 12 llega a dar otra cancion en ventanas que con 10 acierta.
VENTANA_MAXIMA_S = 10.0


@dataclass(slots=True)
class Ajustes:
    """
    Todo lo que el usuario puede configurar, con los valores por defecto.

    Los mismos campos viajan al TOML, a los argumentos de la consola y al
    panel de opciones de la interfaz.
    """

    ventana_s: float = VENTANA_MAXIMA_S
    paso_s: float = 5.0
    desde_s: float = 0.0
    hasta_s: float | None = None
    max_ventanas: int = 12
    forzar_separacion: bool = False
    forzar_cpu: bool = False
    modelo_demucs: str = "htdemucs"
    retardo_consulta_s: float = 1.0
    reintentos: int = 3
    retroceso_base_s: float = 2.0
    min_coincidencias_corte: int = 2
    usar_descripcion: bool = True
    # Navegador con la sesion de YouTube iniciada. Ver yt_cookies.py.
    navegador_cookies: str = NAVEGADORES[0]
    usar_cache: bool = True
    depuracion: bool = False
    nivel_log: str = "INFO"

    def a_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def desde_dict(cls, datos: Mapping[str, Any]) -> Ajustes:
        """Ignora claves desconocidas: un TOML viejo no rompe el arranque."""
        validos = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in datos.items() if k in validos})

    def validar(self) -> Ajustes:
        """
        Devuelve una copia con los valores dentro de rango.

        Corrige en vez de fallar donde la correccion es obvia, y solo
        levanta error cuando el ajuste no tiene lectura razonable.
        """
        copia = Ajustes(**self.a_dict())

        if copia.ventana_s <= 0:
            raise ErrorEsperado("El largo de ventana debe ser mayor que cero.")
        if copia.paso_s <= 0:
            raise ErrorEsperado("El paso de ventana debe ser mayor que cero.")
        # Shazam necesita unos segundos de audio para generar la huella.
        copia.ventana_s = max(3.0, copia.ventana_s)
        if copia.ventana_s > VENTANA_MAXIMA_S:
            log.warning(
                "Shazam pierde fiabilidad con ventanas de mas de %.0f s. Se usa ese largo "
                "en lugar de %.1f s.",
                VENTANA_MAXIMA_S,
                copia.ventana_s,
            )
            copia.ventana_s = VENTANA_MAXIMA_S
        # Un paso mayor que la ventana dejaria huecos sin analizar.
        copia.paso_s = min(copia.paso_s, copia.ventana_s)
        copia.desde_s = max(0.0, copia.desde_s)

        if copia.hasta_s is not None:
            if copia.hasta_s <= copia.desde_s:
                raise ErrorEsperado(
                    "El fin del rango debe ser posterior al inicio."
                )
        copia.max_ventanas = max(1, int(copia.max_ventanas))
        copia.reintentos = max(0, int(copia.reintentos))
        copia.retardo_consulta_s = max(0.0, copia.retardo_consulta_s)
        copia.retroceso_base_s = max(1.0, copia.retroceso_base_s)
        copia.min_coincidencias_corte = max(1, int(copia.min_coincidencias_corte))

        if copia.modelo_demucs not in MODELOS_DEMUCS:
            log.warning(
                "Modelo de Demucs desconocido: %s. Se usa htdemucs.",
                copia.modelo_demucs,
            )
            copia.modelo_demucs = "htdemucs"

        if copia.navegador_cookies not in NAVEGADORES:
            log.warning(
                "Navegador desconocido: %s. Se usa %s.",
                copia.navegador_cookies,
                NAVEGADORES[0],
            )
            copia.navegador_cookies = NAVEGADORES[0]

        return copia


# --------------------------------------------------------------------------
# Lectura y escritura del TOML
# --------------------------------------------------------------------------

_CABECERA = """# Configuracion de identificador_musical.
# Creado automaticamente con los valores por defecto. Borre el archivo
# para regenerarlo.

"""


def _valor_toml(valor: Any) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (int, float)):
        return repr(valor)
    return '"' + str(valor).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _serializar(ajustes: Ajustes) -> str:
    lineas = [_CABECERA]
    for campo in fields(Ajustes):
        valor = getattr(ajustes, campo.name)
        if valor is None:
            # TOML no tiene nulo: la ausencia de la clave es el valor nulo.
            lineas.append(f"# {campo.name} = (sin definir)")
            continue
        lineas.append(f"{campo.name} = {_valor_toml(valor)}")
    return "\n".join(lineas) + "\n"


def cargar_ajustes(ruta: Path | None = None) -> Ajustes:
    """
    Lee el TOML de configuracion, creandolo si es el primer arranque.

    Un archivo corrupto no impide trabajar: se avisa por registro y se
    siguen usando los valores por defecto.
    """
    destino = ruta or ARCHIVO_CONFIG

    if not destino.is_file():
        ajustes = Ajustes()
        try:
            guardar_ajustes(ajustes, destino)
            log.info("Configuracion creada en %s", destino)
        except OSError as e:
            log.warning("No se pudo crear la configuracion: %s", e)
        return ajustes

    try:
        datos = tomllib.loads(destino.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as e:
        log.warning(
            "No se pudo leer %s (%s). Se usan los valores por defecto.",
            destino,
            e,
        )
        return Ajustes()

    return Ajustes.desde_dict(datos)


def guardar_ajustes(ajustes: Ajustes, ruta: Path | None = None) -> Path:
    """Escribe el TOML de forma atomica."""
    destino = ruta or ARCHIVO_CONFIG
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporal = destino.with_suffix(destino.suffix + ".tmp")
    temporal.write_text(_serializar(ajustes), encoding="utf-8")
    temporal.replace(destino)
    return destino


# --------------------------------------------------------------------------
# Binarios del entorno
# --------------------------------------------------------------------------

def asegurar_path_binarios() -> str | None:
    """
    Antepone el directorio de ejecutables del entorno virtual al PATH.

    yt-dlp necesita deno para resolver los desafios del reproductor de
    YouTube. Sin el, la lista de formatos sale truncada y puede no haber
    pista de audio.

    El paquete deno de PyPI instala su binario en <prefijo>/bin, que solo
    esta en el PATH con `uv run`. Al arrancar desde un acceso directo del
    escritorio no lo estaria, por lo que se inserta aqui.

    Returns:
        La ruta de deno, o None si no esta instalado.
    """
    directorio = Path(sys.prefix) / "bin"
    if directorio.is_dir():
        actual = os.environ.get("PATH", "")
        partes = actual.split(os.pathsep) if actual else []
        if str(directorio) not in partes:
            os.environ["PATH"] = os.pathsep.join([str(directorio), *partes])

    return shutil.which("deno")


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

def ruta_audio_cache(clave: str) -> Path:
    """Directorio de la cache donde vive el audio de una fuente."""
    DIR_AUDIO.mkdir(parents=True, exist_ok=True)
    return DIR_AUDIO / clave


def ruta_stems_cache(clave: str, modelo: str) -> Path:
    """
    Directorio de stems de una fuente para un modelo concreto.

    El modelo entra en la ruta porque htdemucs y mdx_extra producen
    separaciones distintas y no deben pisarse entre si.
    """
    destino = DIR_STEMS / f"{clave}__{modelo}"
    destino.mkdir(parents=True, exist_ok=True)
    return destino


def _peso(directorio: Path) -> tuple[int, int]:
    archivos = 0
    octetos = 0
    for elemento in directorio.rglob("*"):
        if elemento.is_file():
            archivos += 1
            with contextlib.suppress(OSError):
                octetos += elemento.stat().st_size
    return archivos, octetos


def tamano_cache() -> dict[str, tuple[int, int]]:
    """Archivos y octetos de cada seccion de la cache."""
    return {
        "audio": _peso(DIR_AUDIO) if DIR_AUDIO.is_dir() else (0, 0),
        "stems": _peso(DIR_STEMS) if DIR_STEMS.is_dir() else (0, 0),
    }


def limpiar_cache(que: Literal["todo", "audio", "stems"] = "todo") -> tuple[int, int]:
    """
    Borra la cache y devuelve (archivos, octetos) liberados.

    No toca el registro ni la configuracion: solo lo que puede volver a
    generarse descargando o separando de nuevo.
    """
    objetivos: list[Path] = []
    if que in ("todo", "audio"):
        objetivos.append(DIR_AUDIO)
    if que in ("todo", "stems"):
        objetivos.append(DIR_STEMS)

    archivos = 0
    octetos = 0
    for directorio in objetivos:
        if not directorio.is_dir():
            continue
        a, o = _peso(directorio)
        archivos += a
        octetos += o
        shutil.rmtree(directorio, ignore_errors=True)

    log.info("Cache liberada: %d archivos, %.1f MiB", archivos, octetos / 1048576)
    return archivos, octetos


def formatear_tamano(octetos: int) -> str:
    """Octetos a unidad legible."""
    if octetos < 1024:
        return f"{octetos} B"
    if octetos < 1048576:
        return f"{octetos / 1024:.1f} KiB"
    if octetos < 1073741824:
        return f"{octetos / 1048576:.1f} MiB"
    return f"{octetos / 1073741824:.2f} GiB"


# --------------------------------------------------------------------------
# Registro
# --------------------------------------------------------------------------

FORMATO_REGISTRO = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def configurar_logging(
    nivel: str = "INFO",
    a_archivo: bool = True,
    a_consola: bool = True,
) -> Path | None:
    """
    Deja el registro raiz listo para el resto del programa.

    Es idempotente: si ya hay handlers puestos por una llamada previa, se
    limpian antes de instalar los nuevos. La interfaz agrega despues su
    propio handler para el panel en vivo.
    """
    raiz = logging.getLogger()
    for handler in list(raiz.handlers):
        raiz.removeHandler(handler)
        with contextlib.suppress(Exception):
            handler.close()

    raiz.setLevel(getattr(logging, nivel.upper(), logging.INFO))
    formato = logging.Formatter(FORMATO_REGISTRO)

    if a_consola:
        consola = logging.StreamHandler()
        consola.setFormatter(formato)
        raiz.addHandler(consola)

    destino: Path | None = None
    if a_archivo:
        try:
            DIR_REGISTRO.mkdir(parents=True, exist_ok=True)
            rotativo = logging.handlers.RotatingFileHandler(
                ARCHIVO_REGISTRO,
                maxBytes=1_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            rotativo.setFormatter(formato)
            raiz.addHandler(rotativo)
            destino = ARCHIVO_REGISTRO
        except OSError as e:
            # Sin archivo de registro se puede trabajar igual.
            raiz.warning("No se pudo abrir el registro en disco: %s", e)

    # yt-dlp y urllib3 son ruidosos en DEBUG y no aportan nada aqui.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)

    return destino


# --------------------------------------------------------------------------
# Directorio temporal
# --------------------------------------------------------------------------

@contextlib.contextmanager
def directorio_temporal(depuracion: bool = False) -> Iterator[Path]:
    """
    Directorio de trabajo que se borra al salir.

    En modo de depuracion se conserva y se anota su ruta en el registro,
    para poder escuchar las ventanas que se enviaron a Shazam.
    """
    ruta = Path(tempfile.mkdtemp(prefix=f"{NOMBRE}_"))
    try:
        yield ruta
    finally:
        if depuracion:
            log.info("Modo depuracion: se conserva %s", ruta)
        else:
            shutil.rmtree(ruta, ignore_errors=True)
