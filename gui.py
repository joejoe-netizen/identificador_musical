#!/usr/bin/env python3
"""
Interfaz grafica del identificador musical.

Una sola ventana, sin pestanas. El trabajo pesado vive en un QThread que
se comunica por senales, de modo que la ventana nunca se congela y la
cancelacion es cooperativa: el hilo revisa un threading.Event entre
etapas y aborta en cuanto puede.

El bucle de asyncio que necesita shazamio se abre dentro de ese hilo
trabajador, nunca en el hilo de la interfaz, donde chocaria con el bucle
de eventos de Qt.

Uso:
    uv run gui.py
"""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    Qt,
    QThread,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QGuiApplication,
    QPalette,
    QPixmap,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from nucleo import config
from nucleo.config import Ajustes
from nucleo.flujo import MENSAJE_SIN_COINCIDENCIAS, Peticion, ejecutar
from nucleo.modelos import (
    Avance,
    Cancelado,
    ErrorEsperado,
    PistaAgregada,
    Resultado,
    formatear_duracion,
)
from nucleo.yt_cookies import NAVEGADORES

log = logging.getLogger("gui")

TITULO = "Identificador musical"

EXTENSIONES = (
    "Audio y video (*.mp4 *.mkv *.webm *.mov *.avi *.mp3 *.m4a *.opus "
    "*.ogg *.wav *.flac *.aac);;Todos los archivos (*)"
)

# Peso de cada fase en la barra de progreso general. La separacion es con
# diferencia la mas lenta, y el reparto refleja eso para que la barra no
# se quede parada en un tramo estrecho.
PESOS: dict[str, tuple[float, float]] = {
    "metadatos": (0.00, 0.05),
    "descarga": (0.05, 0.20),
    "audio": (0.20, 0.25),
    "separacion": (0.25, 0.60),
    "reconocimiento": (0.60, 1.00),
}

NOMBRE_FASE = {
    "metadatos": "Consultando el video",
    "descarga": "Descargando",
    "audio": "Preparando el audio",
    "separacion": "Separando",
    "reconocimiento": "Consultando a Shazam",
}


# --------------------------------------------------------------------------
# Puente entre logging y la interfaz
# --------------------------------------------------------------------------

class EmisorRegistro(QObject):
    """Portador de la senal: logging.Handler no puede heredar de QObject."""

    linea = Signal(str)


class HandlerQt(logging.Handler):
    """
    Handler que empuja cada registro al panel de la interfaz.

    La senal de Qt es segura entre hilos, asi que el nucleo puede registrar
    desde el hilo trabajador sin tocar widgets.
    """

    def __init__(self) -> None:
        super().__init__()
        self.emisor = EmisorRegistro()
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                                            datefmt="%H:%M:%S"))

    def emit(self, registro: logging.LogRecord) -> None:
        try:
            self.emisor.linea.emit(self.format(registro))
        except Exception:  # pragma: no cover - nunca debe tumbar el log
            self.handleError(registro)


# --------------------------------------------------------------------------
# Hilo trabajador
# --------------------------------------------------------------------------

class Trabajador(QThread):
    """
    Ejecuta un analisis completo fuera del hilo de la interfaz.

    Emite avance para la barra de progreso, terminado con el resultado, y
    fallo con un mensaje ya redactado para el usuario.
    """

    avance = Signal(object)
    terminado = Signal(object)
    fallo = Signal(str, bool)
    cancelado_por_usuario = Signal()

    def __init__(self, peticion: Peticion, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.peticion = peticion
        self.bandera = threading.Event()

    def cancelar(self) -> None:
        """Pide el corte. El nucleo lo atiende entre etapas."""
        self.bandera.set()

    def run(self) -> None:
        try:
            resultado = ejecutar(self.peticion, self.avance.emit, self.bandera)
        except Cancelado:
            self.cancelado_por_usuario.emit()
        except ErrorEsperado as e:
            # Condicion prevista: el mensaje ya explica que hacer.
            self.fallo.emit(str(e), False)
        except Exception:
            log.error("Error inesperado:\n%s", traceback.format_exc())
            self.fallo.emit(
                "Se produjo un error inesperado. El detalle completo quedo "
                f"en el registro:\n{config.ARCHIVO_REGISTRO}",
                True,
            )
        else:
            self.terminado.emit(resultado)


# --------------------------------------------------------------------------
# Seccion plegable
# --------------------------------------------------------------------------

class Plegable(QWidget):
    """Encabezado con flecha que muestra u oculta su contenido."""

    def __init__(self, titulo: str, abierto: bool = False) -> None:
        super().__init__()
        self.boton = QToolButton()
        self.boton.setText(titulo)
        self.boton.setCheckable(True)
        self.boton.setChecked(abierto)
        self.boton.setStyleSheet("QToolButton { border: none; font-weight: bold; }")
        self.boton.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.boton.setArrowType(
            Qt.ArrowType.DownArrow if abierto else Qt.ArrowType.RightArrow
        )
        self.boton.toggled.connect(self._alternar)

        self.contenido = QWidget()
        self.contenido.setVisible(abierto)

        disposicion = QVBoxLayout(self)
        disposicion.setContentsMargins(0, 0, 0, 0)
        disposicion.setSpacing(4)
        disposicion.addWidget(self.boton)
        disposicion.addWidget(self.contenido)

    def _alternar(self, abierto: bool) -> None:
        self.contenido.setVisible(abierto)
        self.boton.setArrowType(
            Qt.ArrowType.DownArrow if abierto else Qt.ArrowType.RightArrow
        )


# --------------------------------------------------------------------------
# Ventana principal
# --------------------------------------------------------------------------

class Ventana(QMainWindow):
    """Ventana unica del programa."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(TITULO)
        self.resize(1000, 760)
        self.setAcceptDrops(True)

        self.ajustes = config.cargar_ajustes()
        self.trabajador: Trabajador | None = None
        self.resultado: Resultado | None = None
        self.red = QNetworkAccessManager(self)
        self.peticion_portada: QNetworkReply | None = None

        self._construir()
        self._aplicar_ajustes(self.ajustes)
        self._instalar_registro()

    # -- Construccion ------------------------------------------------

    def _construir(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        raiz = QVBoxLayout(central)
        raiz.setContentsMargins(12, 12, 12, 12)
        raiz.setSpacing(10)

        raiz.addWidget(self._zona_fuente())
        raiz.addWidget(self._zona_opciones())
        raiz.addLayout(self._zona_acciones())
        raiz.addWidget(self._zona_progreso())
        raiz.addWidget(self._zona_resultados(), 1)
        raiz.addWidget(self._zona_detalle())
        raiz.addWidget(self._zona_registro())

        self.statusBar().showMessage("Listo.")
        self._menu()

    def _menu(self) -> None:
        menu = self.menuBar().addMenu("Herramientas")

        limpiar_todo = QAction("Limpiar toda la cache", self)
        limpiar_todo.triggered.connect(lambda: self._limpiar_cache("todo"))
        menu.addAction(limpiar_todo)

        limpiar_audio = QAction("Limpiar solo el audio descargado", self)
        limpiar_audio.triggered.connect(lambda: self._limpiar_cache("audio"))
        menu.addAction(limpiar_audio)

        limpiar_stems = QAction("Limpiar solo las separaciones", self)
        limpiar_stems.triggered.connect(lambda: self._limpiar_cache("stems"))
        menu.addAction(limpiar_stems)

        menu.addSeparator()

        guardar = QAction("Guardar las opciones actuales", self)
        guardar.triggered.connect(self._guardar_ajustes)
        menu.addAction(guardar)

        abrir_registro = QAction("Abrir el archivo de registro", self)
        abrir_registro.triggered.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(config.ARCHIVO_REGISTRO))
            )
        )
        menu.addAction(abrir_registro)

    def _zona_fuente(self) -> QWidget:
        grupo = QGroupBox("Fuente")
        disposicion = QVBoxLayout(grupo)

        fila = QHBoxLayout()
        self.campo_url = QLineEdit()
        self.campo_url.setPlaceholderText(
            "Direccion del video, o ruta de un archivo local"
        )
        self.campo_url.returnPressed.connect(self._iniciar)
        fila.addWidget(self.campo_url, 1)

        pegar = QPushButton("Pegar")
        pegar.setToolTip("Pega el contenido del portapapeles")
        pegar.clicked.connect(self._pegar)
        fila.addWidget(pegar)

        elegir = QPushButton("Archivo...")
        elegir.setToolTip("Selecciona un archivo de audio o video del disco")
        elegir.clicked.connect(self._elegir_archivo)
        fila.addWidget(elegir)

        disposicion.addLayout(fila)

        self.zona_soltar = QLabel(
            "Tambien puede arrastrar y soltar aqui un archivo de audio o video"
        )
        self.zona_soltar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zona_soltar.setFrameShape(QFrame.Shape.StyledPanel)
        self.zona_soltar.setMinimumHeight(56)
        self.zona_soltar.setObjectName("zonaSoltar")
        disposicion.addWidget(self.zona_soltar)

        return grupo

    def _zona_opciones(self) -> QWidget:
        plegable = Plegable("Opciones", abierto=False)
        rejilla = QGridLayout(plegable.contenido)
        rejilla.setContentsMargins(12, 4, 4, 4)

        def spin(minimo: float, maximo: float, paso: float, sufijo: str) -> QDoubleSpinBox:
            caja = QDoubleSpinBox()
            caja.setRange(minimo, maximo)
            caja.setSingleStep(paso)
            caja.setSuffix(sufijo)
            caja.setDecimals(1)
            return caja

        self.op_ventana = spin(3.0, config.VENTANA_MAXIMA_S, 1.0, " s")
        self.op_paso = spin(1.0, 60.0, 1.0, " s")
        self.op_desde = spin(0.0, 86400.0, 5.0, " s")
        self.op_hasta = spin(0.0, 86400.0, 5.0, " s")
        self.op_hasta.setSpecialValueText("hasta el final")

        self.op_max = QSpinBox()
        self.op_max.setRange(1, 200)

        self.op_modelo = QComboBox()
        self.op_modelo.addItems(config.MODELOS_DEMUCS)

        self.op_navegador = QComboBox()
        self.op_navegador.addItems(NAVEGADORES)

        self.op_forzar_separacion = QCheckBox(
            "Separar desde el inicio, sin probar el audio original"
        )
        self.op_cpu = QCheckBox("Forzar CPU en la separacion")
        self.op_descripcion = QCheckBox(
            "Aceptar la ficha musical declarada por el video"
        )
        self.op_cache = QCheckBox("Reutilizar la cache de audio y separaciones")
        self.op_depurar = QCheckBox("Conservar los archivos temporales")

        rejilla.addWidget(QLabel("Largo de ventana:"), 0, 0)
        rejilla.addWidget(self.op_ventana, 0, 1)
        rejilla.addWidget(QLabel("Paso entre ventanas:"), 0, 2)
        rejilla.addWidget(self.op_paso, 0, 3)

        rejilla.addWidget(QLabel("Analizar desde:"), 1, 0)
        rejilla.addWidget(self.op_desde, 1, 1)
        rejilla.addWidget(QLabel("Analizar hasta:"), 1, 2)
        rejilla.addWidget(self.op_hasta, 1, 3)

        rejilla.addWidget(QLabel("Maximo de consultas:"), 2, 0)
        rejilla.addWidget(self.op_max, 2, 1)
        rejilla.addWidget(QLabel("Modelo de separacion:"), 2, 2)
        rejilla.addWidget(self.op_modelo, 2, 3)

        rejilla.addWidget(QLabel("Usar la sesion de YouTube de:"), 3, 0)
        rejilla.addWidget(self.op_navegador, 3, 1)

        rejilla.addWidget(self.op_forzar_separacion, 4, 0, 1, 2)
        rejilla.addWidget(self.op_cpu, 4, 2, 1, 2)
        rejilla.addWidget(self.op_descripcion, 5, 0, 1, 2)
        rejilla.addWidget(self.op_cache, 5, 2, 1, 2)
        rejilla.addWidget(self.op_depurar, 6, 0, 1, 2)

        rejilla.setColumnStretch(1, 1)
        rejilla.setColumnStretch(3, 1)

        return plegable

    def _zona_acciones(self) -> QHBoxLayout:
        fila = QHBoxLayout()

        self.boton_ejecutar = QPushButton("Identificar")
        self.boton_ejecutar.setMinimumWidth(140)
        self.boton_ejecutar.setDefault(True)
        self.boton_ejecutar.clicked.connect(self._iniciar)

        self.boton_cancelar = QPushButton("Cancelar")
        self.boton_cancelar.setMinimumWidth(120)
        self.boton_cancelar.setEnabled(False)
        self.boton_cancelar.clicked.connect(self._cancelar)

        fila.addWidget(self.boton_ejecutar)
        fila.addWidget(self.boton_cancelar)
        fila.addStretch(1)
        return fila

    def _zona_progreso(self) -> QWidget:
        contenedor = QWidget()
        disposicion = QVBoxLayout(contenedor)
        disposicion.setContentsMargins(0, 0, 0, 0)
        disposicion.setSpacing(4)

        self.barra = QProgressBar()
        self.barra.setRange(0, 100)
        self.barra.setValue(0)
        self.barra.setTextVisible(True)

        self.etiqueta_etapa = QLabel("En espera.")
        self.etiqueta_etapa.setObjectName("etiquetaEtapa")

        disposicion.addWidget(self.barra)
        disposicion.addWidget(self.etiqueta_etapa)
        return contenedor

    def _zona_resultados(self) -> QWidget:
        grupo = QGroupBox("Resultados")
        disposicion = QVBoxLayout(grupo)

        self.tabla = QTableWidget(0, 6)
        self.tabla.setHorizontalHeaderLabels(
            ["Titulo", "Artista", "Album", "Anio", "Coincidencias", "Segundos"]
        )
        self.tabla.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.tabla.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.tabla.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabla.verticalHeader().setVisible(False)
        self.tabla.setAlternatingRowColors(True)
        self.tabla.itemSelectionChanged.connect(self._mostrar_detalle)

        cabecera = self.tabla.horizontalHeader()
        cabecera.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        cabecera.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        cabecera.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for columna in (3, 4, 5):
            cabecera.setSectionResizeMode(
                columna, QHeaderView.ResizeMode.ResizeToContents
            )

        disposicion.addWidget(self.tabla)
        return grupo

    def _zona_detalle(self) -> QWidget:
        self.grupo_detalle = QGroupBox("Pista seleccionada")
        disposicion = QHBoxLayout(self.grupo_detalle)

        self.portada = QLabel()
        self.portada.setFixedSize(128, 128)
        self.portada.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.portada.setFrameShape(QFrame.Shape.StyledPanel)
        self.portada.setText("Sin caratula")
        disposicion.addWidget(self.portada)

        derecha = QVBoxLayout()

        self.detalle_titulo = QLabel("-")
        fuente = QFont()
        fuente.setBold(True)
        fuente.setPointSize(fuente.pointSize() + 1)
        self.detalle_titulo.setFont(fuente)
        self.detalle_titulo.setWordWrap(True)

        self.detalle_datos = QLabel("Seleccione una fila para ver el detalle.")
        self.detalle_datos.setWordWrap(True)

        self.detalle_enlaces = QLabel()
        self.detalle_enlaces.setTextFormat(Qt.TextFormat.RichText)
        self.detalle_enlaces.setOpenExternalLinks(True)
        self.detalle_enlaces.setWordWrap(True)

        self.boton_copiar = QPushButton("Copiar artista - titulo")
        self.boton_copiar.setEnabled(False)
        self.boton_copiar.clicked.connect(self._copiar)
        self.boton_copiar.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )

        derecha.addWidget(self.detalle_titulo)
        derecha.addWidget(self.detalle_datos)
        derecha.addWidget(self.detalle_enlaces)
        derecha.addWidget(self.boton_copiar)
        derecha.addStretch(1)

        disposicion.addLayout(derecha, 1)
        return self.grupo_detalle

    def _zona_registro(self) -> QWidget:
        plegable = Plegable("Registro", abierto=False)
        disposicion = QVBoxLayout(plegable.contenido)
        disposicion.setContentsMargins(12, 4, 4, 4)

        self.panel_registro = QPlainTextEdit()
        self.panel_registro.setReadOnly(True)
        self.panel_registro.setMaximumBlockCount(2000)
        self.panel_registro.setMinimumHeight(160)
        fuente = QFont("monospace")
        fuente.setStyleHint(QFont.StyleHint.Monospace)
        self.panel_registro.setFont(fuente)

        disposicion.addWidget(self.panel_registro)
        return plegable

    # -- Registro ----------------------------------------------------

    def _instalar_registro(self) -> None:
        config.configurar_logging(
            nivel=self.ajustes.nivel_log, a_archivo=True, a_consola=False
        )
        self.handler = HandlerQt()
        self.handler.emisor.linea.connect(self.panel_registro.appendPlainText)
        logging.getLogger().addHandler(self.handler)
        log.info("Interfaz iniciada.")

    # -- Ajustes -----------------------------------------------------

    def _aplicar_ajustes(self, ajustes: Ajustes) -> None:
        self.op_ventana.setValue(ajustes.ventana_s)
        self.op_paso.setValue(ajustes.paso_s)
        self.op_desde.setValue(ajustes.desde_s)
        self.op_hasta.setValue(ajustes.hasta_s or 0.0)
        self.op_max.setValue(ajustes.max_ventanas)
        indice = self.op_modelo.findText(ajustes.modelo_demucs)
        self.op_modelo.setCurrentIndex(max(0, indice))
        indice = self.op_navegador.findText(ajustes.navegador_cookies)
        self.op_navegador.setCurrentIndex(max(0, indice))
        self.op_forzar_separacion.setChecked(ajustes.forzar_separacion)
        self.op_cpu.setChecked(ajustes.forzar_cpu)
        self.op_descripcion.setChecked(ajustes.usar_descripcion)
        self.op_cache.setChecked(ajustes.usar_cache)
        self.op_depurar.setChecked(ajustes.depuracion)

    def _leer_ajustes(self) -> Ajustes:
        hasta = self.op_hasta.value()
        return Ajustes(
            ventana_s=self.op_ventana.value(),
            paso_s=self.op_paso.value(),
            desde_s=self.op_desde.value(),
            # El valor cero de la casilla significa "hasta el final".
            hasta_s=hasta if hasta > 0 else None,
            max_ventanas=self.op_max.value(),
            forzar_separacion=self.op_forzar_separacion.isChecked(),
            forzar_cpu=self.op_cpu.isChecked(),
            modelo_demucs=self.op_modelo.currentText(),
            retardo_consulta_s=self.ajustes.retardo_consulta_s,
            reintentos=self.ajustes.reintentos,
            retroceso_base_s=self.ajustes.retroceso_base_s,
            min_coincidencias_corte=self.ajustes.min_coincidencias_corte,
            usar_descripcion=self.op_descripcion.isChecked(),
            navegador_cookies=self.op_navegador.currentText(),
            usar_cache=self.op_cache.isChecked(),
            depuracion=self.op_depurar.isChecked(),
            nivel_log="DEBUG" if self.op_depurar.isChecked() else "INFO",
        )

    def _guardar_ajustes(self) -> None:
        try:
            destino = config.guardar_ajustes(self._leer_ajustes().validar())
        except ErrorEsperado as e:
            QMessageBox.warning(self, TITULO, str(e))
            return
        except OSError as e:
            QMessageBox.warning(
                self, TITULO, f"No se pudieron guardar las opciones: {e}"
            )
            return
        self.statusBar().showMessage(f"Opciones guardadas en {destino}", 6000)

    def _limpiar_cache(self, que: str) -> None:
        """Pide confirmacion indicando cuanto espacio hay en juego."""
        tamanos = config.tamano_cache()
        secciones = ("audio", "stems") if que == "todo" else (que,)
        archivos = sum(tamanos[s][0] for s in secciones)
        octetos = sum(tamanos[s][1] for s in secciones)

        if not archivos:
            QMessageBox.information(self, TITULO, "La cache ya esta vacia.")
            return

        respuesta = QMessageBox.question(
            self,
            TITULO,
            f"Se borraran {archivos} archivos "
            f"({config.formatear_tamano(octetos)}).\n"
            "Habra que volver a descargar y a separar. Desea continuar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if respuesta != QMessageBox.StandardButton.Yes:
            return

        borrados, liberados = config.limpiar_cache(que)  # type: ignore[arg-type]
        self.statusBar().showMessage(
            f"Se liberaron {borrados} archivos "
            f"({config.formatear_tamano(liberados)}).",
            8000,
        )

    # -- Entrada de la fuente ----------------------------------------

    def _pegar(self) -> None:
        texto = QGuiApplication.clipboard().text().strip()
        if texto:
            self.campo_url.setText(texto)
        else:
            self.statusBar().showMessage("El portapapeles esta vacio.", 4000)

    def _elegir_archivo(self) -> None:
        ruta, _ = QFileDialog.getOpenFileName(
            self, "Seleccione un archivo de audio o video", str(Path.home()), EXTENSIONES
        )
        if ruta:
            self.campo_url.setText(ruta)

    def dragEnterEvent(self, evento: QDragEnterEvent) -> None:
        if evento.mimeData().hasUrls():
            evento.acceptProposedAction()
            self.zona_soltar.setProperty("activo", True)
            self._refrescar_estilo(self.zona_soltar)

    def dragLeaveEvent(self, evento) -> None:
        self.zona_soltar.setProperty("activo", False)
        self._refrescar_estilo(self.zona_soltar)

    def dropEvent(self, evento: QDropEvent) -> None:
        self.zona_soltar.setProperty("activo", False)
        self._refrescar_estilo(self.zona_soltar)

        for url in evento.mimeData().urls():
            if url.isLocalFile():
                self.campo_url.setText(url.toLocalFile())
                evento.acceptProposedAction()
                return
            # Un enlace arrastrado desde el navegador tambien sirve.
            self.campo_url.setText(url.toString())
            evento.acceptProposedAction()
            return

    @staticmethod
    def _refrescar_estilo(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    # -- Ejecucion ---------------------------------------------------

    def _iniciar(self) -> None:
        if self.trabajador is not None and self.trabajador.isRunning():
            return

        origen = self.campo_url.text().strip()
        if not origen:
            QMessageBox.information(
                self,
                TITULO,
                "Indique una direccion o seleccione un archivo antes de "
                "continuar.",
            )
            return

        try:
            ajustes = self._leer_ajustes().validar()
        except ErrorEsperado as e:
            QMessageBox.warning(self, TITULO, str(e))
            return

        self.tabla.setRowCount(0)
        self._limpiar_detalle()
        self.panel_registro.clear()
        self.barra.setRange(0, 100)
        self.barra.setValue(0)
        self.etiqueta_etapa.setText("Preparando.")
        self.boton_ejecutar.setEnabled(False)
        self.boton_cancelar.setEnabled(True)
        self.statusBar().showMessage("Analizando.")

        self.trabajador = Trabajador(Peticion(origen, ajustes), self)
        self.trabajador.avance.connect(self._al_avanzar)
        self.trabajador.terminado.connect(self._al_terminar)
        self.trabajador.fallo.connect(self._al_fallar)
        self.trabajador.cancelado_por_usuario.connect(self._al_cancelar)
        self.trabajador.finished.connect(self._al_finalizar)
        self.trabajador.start()

    def _cancelar(self) -> None:
        if self.trabajador is not None and self.trabajador.isRunning():
            self.trabajador.cancelar()
            self.boton_cancelar.setEnabled(False)
            self.etiqueta_etapa.setText(
                "Cancelando. Espere a que termine la etapa actual."
            )

    def _al_avanzar(self, avance: Avance) -> None:
        inicio, fin = PESOS.get(avance.fase, (0.0, 1.0))

        if avance.fraccion is None:
            # Fase sin estimacion: barra en movimiento continuo.
            self.barra.setRange(0, 0)
        else:
            self.barra.setRange(0, 100)
            valor = inicio + (fin - inicio) * max(0.0, min(1.0, avance.fraccion))
            self.barra.setValue(int(valor * 100))

        etapa = NOMBRE_FASE.get(avance.fase, avance.fase)
        detalle = avance.detalle or etapa
        if avance.total:
            self.etiqueta_etapa.setText(f"{etapa}: {detalle}")
        else:
            self.etiqueta_etapa.setText(detalle)

    def _al_terminar(self, resultado: Resultado) -> None:
        self.resultado = resultado
        self.barra.setRange(0, 100)
        self.barra.setValue(100)

        if not resultado.hay_pistas:
            self.etiqueta_etapa.setText("Sin coincidencias.")
            QMessageBox.information(self, TITULO, MENSAJE_SIN_COINCIDENCIAS)
            return

        self._llenar_tabla(resultado.pistas)

        if resultado.desde_descripcion:
            resumen = (
                "Pista declarada por el video. No fue necesario procesar el "
                "audio."
            )
        elif not resultado.identificada:
            resumen = (
                "Shazam no hallo coincidencias. Se muestran "
                f"{len(resultado.pistas)} candidata(s) sin confirmar, leidas "
                "de la descripcion."
            )
        else:
            resumen = (
                f"{len(resultado.pistas)} pista(s) en "
                f"{resultado.ventanas_consultadas} consultas, "
                f"{formatear_duracion(resultado.duracion_s)}."
            )
        self.etiqueta_etapa.setText(resumen)
        self.statusBar().showMessage(resumen, 10000)

        self.tabla.selectRow(0)

    def _al_fallar(self, mensaje: str, inesperado: bool) -> None:
        self.barra.setRange(0, 100)
        self.barra.setValue(0)
        self.etiqueta_etapa.setText("La ejecucion termino con un error.")
        if inesperado:
            QMessageBox.critical(self, TITULO, mensaje)
        else:
            QMessageBox.warning(self, TITULO, mensaje)

    def _al_cancelar(self) -> None:
        self.barra.setRange(0, 100)
        self.barra.setValue(0)
        self.etiqueta_etapa.setText("Ejecucion cancelada.")
        self.statusBar().showMessage("Cancelado.", 6000)

    def _al_finalizar(self) -> None:
        self.boton_ejecutar.setEnabled(True)
        self.boton_cancelar.setEnabled(False)

    # -- Resultados --------------------------------------------------

    def _llenar_tabla(self, pistas: list[PistaAgregada]) -> None:
        self.tabla.setRowCount(len(pistas))
        for fila, agregada in enumerate(pistas):
            pista = agregada.pista
            valores = (
                pista.titulo,
                pista.artista,
                pista.album,
                pista.anio,
                str(agregada.coincidencias),
                agregada.segundos_texto,
            )
            for columna, texto in enumerate(valores):
                elemento = QTableWidgetItem(texto)
                if columna == 4:
                    elemento.setTextAlignment(
                        Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter
                    )
                self.tabla.setItem(fila, columna, elemento)

    def _seleccionada(self) -> PistaAgregada | None:
        if self.resultado is None:
            return None
        filas = self.tabla.selectionModel().selectedRows()
        if not filas:
            return None
        indice = filas[0].row()
        if 0 <= indice < len(self.resultado.pistas):
            return self.resultado.pistas[indice]
        return None

    def _limpiar_detalle(self) -> None:
        self.detalle_titulo.setText("-")
        self.detalle_datos.setText("Seleccione una fila para ver el detalle.")
        self.detalle_enlaces.clear()
        self.portada.clear()
        self.portada.setText("Sin caratula")
        self.boton_copiar.setEnabled(False)

    def _mostrar_detalle(self) -> None:
        agregada = self._seleccionada()
        if agregada is None:
            self._limpiar_detalle()
            return

        pista = agregada.pista
        self.detalle_titulo.setText(pista.etiqueta)

        lineas = []
        if pista.album:
            lineas.append(f"Album: {pista.album}")
        if pista.anio:
            lineas.append(f"Anio: {pista.anio}")
        if pista.sello:
            lineas.append(f"Sello: {pista.sello}")
        if pista.genero:
            lineas.append(f"Genero: {pista.genero}")
        if pista.isrc:
            lineas.append(f"ISRC: {pista.isrc}")
        if agregada.coincidencias:
            lineas.append(
                f"Coincidencias: {agregada.coincidencias} "
                f"({agregada.fuentes_texto})"
            )
        else:
            lineas.append("Candidata sin confirmar, leida de la descripcion")
        if agregada.segundos:
            lineas.append(f"Segundos: {agregada.segundos_texto}")
        self.detalle_datos.setText("\n".join(lineas))

        enlaces = []
        if pista.url_shazam:
            enlaces.append(f'<a href="{pista.url_shazam}">Shazam</a>')
        for nombre, uri in pista.enlaces.items():
            enlaces.append(f'<a href="{uri}">{nombre}</a>')
        self.detalle_enlaces.setText(" &nbsp; ".join(enlaces))

        self.boton_copiar.setEnabled(True)
        self._cargar_portada(pista.portada_url)

    def _cargar_portada(self, url: str) -> None:
        self.portada.clear()
        if not url:
            self.portada.setText("Sin caratula")
            return

        self.portada.setText("Cargando...")
        if self.peticion_portada is not None:
            self.peticion_portada.abort()

        peticion = QNetworkRequest(QUrl(url))
        self.peticion_portada = self.red.get(peticion)
        self.peticion_portada.finished.connect(self._portada_lista)

    def _portada_lista(self) -> None:
        respuesta = self.peticion_portada
        if respuesta is None:
            return
        self.peticion_portada = None

        if respuesta.error() != QNetworkReply.NetworkError.NoError:
            # Sin caratula se sigue trabajando igual: no es un fallo que
            # merezca interrumpir al usuario.
            log.debug("No se pudo descargar la caratula: %s", respuesta.errorString())
            self.portada.setText("Sin caratula")
            respuesta.deleteLater()
            return

        imagen = QPixmap()
        if imagen.loadFromData(respuesta.readAll().data()):
            self.portada.setPixmap(
                imagen.scaled(
                    self.portada.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self.portada.setText("Sin caratula")
        respuesta.deleteLater()

    def _copiar(self) -> None:
        agregada = self._seleccionada()
        if agregada is None:
            return
        QGuiApplication.clipboard().setText(agregada.pista.etiqueta)
        self.statusBar().showMessage(
            f"Copiado: {agregada.pista.etiqueta}", 5000
        )

    # -- Cierre ------------------------------------------------------

    def closeEvent(self, evento) -> None:
        if self.trabajador is not None and self.trabajador.isRunning():
            respuesta = QMessageBox.question(
                self,
                TITULO,
                "Hay un analisis en curso. Desea cancelarlo y salir?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if respuesta != QMessageBox.StandardButton.Yes:
                evento.ignore()
                return
            self.trabajador.cancelar()
            self.trabajador.wait(15000)

        logging.getLogger().removeHandler(self.handler)
        evento.accept()


# --------------------------------------------------------------------------
# Tema oscuro
# --------------------------------------------------------------------------

HOJA_ESTILO = """
QWidget { font-size: 10pt; }
QGroupBox {
    border: 1px solid #4d5257;
    border-radius: 4px;
    margin-top: 10px;
    padding-top: 8px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #bdc3c7;
}
QLabel#zonaSoltar {
    border: 1px dashed #4d5257;
    border-radius: 4px;
    color: #8f9498;
}
QLabel#zonaSoltar[activo="true"] {
    border: 1px dashed #3daee9;
    color: #3daee9;
}
QLabel#etiquetaEtapa { color: #bdc3c7; }
QProgressBar {
    border: 1px solid #4d5257;
    border-radius: 3px;
    height: 18px;
    text-align: center;
}
QProgressBar::chunk { background-color: #3daee9; }
QPushButton {
    background-color: #3b4045;
    border: 1px solid #4d5257;
    border-radius: 3px;
    padding: 5px 12px;
}
QPushButton:hover { background-color: #454b51; }
QPushButton:pressed { background-color: #2e3338; }
QPushButton:disabled { color: #6e7175; background-color: #33383d; }
QTableWidget { gridline-color: #4d5257; }
QHeaderView::section {
    background-color: #31363b;
    border: 1px solid #4d5257;
    padding: 4px;
}
"""


def aplicar_tema(aplicacion: QApplication) -> None:
    """
    Tema oscuro coherente con Breeze Dark.

    Se fija la paleta a mano en vez de confiar en el tema del sistema: la
    ventana debe verse igual aunque Plasma este en tema claro.
    """
    aplicacion.setStyle("Fusion")

    paleta = QPalette()
    fondo = QColor("#31363b")
    base = QColor("#232629")
    texto = QColor("#eff0f1")
    resalte = QColor("#3daee9")

    paleta.setColor(QPalette.ColorRole.Window, fondo)
    paleta.setColor(QPalette.ColorRole.WindowText, texto)
    paleta.setColor(QPalette.ColorRole.Base, base)
    paleta.setColor(QPalette.ColorRole.AlternateBase, QColor("#2a2e32"))
    paleta.setColor(QPalette.ColorRole.ToolTipBase, base)
    paleta.setColor(QPalette.ColorRole.ToolTipText, texto)
    paleta.setColor(QPalette.ColorRole.Text, texto)
    paleta.setColor(QPalette.ColorRole.Button, fondo)
    paleta.setColor(QPalette.ColorRole.ButtonText, texto)
    paleta.setColor(QPalette.ColorRole.BrightText, QColor("#da4453"))
    paleta.setColor(QPalette.ColorRole.Link, resalte)
    paleta.setColor(QPalette.ColorRole.Highlight, resalte)
    paleta.setColor(QPalette.ColorRole.HighlightedText, QColor("#232629"))
    paleta.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#6e7175")
    )
    paleta.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#6e7175")
    )

    aplicacion.setPalette(paleta)
    aplicacion.setStyleSheet(HOJA_ESTILO)


def main() -> int:
    aplicacion = QApplication(sys.argv)
    aplicacion.setApplicationName(TITULO)
    aplicar_tema(aplicacion)

    ventana = Ventana()
    ventana.show()
    return aplicacion.exec()


if __name__ == "__main__":
    sys.exit(main())
