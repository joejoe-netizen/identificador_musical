"""
Estructuras de datos compartidas por todo el programa.

El resto de los modulos trabaja sobre estas clases y no sobre los
diccionarios crudos de yt-dlp o de shazamio. Eso mantiene la interfaz y la
salida JSON independientes del origen de los datos.

Ningun modulo de nucleo importa PySide6. Este en particular no importa
nada fuera de la biblioteca estandar.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Literal, Sequence

VERSION_FORMATO = 1


# --------------------------------------------------------------------------
# Tiempo
# --------------------------------------------------------------------------

def formatear_tiempo(segundos: float) -> str:
    """Segundos a M:SS, o H:MM:SS cuando pasa de la hora."""
    if segundos < 0:
        segundos = 0.0
    total = int(segundos)
    horas, resto = divmod(total, 3600)
    minutos, seg = divmod(resto, 60)
    if horas:
        return f"{horas}:{minutos:02d}:{seg:02d}"
    return f"{minutos}:{seg:02d}"


def formatear_segundos(valores: Sequence[float]) -> str:
    """Lista de instantes para la columna de la tabla: '0:00, 0:12, 0:24'."""
    return ", ".join(formatear_tiempo(v) for v in valores)


def formatear_duracion(segundos: float) -> str:
    """Duracion legible y compacta."""
    if segundos < 60:
        return f"{segundos:.0f} s"
    if segundos < 3600:
        return f"{segundos / 60:.1f} min"
    return f"{segundos / 3600:.1f} h"


# --------------------------------------------------------------------------
# Progreso y cancelacion
# --------------------------------------------------------------------------

Fase = Literal[
    "metadatos",
    "descarga",
    "audio",
    "separacion",
    "reconocimiento",
]

Fuente = Literal["original", "no_vocals", "vocals"]

# Nombre de cada fuente para los textos de la interfaz.
NOMBRE_FUENTE: dict[str, str] = {
    "original": "audio original",
    "no_vocals": "pista instrumental",
    "vocals": "pista de voces",
    "descripcion": "descripcion del video",
}


@dataclass(slots=True)
class Avance:
    """
    Unidad de progreso que el nucleo envia hacia la interfaz.

    fraccion vale entre 0.0 y 1.0, o None cuando la etapa no puede
    estimarse. indice y total solo se llenan en fases que recorren
    ventanas, y permiten el texto "consultando ventana 3 de 9".
    """

    fase: Fase
    fraccion: float | None = None
    detalle: str = ""
    indice: int = 0
    total: int = 0

    @property
    def porcentaje(self) -> float:
        if self.fraccion is None:
            return 0.0
        return max(0.0, min(1.0, self.fraccion)) * 100


# Firma de los callbacks que acepta el nucleo.
FuncionProgreso = Callable[[Avance], None]


# --------------------------------------------------------------------------
# Errores
# --------------------------------------------------------------------------

class ErrorEsperado(Exception):
    """
    Condicion prevista, con mensaje accionable para el usuario.

    Quien la captura muestra str(e) y no vuelca la traza al registro. Las
    excepciones que no derivan de esta si dejan traza completa, porque
    indican un fallo que no estaba contemplado.
    """


class Cancelado(Exception):
    """El usuario interrumpio la operacion."""


class ErrorVideo(ErrorEsperado):
    """El video no se pudo obtener o no sirve como fuente."""


class ErrorCookies(ErrorEsperado):
    """La sesion de YouTube no se pudo autenticar."""


class ErrorDependencia(ErrorEsperado):
    """Falta un componente externo: ffmpeg, demucs o el modulo comun."""


class ErrorAudio(ErrorEsperado):
    """El audio no se pudo leer, convertir o recortar."""


# --------------------------------------------------------------------------
# Ventanas
# --------------------------------------------------------------------------

@dataclass(slots=True, frozen=True)
class Ventana:
    """Un tramo del audio que se envia a Shazam como consulta unica."""

    indice: int
    inicio: float
    fin: float

    @property
    def duracion(self) -> float:
        return max(0.0, self.fin - self.inicio)

    @property
    def etiqueta(self) -> str:
        return f"{formatear_tiempo(self.inicio)}-{formatear_tiempo(self.fin)}"


# --------------------------------------------------------------------------
# Pistas y coincidencias
# --------------------------------------------------------------------------

_NO_ALFANUM = re.compile(r"[^a-z0-9]+")


def normalizar_texto(texto: str) -> str:
    """
    Version comparable de un titulo o nombre de artista.

    Quita tildes, signos y mayusculas para que 'Bohemian Rhapsody' y
    'bohemian rhapsody!' produzcan la misma clave. Se usa solo para
    deduplicar, nunca para mostrar.
    """
    plano = unicodedata.normalize("NFKD", texto)
    plano = "".join(c for c in plano if not unicodedata.combining(c))
    return _NO_ALFANUM.sub(" ", plano.lower()).strip()


@dataclass(slots=True)
class Pista:
    """Una cancion identificada, venga de Shazam o de la descripcion."""

    titulo: str
    artista: str
    id_shazam: str = ""
    album: str = ""
    anio: str = ""
    sello: str = ""
    genero: str = ""
    isrc: str = ""
    portada_url: str = ""
    url_shazam: str = ""
    enlaces: dict[str, str] = field(default_factory=dict)
    origen: Literal["shazam", "descripcion"] = "shazam"

    @property
    def clave(self) -> str:
        """
        Identificador para deduplicar entre ventanas.

        Shazam devuelve el mismo 'key' para la misma grabacion, asi que se
        prefiere. Las pistas leidas de la descripcion no lo tienen, y ahi
        se recae en el par artista/titulo normalizado.
        """
        if self.id_shazam:
            return f"shazam:{self.id_shazam}"
        return f"texto:{normalizar_texto(self.artista)}|{normalizar_texto(self.titulo)}"

    @property
    def etiqueta(self) -> str:
        """Texto que se copia al portapapeles."""
        if self.artista and self.titulo:
            return f"{self.artista} - {self.titulo}"
        return self.titulo or self.artista

    def a_dict(self) -> dict[str, Any]:
        return {
            "titulo": self.titulo,
            "artista": self.artista,
            "album": self.album,
            "anio": self.anio,
            "sello": self.sello,
            "genero": self.genero,
            "isrc": self.isrc,
            "id_shazam": self.id_shazam,
            "portada": self.portada_url,
            "url_shazam": self.url_shazam,
            "enlaces": dict(self.enlaces),
            "origen": self.origen,
        }


@dataclass(slots=True)
class Coincidencia:
    """Una pista reconocida en una ventana concreta de una fuente."""

    pista: Pista
    ventana: Ventana
    fuente: Fuente


@dataclass(slots=True)
class PistaAgregada:
    """Una pista con el recuento de ventanas en que aparecio."""

    pista: Pista
    coincidencias: int
    segundos: list[float]
    fuentes: list[str]

    @property
    def segundos_texto(self) -> str:
        return formatear_segundos(self.segundos)

    @property
    def fuentes_texto(self) -> str:
        return ", ".join(NOMBRE_FUENTE.get(f, f) for f in self.fuentes)

    def a_dict(self) -> dict[str, Any]:
        return {
            "pista": self.pista.a_dict(),
            "coincidencias": self.coincidencias,
            "segundos": [round(s, 2) for s in self.segundos],
            "fuentes": list(self.fuentes),
        }


# --------------------------------------------------------------------------
# Metadatos del video
# --------------------------------------------------------------------------

@dataclass(slots=True)
class MetadatosVideo:
    """Lo que yt-dlp sabe del video antes de descargar el audio."""

    id: str
    url: str
    titulo: str = ""
    canal: str = ""
    descripcion: str = ""
    duracion_s: float = 0.0
    fecha_subida: str = ""
    pistas_declaradas: list[Pista] = field(default_factory=list)
    # True solo si yt-dlp entrego los campos track y artist. Lo que se lee
    # del texto libre de la descripcion nunca la activa.
    ficha_completa: bool = False

    def a_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "titulo": self.titulo,
            "canal": self.canal,
            "duracion_s": round(self.duracion_s, 2),
            "fecha_subida": self.fecha_subida,
            "pistas_declaradas": [p.a_dict() for p in self.pistas_declaradas],
        }


# --------------------------------------------------------------------------
# Resultado completo
# --------------------------------------------------------------------------

@dataclass(slots=True)
class Resultado:
    """Artefacto canonico. La interfaz, el JSON y la consola salen de aqui."""

    origen: str
    metadatos: MetadatosVideo | None = None
    pistas: list[PistaAgregada] = field(default_factory=list)
    fuente_resuelta: str | None = None
    ventanas_consultadas: int = 0
    duracion_s: float = 0.0
    desde_descripcion: bool = False
    generado: str = ""

    def __post_init__(self) -> None:
        if not self.generado:
            self.generado = datetime.now(timezone.utc).isoformat(timespec="seconds")

    @property
    def hay_pistas(self) -> bool:
        return bool(self.pistas)

    @property
    def identificada(self) -> bool:
        """
        Indica si alguna pista esta respaldada por Shazam o por la ficha.

        Las candidatas leidas de la descripcion llevan cero coincidencias:
        se muestran, pero no cuentan como identificacion.
        """
        return self.desde_descripcion or any(
            p.coincidencias > 0 for p in self.pistas
        )

    @property
    def mejor(self) -> PistaAgregada | None:
        return self.pistas[0] if self.pistas else None

    def a_dict(self) -> dict[str, Any]:
        return {
            "formato": VERSION_FORMATO,
            "generado": self.generado,
            "origen": self.origen,
            "video": self.metadatos.a_dict() if self.metadatos else None,
            "fuente_resuelta": self.fuente_resuelta,
            "desde_descripcion": self.desde_descripcion,
            "identificada": self.identificada,
            "ventanas_consultadas": self.ventanas_consultadas,
            "duracion_analisis_s": round(self.duracion_s, 2),
            "pistas": [p.a_dict() for p in self.pistas],
        }

    def a_json(self, indent: int = 2) -> str:
        return json.dumps(self.a_dict(), ensure_ascii=False, indent=indent)
