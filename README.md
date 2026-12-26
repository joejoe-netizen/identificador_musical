# identificador_musical

Identifica la musica de fondo de un video, tipicamente un Short de
YouTube, cuando una persona habla encima de la pista y eso impide que
Shazam la reconozca de forma directa.

## Como trabaja

El analisis es escalonado, de menor a mayor costo, y se detiene en cuanto
una etapa resuelve la identificacion:

1. **Ficha musical del video.** yt-dlp expone los campos que YouTube
   completa cuando su sistema de derechos reconoce la cancion. Si estan
   el titulo y el artista, no se descarga ni se procesa nada. Lo que
   parezca una cancion en el texto libre de la descripcion solo se lista
   al final como candidata sin confirmar, y nunca detiene el analisis.
2. **Audio original.** Se trocea en ventanas solapadas y se consultan a
   Shazam. Si el hablante deja pausas, aqui ya suele haber coincidencia.
3. **Pista instrumental.** Demucs separa voz e instrumental
   (`--two-stems=vocals`) y se reintenta sobre el stem `no_vocals`.
4. **Pista de voces.** Si la cancion de fondo es cantada, su melodia
   principal quedo en el stem `vocals` junto con la voz del hablante, de
   modo que tambien se consulta.

Los resultados de todas las ventanas se agrupan por pista, se deduplican y
se ordenan por numero de ventanas coincidentes.

El muestreo es por ventanas solapadas: 10 segundos de largo con paso de 5
por defecto, de manera que cada instante del audio cae dentro de dos
consultas distintas. La ventana no puede pasar de 10 segundos: con 12
Shazam llega a confundir la cancion y desde 15 no reconoce nada, asi que
un valor mayor se reduce a 10.

Cada etapa se da por resuelta con dos ventanas coincidentes, o con una si
el audio es tan corto que solo produce una.

## Requisitos

- Python 3.13 y `uv`.
- FFmpeg completo en el sistema (repositorio Packman en openSUSE).
- Opcional: GPU con CUDA. Sin ella la separacion corre en CPU, mas lenta.
- Un navegador con la sesion de YouTube iniciada (ver mas abajo).

## Instalacion

```bash
cd ~/Desktop/Python/identificador_musical
uv sync
```

## Uso

Interfaz grafica:

```bash
uv run gui.py
```

Consola:

```bash
uv run cli.py https://www.youtube.com/shorts/XXXXXXXXXXX
uv run cli.py video.mp4 --ventana 8 --paso 4 --desde 30 --hasta 90
uv run cli.py URL --json | jq '.pistas[0].pista.etiqueta'
uv run cli.py --limpiar-cache todo
```

Codigos de salida: `0` identificado, `1` sin coincidencias (aunque haya
candidatas sin confirmar) o error previsto, `2` interrumpido, `3` error inesperado.

## Sesion de YouTube

YouTube rechaza muchas descargas anonimas, de modo que se usan las cookies
de una sesion iniciada, por este orden:

1. `~/.config/yt-dlp/cookies.txt`, si existe.
2. El navegador elegido en Opciones, o con `--navegador` en consola. Por
   defecto, Brave; tambien firefox, chromium, chrome, edge, vivaldi y opera.

Con `YTDLP_SIN_COOKIES=1` no se usa ninguna. YouTube cambia a menudo; si
dejan de funcionar todos los videos, actualice yt-dlp:

```bash
uv lock --upgrade-package yt-dlp && uv sync
```

## Opciones utiles

| Opcion | Para que sirve |
| --- | --- |
| `--ventana` | Largo de cada consulta, de 3 a 10 segundos. |
| `--paso` | Un paso menor da mas intentos. Suba tambien `--max-ventanas`. |
| `--desde` / `--hasta` | Analiza solo un tramo del video. |
| `--max-ventanas` | Tope de consultas por etapa, repartidas por todo el tramo. |
| `--forzar-separacion` | Separa desde el inicio, sin probar el audio original. |
| `--navegador` | De que navegador se toma la sesion de YouTube. |
| `--cpu` | Evita la GPU en la separacion. |
| `--sin-cache` | Vuelve a descargar y a separar. |

## Archivos que crea

- `~/.config/identificador_musical/config.toml`: configuracion, creada en
  el primer arranque con los valores por defecto.
- `~/.cache/identificador_musical/audio/`: audio descargado por video.
- `~/.cache/identificador_musical/stems/`: separaciones por video y modelo.
- `~/.cache/identificador_musical/registro/`: registro rotativo.

La cache es lo que permite reintentar con otros parametros de ventana sin
volver a descargar ni a separar. Se limpia desde el menu Herramientas de
la ventana o con `--limpiar-cache`.

## Estructura

```
nucleo/          logica, sin ninguna dependencia de PySide6
  modelos.py     dataclasses, errores y tipos de progreso
  config.py      rutas, TOML, cache, registro
  yt_cookies.py  sesion de YouTube para yt-dlp
  descarga.py    yt-dlp, metadatos y ficha musical del video
  audio.py       ffmpeg: duracion, normalizacion y ventanas
  separacion.py  Demucs, eleccion de CUDA o CPU
  reconocimiento.py  shazamio, parseo, agregacion y ranking
  flujo.py       orquestacion de las cuatro etapas
gui.py           ventana unica en PySide6
cli.py           misma funcionalidad con argparse
tests/           pruebas de las funciones puras, sin red
```

## Pruebas

```bash
uv run pytest
```

Cubren el calculo de ventanas, la agregacion y el ranking de
coincidencias, el parseo de la respuesta de Shazam desde un JSON de
ejemplo y la lectura de la ficha musical del video. Ninguna depende de la
red.

## Problemas frecuentes

- **"No se pudieron leer las cookies"**: el navegador elegido no esta
  instalado o tiene su base de datos bloqueada. Cierrelo, elija otro o
  exporte las cookies a `~/.config/yt-dlp/cookies.txt`.
- **"YouTube exige una sesion valida"**: inicie sesion en YouTube con el
  navegador elegido, o elija el que ya la tenga.
- **"YouTube rechazo la sesion"**: caducaron las cookies de `cookies.txt`.
  Vuelva a exportarlas o borre el archivo.
- **Sin coincidencias**: acote el rango al tramo donde la musica se oye
  mas limpia, o use un `--paso` menor junto con un `--max-ventanas` mayor.
