"""
Separacion de voz e instrumental con Demucs.

Demucs se ejecuta como subproceso del mismo interprete
(python -m demucs) y no como llamada en proceso. Son dos ventajas
concretas: se puede leer el porcentaje que imprime para alimentar la
barra de progreso, y se puede matar el proceso para cancelar, cosa
imposible una vez que la separacion entro en el bucle de torch.

El resultado se guarda en la cache por clave de fuente y modelo, de modo
que reintentar con otros parametros de ventana no vuelva a separar.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Literal

from . import config
from .modelos import (
    Avance,
    Cancelado,
    ErrorDependencia,
    ErrorEsperado,
    FuncionProgreso,
)

log = logging.getLogger(__name__)

STEMS = ("vocals", "no_vocals")

# Demucs imprime su avance como ' 42%|####  | ...' sobre la misma linea.
_PORCENTAJE = re.compile(rb"(\d{1,3})%\|")

_SENALES_MEMORIA = (
    "out of memory",
    "cuda error",
    "cublas",
    "no kernel image",
    "cuda out of memory",
)

MENSAJE_SIN_DEMUCS = (
    "No se encontro Demucs en el entorno.\n"
    "Instalelo con: uv add demucs"
)


def dispositivo(forzar_cpu: bool = False) -> Literal["cuda", "cpu"]:
    """
    Elige entre GPU y CPU.

    La importacion de torch se hace aqui dentro porque arrastra medio
    gigabyte de bibliotecas y no tiene sentido pagarla cuando el audio se
    resuelve en el intento directo, sin separar nada.
    """
    if forzar_cpu:
        log.info("Separacion forzada a CPU por configuracion.")
        return "cpu"

    try:
        import torch
    except ImportError:
        log.warning("torch no esta disponible. Se usara la CPU.")
        return "cpu"

    if torch.cuda.is_available():
        try:
            nombre = torch.cuda.get_device_name(0)
        except Exception:  # pragma: no cover - depende del controlador
            nombre = "GPU"
        log.info("CUDA disponible: %s", nombre)
        return "cuda"

    log.info("CUDA no esta disponible. Se usara la CPU, que sera mas lenta.")
    return "cpu"


def comprobar_demucs() -> None:
    """Falla con instrucciones si Demucs no esta instalado."""
    try:
        import demucs  # noqa: F401
    except ImportError as e:
        raise ErrorDependencia(MENSAJE_SIN_DEMUCS) from e


def stems_en_cache(clave: str, modelo: str) -> dict[str, Path] | None:
    """Devuelve los stems ya separados de esta fuente, si estan completos."""
    directorio = config.ruta_stems_cache(clave, modelo)
    encontrados: dict[str, Path] = {}
    for stem in STEMS:
        archivo = directorio / f"{stem}.wav"
        if archivo.is_file() and archivo.stat().st_size > 0:
            encontrados[stem] = archivo
    return encontrados if len(encontrados) == len(STEMS) else None


def _recolectar(salida: Path, destino: Path) -> dict[str, Path]:
    """
    Mueve los stems que dejo Demucs a la raiz del directorio de cache.

    Demucs anida la salida en <modelo>/<nombre de pista>/, y esa ruta
    depende del nombre del archivo de entrada. Aplanarla deja una
    estructura estable para la cache.
    """
    encontrados: dict[str, Path] = {}
    for stem in STEMS:
        candidatos = sorted(salida.rglob(f"{stem}.wav"))
        if not candidatos:
            continue
        final = destino / f"{stem}.wav"
        # move y no replace: la cache y el temporal pueden estar en sistemas
        # de archivos distintos, y replace fallaria con EXDEV.
        shutil.move(str(candidatos[0]), str(final))
        encontrados[stem] = final
    return encontrados


def _ejecutar_demucs(
    audio: Path,
    salida: Path,
    modelo: str,
    disp: str,
    progreso: FuncionProgreso | None,
    cancelado: threading.Event | None,
) -> None:
    """Lanza el subproceso y traduce su avance y sus fallos."""
    orden = [
        sys.executable, "-m", "demucs",
        "--two-stems=vocals",
        "-n", modelo,
        "-d", disp,
        "-o", str(salida),
        str(audio),
    ]
    log.info("Separando con Demucs (%s, %s)", modelo, disp)
    log.debug("Ejecutando: %s", " ".join(orden))

    entorno = dict(os.environ)
    # Sin esto, tqdm decide que no hay terminal y no emite porcentajes.
    entorno["PYTHONUNBUFFERED"] = "1"

    proceso = subprocess.Popen(
        orden,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        env=entorno,
    )

    ultimas: list[bytes] = []
    ultimo_porcentaje = -1

    def leer() -> None:
        nonlocal ultimo_porcentaje
        flujo = proceso.stderr
        if flujo is None:
            return
        bloque = b""
        while True:
            trozo = flujo.read(64)
            if not trozo:
                break
            bloque += trozo
            # tqdm reescribe la misma linea con retorno de carro.
            partes = re.split(rb"[\r\n]", bloque)
            bloque = partes.pop()
            for parte in partes:
                if not parte.strip():
                    continue
                ultimas.append(parte)
                del ultimas[:-20]
                encontrado = _PORCENTAJE.search(parte)
                if encontrado and progreso:
                    valor = int(encontrado.group(1))
                    if valor != ultimo_porcentaje:
                        ultimo_porcentaje = valor
                        progreso(
                            Avance(
                                "separacion",
                                valor / 100,
                                f"Separando voz e instrumental ({disp})",
                            )
                        )
                else:
                    log.debug("demucs: %s", parte.decode("utf-8", "replace"))

    lector = threading.Thread(target=leer, name="demucs-stderr", daemon=True)
    lector.start()

    while proceso.poll() is None:
        if cancelado is not None and cancelado.is_set():
            proceso.terminate()
            try:
                proceso.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover
                proceso.kill()
            raise Cancelado()
        time.sleep(0.2)

    lector.join(timeout=5)

    if proceso.returncode != 0:
        texto = b"\n".join(ultimas).decode("utf-8", "replace")
        log.debug("Salida de Demucs:\n%s", texto)
        bajo = texto.lower()
        if any(s in bajo for s in _SENALES_MEMORIA):
            raise _ErrorGPU(texto)
        resumen = texto.strip().splitlines()
        raise ErrorEsperado(
            "Demucs no pudo separar el audio: "
            + (resumen[-1] if resumen else f"codigo {proceso.returncode}")
        )


class _ErrorGPU(Exception):
    """Fallo atribuible a la GPU. Interno: se reintenta en CPU."""


def separar(
    audio: Path,
    clave: str,
    modelo: str = "htdemucs",
    forzar_cpu: bool = False,
    progreso: FuncionProgreso | None = None,
    cancelado: threading.Event | None = None,
    usar_cache: bool = True,
) -> dict[str, Path]:
    """
    Separa el audio en voces e instrumental y devuelve las rutas.

    La clave identifica la fuente en la cache. Ante un fallo de memoria de
    la GPU se reintenta una vez en CPU, que es lento pero termina: con 8
    GiB de VRAM es un caso posible si el video es largo.
    """
    comprobar_demucs()

    destino = config.ruta_stems_cache(clave, modelo)

    if usar_cache:
        existentes = stems_en_cache(clave, modelo)
        if existentes:
            log.info("Stems recuperados de la cache: %s", destino)
            if progreso:
                progreso(Avance("separacion", 1.0, "Separacion ya presente en la cache"))
            return existentes

    disp = dispositivo(forzar_cpu)

    if progreso:
        progreso(Avance("separacion", 0.0, f"Preparando la separacion ({disp})"))

    with config.directorio_temporal(depuracion=False) as trabajo:
        try:
            _ejecutar_demucs(audio, trabajo, modelo, disp, progreso, cancelado)
        except _ErrorGPU as e:
            if disp == "cpu":
                raise ErrorEsperado(
                    "Demucs fallo durante la separacion. Revise el registro "
                    "para el detalle."
                ) from e
            log.warning(
                "La GPU fallo durante la separacion. Se reintenta en CPU."
            )
            if progreso:
                progreso(
                    Avance("separacion", 0.0, "La GPU fallo. Reintentando en CPU")
                )
            _ejecutar_demucs(audio, trabajo, modelo, "cpu", progreso, cancelado)

        encontrados = _recolectar(trabajo, destino)

    if len(encontrados) < len(STEMS):
        raise ErrorEsperado(
            "La separacion termino sin producir los dos stems esperados."
        )

    if progreso:
        progreso(Avance("separacion", 1.0, "Separacion completada"))

    log.info("Stems disponibles en %s", destino)
    return encontrados
