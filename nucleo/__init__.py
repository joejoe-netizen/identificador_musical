"""
Nucleo del identificador musical.

Toda la logica vive aqui y es utilizable sin interfaz grafica: ningun
modulo de este paquete importa PySide6. cli.py y gui.py son dos clientes
del mismo nucleo.
"""

from __future__ import annotations

from .config import Ajustes, cargar_ajustes, configurar_logging, guardar_ajustes
from .modelos import (
    Avance,
    Cancelado,
    Coincidencia,
    ErrorAudio,
    ErrorCookies,
    ErrorDependencia,
    ErrorEsperado,
    ErrorVideo,
    MetadatosVideo,
    Pista,
    PistaAgregada,
    Resultado,
    Ventana,
)

__all__ = [
    "Ajustes",
    "Avance",
    "Cancelado",
    "Coincidencia",
    "ErrorAudio",
    "ErrorCookies",
    "ErrorDependencia",
    "ErrorEsperado",
    "ErrorVideo",
    "MetadatosVideo",
    "Pista",
    "PistaAgregada",
    "Resultado",
    "Ventana",
    "cargar_ajustes",
    "configurar_logging",
    "guardar_ajustes",
]

__version__ = "0.1.0"
