"""
Reconocimiento con Shazam y agregacion de los resultados.

El nucleo del modulo es sincrono hacia afuera: reconocer_ventanas() abre
su propio bucle de asyncio y lo cierra antes de volver. Asi la interfaz
puede llamarlo desde su hilo trabajador sin que el bucle se cruce con el
de Qt, y la consola puede usarlo sin saber que hay asyncio por debajo.

El parseo de la respuesta y la agregacion son funciones puras, y son las
que cubren las pruebas.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .config import VENTANA_MAXIMA_S
from .modelos import (
    Avance,
    Cancelado,
    Coincidencia,
    ErrorEsperado,
    FuncionProgreso,
    Pista,
    PistaAgregada,
    Ventana,
    normalizar_texto,
)

log = logging.getLogger(__name__)


@dataclass(slots=True)
class OpcionesReconocimiento:
    """Ritmo de las consultas y tolerancia a fallos de red."""

    retardo_s: float = 1.0
    reintentos: int = 3
    retroceso_base_s: float = 2.0
    min_coincidencias_corte: int = 2


# --------------------------------------------------------------------------
# Parseo de la respuesta
# --------------------------------------------------------------------------

# Etiquetas de los metadatos de la seccion SONG, tal como las devuelve la
# API en espanol y en ingles.
_ETIQUETAS = {
    "album": "album",
    "álbum": "album",
    "label": "sello",
    "sello": "sello",
    "discografica": "sello",
    "released": "anio",
    "publicado": "anio",
    "lanzamiento": "anio",
}


def _metadatos_cancion(pista: Mapping[str, Any]) -> dict[str, str]:
    """Extrae album, sello y anio de la seccion SONG."""
    reunido: dict[str, str] = {}
    for seccion in pista.get("sections") or []:
        if not isinstance(seccion, Mapping) or seccion.get("type") != "SONG":
            continue
        for entrada in seccion.get("metadata") or []:
            if not isinstance(entrada, Mapping):
                continue
            titulo = str(entrada.get("title") or "").strip().lower()
            campo = _ETIQUETAS.get(titulo)
            if campo and entrada.get("text"):
                reunido.setdefault(campo, str(entrada["text"]).strip())
    return reunido


def _enlaces(pista: Mapping[str, Any]) -> dict[str, str]:
    """
    Reune los enlaces externos que trae la respuesta.

    Solo se conservan direcciones http, no los esquemas propios de cada
    aplicacion (spotify:, musics:), que no sirven para abrir en el
    navegador.
    """
    salida: dict[str, str] = {}

    def agregar(nombre: str, uri: Any) -> None:
        if not isinstance(uri, str) or not uri.startswith("http"):
            return
        salida.setdefault(nombre.strip().title(), uri)

    hub = pista.get("hub")
    if isinstance(hub, Mapping):
        for opcion in hub.get("options") or []:
            if not isinstance(opcion, Mapping):
                continue
            nombre = str(opcion.get("caption") or hub.get("displayname") or "Enlace")
            for accion in opcion.get("actions") or []:
                if isinstance(accion, Mapping):
                    agregar(nombre, accion.get("uri"))
        for proveedor in hub.get("providers") or []:
            if not isinstance(proveedor, Mapping):
                continue
            nombre = str(proveedor.get("type") or proveedor.get("caption") or "Enlace")
            for accion in proveedor.get("actions") or []:
                if isinstance(accion, Mapping):
                    agregar(nombre, accion.get("uri"))

    for clave in ("youtubeurl", "artisturl"):
        valor = pista.get(clave)
        if isinstance(valor, str):
            agregar(clave.replace("url", ""), valor)

    return salida


def pista_desde_respuesta(datos: Mapping[str, Any]) -> Pista | None:
    """
    Convierte la respuesta de Shazam en una Pista.

    Acepta tanto la respuesta completa como el subdiccionario 'track'.
    Devuelve None cuando no hubo coincidencia, que es el caso mas comun:
    una respuesta sin 'track' o con 'matches' vacio.

    Funcion pura. No toca la red ni el disco.
    """
    if not isinstance(datos, Mapping):
        return None

    bruto = datos.get("track")
    pista = bruto if isinstance(bruto, Mapping) else datos

    titulo = str(pista.get("title") or "").strip()
    artista = str(pista.get("subtitle") or "").strip()
    if not titulo and not artista:
        return None

    # Una respuesta con track pero sin matches es una coincidencia debil
    # que la propia API no respalda.
    if "track" in datos and not datos.get("matches"):
        log.debug("Respuesta con pista pero sin coincidencias confirmadas.")

    extra = _metadatos_cancion(pista)

    imagenes = pista.get("images")
    portada = ""
    if isinstance(imagenes, Mapping):
        for clave in ("coverarthq", "coverart", "background"):
            valor = imagenes.get(clave)
            if isinstance(valor, str) and valor:
                portada = valor
                break

    url = pista.get("url")
    if not isinstance(url, str) or not url:
        compartir = pista.get("share")
        url = compartir.get("href") if isinstance(compartir, Mapping) else ""
    if not isinstance(url, str):
        url = ""

    generos = pista.get("genres")
    genero = ""
    if isinstance(generos, Mapping):
        genero = str(generos.get("primary") or "")

    return Pista(
        titulo=titulo,
        artista=artista,
        id_shazam=str(pista.get("key") or ""),
        album=extra.get("album", ""),
        anio=extra.get("anio", ""),
        sello=extra.get("sello", ""),
        genero=genero,
        isrc=str(pista.get("isrc") or ""),
        portada_url=portada,
        url_shazam=url,
        enlaces=_enlaces(pista),
        origen="shazam",
    )


# --------------------------------------------------------------------------
# Agregacion y ranking
# --------------------------------------------------------------------------

def agregar(coincidencias: Sequence[Coincidencia]) -> list[PistaAgregada]:
    """
    Agrupa por pista, deduplica y ordena por numero de ventanas.

    El criterio de orden es el recuento de ventanas, y ante empate gana la
    que aparecio antes en el audio: en un video corto, la musica que suena
    desde el principio es mas probable que sea la de fondo y no un corte
    incidental.

    Funcion pura.
    """
    grupos: dict[str, PistaAgregada] = {}

    for coincidencia in coincidencias:
        clave = coincidencia.pista.clave
        existente = grupos.get(clave)
        if existente is None:
            grupos[clave] = PistaAgregada(
                pista=coincidencia.pista,
                coincidencias=1,
                segundos=[coincidencia.ventana.inicio],
                fuentes=[coincidencia.fuente],
            )
            continue

        existente.coincidencias += 1
        if coincidencia.ventana.inicio not in existente.segundos:
            existente.segundos.append(coincidencia.ventana.inicio)
        if coincidencia.fuente not in existente.fuentes:
            existente.fuentes.append(coincidencia.fuente)
        # Una respuesta posterior puede traer metadatos que faltaban en la
        # primera, sin que cambie la pista.
        _completar(existente.pista, coincidencia.pista)

    for agregada in grupos.values():
        agregada.segundos.sort()

    return sorted(
        grupos.values(),
        key=lambda a: (-a.coincidencias, a.segundos[0] if a.segundos else 0.0),
    )


def _completar(destino: Pista, origen: Pista) -> None:
    """Rellena los campos vacios de una pista con los de otra igual."""
    for campo in (
        "album", "anio", "sello", "genero", "isrc",
        "portada_url", "url_shazam", "id_shazam",
    ):
        if not getattr(destino, campo) and getattr(origen, campo):
            setattr(destino, campo, getattr(origen, campo))
    for nombre, uri in origen.enlaces.items():
        destino.enlaces.setdefault(nombre, uri)


def fusionar(*grupos: Sequence[PistaAgregada]) -> list[PistaAgregada]:
    """
    Une listas ya agregadas, sumando recuentos de la misma pista.

    Se usa para juntar lo que aporto cada fuente (original, instrumental y
    voces) en una sola tabla.

    Funcion pura.
    """
    unido: dict[str, PistaAgregada] = {}

    for grupo in grupos:
        for agregada in grupo:
            clave = agregada.pista.clave
            existente = unido.get(clave)
            if existente is None:
                unido[clave] = PistaAgregada(
                    pista=agregada.pista,
                    coincidencias=agregada.coincidencias,
                    segundos=list(agregada.segundos),
                    fuentes=list(agregada.fuentes),
                )
                continue
            existente.coincidencias += agregada.coincidencias
            for segundo in agregada.segundos:
                if segundo not in existente.segundos:
                    existente.segundos.append(segundo)
            for fuente in agregada.fuentes:
                if fuente not in existente.fuentes:
                    existente.fuentes.append(fuente)
            _completar(existente.pista, agregada.pista)

    for agregada in unido.values():
        agregada.segundos.sort()

    return sorted(
        unido.values(),
        key=lambda a: (-a.coincidencias, a.segundos[0] if a.segundos else 0.0),
    )


def hay_suficiente(pistas: Sequence[PistaAgregada], minimo: int) -> bool:
    """Indica si ya se puede parar sin gastar mas etapas."""
    return bool(pistas) and pistas[0].coincidencias >= minimo


def umbral_corte(minimo: int, ventanas: int) -> int:
    """
    Coincidencias que bastan para parar, segun las ventanas disponibles.

    Un audio corto produce una sola ventana. Exigirle dos coincidencias lo
    mandaria siempre a la separacion, aunque ya estuviera identificado.
    """
    return max(1, min(minimo, ventanas))


def incorporar_candidatas(
    pistas: Sequence[PistaAgregada], candidatas: Sequence[PistaAgregada]
) -> list[PistaAgregada]:
    """
    Agrega al final las pistas leidas del texto libre de la descripcion.

    No suman coincidencias ni alteran el orden de lo que hallo Shazam. Si
    una nombra la misma cancion que ya esta en la lista, en cualquier orden
    de titulo y artista, solo se anota la descripcion como fuente.

    Funcion pura.
    """
    def nombres(p: Pista) -> frozenset[str]:
        # Shazam agrega sufijos como '(2022 Remaster)' al titulo.
        sin_sufijo = (
            re.sub(r"[(\[].*?[)\]]", " ", texto) for texto in (p.titulo, p.artista)
        )
        return frozenset(normalizar_texto(texto) for texto in sin_sufijo)

    salida = [
        replace(p, segundos=list(p.segundos), fuentes=list(p.fuentes))
        for p in pistas
    ]
    for candidata in candidatas:
        igual = next(
            (p for p in salida if nombres(p.pista) == nombres(candidata.pista)),
            None,
        )
        if igual is None:
            salida.append(
                replace(candidata, coincidencias=0, segundos=[])
            )
        elif "descripcion" not in igual.fuentes:
            igual.fuentes.append("descripcion")
    return salida


# --------------------------------------------------------------------------
# Consulta a Shazam
# --------------------------------------------------------------------------

def _errores_de_red() -> tuple[type[BaseException], ...]:
    """
    Excepciones que justifican reintentar.

    Se arman en tiempo de ejecucion porque importar aiohttp y shazamio
    arriba encarece el arranque de la consola sin necesidad.
    """
    candidatas: list[type[BaseException]] = [OSError, asyncio.TimeoutError]
    try:
        import aiohttp

        candidatas.append(aiohttp.ClientError)
    except ImportError:  # pragma: no cover
        pass
    try:
        from shazamio.exceptions import FailedDecodeJson

        candidatas.append(FailedDecodeJson)
    except ImportError:  # pragma: no cover
        pass
    return tuple(candidatas)


def segundos_de_huella(ventanas: Sequence[Ventana]) -> int:
    """
    Largo del tramo que shazamio debe convertir en huella.

    Por defecto toma solo los 10 segundos centrales de cada archivo y
    descarta el resto sin avisar. Aqui se le pide la ventana entera, sin
    pasar del maximo que Shazam reconoce.

    Funcion pura.
    """
    mas_larga = max((v.duracion for v in ventanas), default=0.0)
    return max(1, math.ceil(min(mas_larga, VENTANA_MAXIMA_S)))


async def _consultar(
    shazam: Any,
    ruta: Path,
    opciones: OpcionesReconocimiento,
    reintentables: tuple[type[BaseException], ...],
) -> dict[str, Any] | None:
    """
    Una consulta, con reintentos y retroceso exponencial.

    Devuelve None si tras agotar los reintentos el fallo persiste: una
    ventana perdida no debe tumbar el analisis completo.
    """
    for intento in range(opciones.reintentos + 1):
        try:
            return await shazam.recognize(str(ruta))
        except reintentables as e:
            if intento >= opciones.reintentos:
                log.warning(
                    "Se agotaron los reintentos para %s: %s", ruta.name, e
                )
                return None
            espera = opciones.retroceso_base_s * (2**intento)
            log.info(
                "Fallo de red en %s (%s). Reintento en %.0f s.",
                ruta.name,
                type(e).__name__,
                espera,
            )
            await asyncio.sleep(espera)
    return None


async def _reconocer(
    pares: Sequence[tuple[Ventana, Path]],
    fuente: str,
    opciones: OpcionesReconocimiento,
    progreso: FuncionProgreso | None,
    cancelado: threading.Event | None,
) -> tuple[list[Coincidencia], int]:
    """Recorre las ventanas en serie. Devuelve (coincidencias, fallos)."""
    from shazamio import Shazam

    shazam = Shazam(
        segment_duration_seconds=segundos_de_huella([v for v, _ in pares])
    )
    reintentables = _errores_de_red()
    resultados: list[Coincidencia] = []
    fallos = 0
    total = len(pares)

    for numero, (ventana, ruta) in enumerate(pares, start=1):
        if cancelado is not None and cancelado.is_set():
            raise Cancelado()

        if progreso:
            progreso(
                Avance(
                    "reconocimiento",
                    (numero - 1) / total if total else None,
                    f"Consultando ventana {numero} de {total}",
                    indice=numero,
                    total=total,
                )
            )

        respuesta = await _consultar(shazam, ruta, opciones, reintentables)
        if respuesta is None:
            fallos += 1
        else:
            pista = pista_desde_respuesta(respuesta)
            if pista:
                log.info(
                    "Ventana %s: %s", ventana.etiqueta, pista.etiqueta
                )
                resultados.append(Coincidencia(pista, ventana, fuente))
            else:
                log.debug("Ventana %s sin coincidencia.", ventana.etiqueta)

        # Retardo entre consultas para no gatillar limitacion de tasa. No
        # se aplica despues de la ultima, que solo alargaria la espera.
        if numero < total and opciones.retardo_s > 0:
            await asyncio.sleep(opciones.retardo_s)

    if progreso:
        progreso(
            Avance(
                "reconocimiento",
                1.0,
                f"Ventanas consultadas: {total}",
                indice=total,
                total=total,
            )
        )

    return resultados, fallos


def reconocer_ventanas(
    pares: Sequence[tuple[Ventana, Path]],
    fuente: str = "original",
    opciones: OpcionesReconocimiento | None = None,
    progreso: FuncionProgreso | None = None,
    cancelado: threading.Event | None = None,
) -> list[Coincidencia]:
    """
    Consulta a Shazam todas las ventanas de una fuente.

    Abre y cierra su propio bucle de asyncio, de modo que quien llama no
    necesita saber que la biblioteca es asincrona.
    """
    if not pares:
        return []

    ajustes = opciones or OpcionesReconocimiento()

    try:
        coincidencias, fallos = asyncio.run(
            _reconocer(pares, fuente, ajustes, progreso, cancelado)
        )
    except Cancelado:
        raise
    except ImportError as e:  # pragma: no cover - entorno incompleto
        raise ErrorEsperado(
            "No se pudo cargar shazamio. Reinstale las dependencias con "
            "uv sync."
        ) from e

    if fallos == len(pares):
        raise ErrorEsperado(
            "Ninguna consulta a Shazam llego a completarse. Revise su "
            "conexion a internet y vuelva a intentarlo."
        )
    if fallos:
        log.warning("%d de %d ventanas fallaron por red.", fallos, len(pares))

    return coincidencias
