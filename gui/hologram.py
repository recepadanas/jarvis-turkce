"""gui/hologram.py - additions of this fork: a see-through, frameless window that
floats over the desktop like a projection, a tray icon so that closing the
window leaves the assistant listening, and one running copy at a time.

`"hologram": false` in config/api_keys.json brings the ordinary window back."""
from __future__ import annotations

import sys

from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap, QRadialGradient
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMenu, QPushButton,
                             QSystemTrayIcon, QWidget)

_EDGE = 7                       # px at the border that resize the window
_SERVER = "JARVIS-MARK58-TR"
_state: dict = {}


def enabled() -> bool:
    if "on" not in _state:
        try:
            from memory.config_manager import load_api_keys
            _state["on"] = bool(load_api_keys().get("hologram", True))
        except Exception:
            _state["on"] = True
    return _state["on"]


def tint() -> None:
    """Quieter words, brightened: whatever is behind the glass shows through it.
    Before the window is built, because stylesheets take the colours then."""
    if enabled():
        from gui.theme import C
        C.TEXT_DIM, C.TEXT_MED, C.PRI_DIM = "#7cc8d8", "#8fdcec", "#58c6de"


def already_running() -> bool:
    """True if another copy answered; that copy brings its window forward."""
    s = QLocalSocket()
    s.connectToServer(_SERVER)
    if not s.waitForConnected(300):
        return False
    s.write(b"show")
    s.waitForBytesWritten(300)
    s.disconnectFromServer()
    return True


def tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    g = QRadialGradient(32, 32, 30)
    g.setColorAt(0.0, QColor(235, 255, 255))
    g.setColorAt(0.35, QColor(0, 212, 255, 230))
    g.setColorAt(1.0, QColor(0, 212, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawEllipse(QRectF(2, 2, 60, 60))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(0, 212, 255), 5))
    p.drawEllipse(QPointF(32, 32), 24, 24)
    p.end()
    return QIcon(pm)


class _Frame(QObject):
    """Moves and resizes a window that has no title bar of its own."""

    def __init__(self, win):
        super().__init__(win)
        self._win = win

    def _edges(self, pos):
        w, h = self._win.width(), self._win.height()
        e = Qt.Edge(0)
        if pos.x() <= _EDGE:
            e |= Qt.Edge.LeftEdge
        if pos.x() >= w - _EDGE:
            e |= Qt.Edge.RightEdge
        if pos.y() <= _EDGE:
            e |= Qt.Edge.TopEdge
        if pos.y() >= h - _EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            return False
        if ev.button() != Qt.MouseButton.LeftButton or self._win.isFullScreen():
            return False
        handle = self._win.windowHandle()
        if handle is None:
            return False
        pos = self._win.mapFromGlobal(ev.globalPosition().toPoint())
        edges = self._edges(pos)
        if edges != Qt.Edge(0) and not self._win.isMaximized():
            handle.startSystemResize(edges)
            return True
        if pos.y() <= 60:
            if t == QEvent.Type.MouseButtonDblClick:
                self._win.showNormal() if self._win.isMaximized() else self._win.showMaximized()
            else:
                handle.startSystemMove()
            return True
        return False


def _window_buttons(win) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(8, 0, 0, 0)
    lay.setSpacing(4)
    css = ("QPushButton { background: transparent; color: #5ab8cc; border: none; "
           "font-size: 17px; } QPushButton:hover { color: #d8f8ff; "
           "background: rgba(0, 212, 255, 45); border-radius: 13px; }")
    for text, tip, slot in (("\u2013", "Simge durumuna k\u00fc\u00e7\u00fclt", win.showMinimized),
                            ("\u2715", "Gizle (arka planda \u00e7al\u0131\u015fmaya devam eder)", win.close)):
        b = QPushButton(text)
        b.setFixedSize(26, 26)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(css)
        b.clicked.connect(slot)
        lay.addWidget(b)
    return box


def prepare(win) -> None:
    """Before the first show()."""
    if not enabled():
        return
    win.setWindowFlags(win.windowFlags() | Qt.WindowType.FramelessWindowHint
                       | Qt.WindowType.WindowMinimizeButtonHint)
    win.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    win.setStyleSheet(win.styleSheet() + "\nQMainWindow { background: transparent; }")
    win._holo_frame = _Frame(win)
    header = getattr(win, "_header", None)
    targets = [win.centralWidget()]
    if header is not None:
        header.layout().addWidget(_window_buttons(win), 0, Qt.AlignmentFlag.AlignTop)
        targets += [header] + header.findChildren(QLabel)
    for w in targets:
        w.installEventFilter(win._holo_frame)


def bring_forward(win) -> None:
    if win.isMinimized() or not win.isVisible():
        win.showNormal()
    win.raise_()
    win.activateWindow()


def go_background(app: QApplication, win) -> None:
    """The tray icon, and the door a second launch knocks on."""
    server = QLocalServer(win)
    QLocalServer.removeServer(_SERVER)
    if server.listen(_SERVER):
        def knocked():
            while server.hasPendingConnections():
                c = server.nextPendingConnection()
                c.disconnected.connect(c.deleteLater)
            bring_forward(win)
        server.newConnection.connect(knocked)
    win._holo_server = server

    if not QSystemTrayIcon.isSystemTrayAvailable():
        return
    app.setQuitOnLastWindowClosed(False)
    icon = tray_icon()
    app.setWindowIcon(icon)
    tray = QSystemTrayIcon(icon, win)
    tray.setToolTip("Jarvis arka planda \u00e7al\u0131\u015f\u0131yor")
    menu = QMenu()
    show = QAction("Jarvis'i g\u00f6ster", menu)
    show.triggered.connect(lambda: bring_forward(win))
    leave = QAction("Tamamen kapat", menu)
    leave.triggered.connect(app.quit)
    menu.addAction(show)
    menu.addSeparator()
    menu.addAction(leave)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda why: bring_forward(win)
        if why in (QSystemTrayIcon.ActivationReason.Trigger,
                   QSystemTrayIcon.ActivationReason.DoubleClick) else None)
    tray.show()
    win._tray, win._tray_menu = tray, menu
