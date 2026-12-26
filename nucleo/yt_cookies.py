"""
Inyeccion de cookies de YouTube en las opciones de yt-dlp.

YouTube fuerza streaming SABR en los clientes sin autenticar, lo que hace
que yt-dlp recaiga en el cliente android_vr y reciba HTTP 403 Forbidden. La
unica via fiable es aportar cookies de una sesion autenticada.

El programa usa yt-dlp como biblioteca (yt_dlp.YoutubeDL), por lo que no
lee ~/.config/yt-dlp/config y la opcion debe inyectarse en cada diccionario
de opciones.

Este modulo vivia en el paquete comun del repositorio, fuera de esta
carpeta, y al perderse dejo al programa sin acceso a YouTube. Ahora forma
parte del programa.

Uso:
    from .yt_cookies import aplicar_cookies

    with yt_dlp.YoutubeDL(aplicar_cookies(opciones)) as ydl:
        ...

Para desactivar la inyeccion sin tocar el codigo:
    YTDLP_SIN_COOKIES=1 uv run cli.py
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

ARCHIVO_COOKIES: Path = Path.home() / ".config" / "yt-dlp" / "cookies.txt"

# Navegadores de los que yt-dlp sabe leer la sesion en Linux. El primero es
# el predeterminado.
NAVEGADORES: tuple[str, ...] = (
    "brave", "firefox", "chromium", "chrome", "edge", "vivaldi", "opera",
)

CLAVES_COOKIES: tuple[str, ...] = ("cookiefile", "cookiesfrombrowser")


def aplicar_cookies(
    opciones: dict[str, Any], navegador: str = NAVEGADORES[0]
) -> dict[str, Any]:
    """
    Devuelve una copia de las opciones con la fuente de cookies agregada.

    Prioriza el archivo exportado ~/.config/yt-dlp/cookies.txt. Si no
    existe, recurre al navegador indicado mediante 'cookiesfrombrowser', que
    yt-dlp espera como tupla aunque solo lleve el nombre del navegador.

    No modifica el diccionario recibido. Si las opciones ya traen una fuente
    de cookies propia, se respeta y se devuelven sin cambios. Con la
    variable de entorno YTDLP_SIN_COOKIES=1 no se inyecta nada.

    Args:
        opciones: diccionario de opciones destinado a yt_dlp.YoutubeDL.
        navegador: uno de NAVEGADORES, con la sesion de YouTube iniciada.

    Returns:
        Una copia del diccionario, con 'cookiefile' o 'cookiesfrombrowser'
        agregado segun corresponda.
    """
    resultado = dict(opciones)
    resultado["remote_components"] = ["ejs:github"]

    if os.environ.get("YTDLP_SIN_COOKIES") == "1":
        return resultado

    if any(clave in resultado for clave in CLAVES_COOKIES):
        return resultado

    if ARCHIVO_COOKIES.is_file():
        resultado["cookiefile"] = str(ARCHIVO_COOKIES)
    else:
        resultado["cookiesfrombrowser"] = (navegador,)

    return resultado
