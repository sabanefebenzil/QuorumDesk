import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui.app import QuorumDeskWindow


def main() -> None:
    # Yüksek DPI ekranlarda bulanıklığı önleyen native Windows 11 ölçekleme
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("QuorumDesk")

    autostart_arg = "--autostart" in sys.argv
    window = QuorumDeskWindow(autostart_arg=autostart_arg)
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()