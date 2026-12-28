"""VeloPlay entry point."""

from __future__ import annotations

import ctypes
import logging
import sys

APP_USER_MODEL_ID = "VeloPlay.App.1"


def main(argv: list[str] | None = None) -> int:
    from src.config import register_bin_directory  # noqa: PLC0415

    # Must run before any import of python-mpv or native DLL loading.
    register_bin_directory()

    from PySide6.QtCore import Qt  # noqa: PLC0415
    from PySide6.QtGui import QIcon  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.config import APP_NAME, get_app_icon_path  # noqa: PLC0415
    from src.services.single_instance import (  # noqa: PLC0415
        SingleInstanceServer,
        resolve_cli_video_arg,
        send_to_running_instance,
    )
    from src.theme import APP_QSS  # noqa: PLC0415
    from src.ui.main_window import MainWindow  # noqa: PLC0415

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = list(sys.argv[1:] if argv is None else argv)
    initial_video = resolve_cli_video_arg(args)

    # Set explicit AppUserModelID before QApplication so Windows 11 taskbar uses our icon.
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception as exc:
            logging.debug("Failed to set AppUserModelID: %s", exc)

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    icon_path = get_app_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyleSheet(APP_QSS)

    # Single-instance IPC: if another instance is already running, forward CLI file & exit cleanly.
    if send_to_running_instance(initial_video):
        logging.info("Forwarded launch request to running %s instance.", APP_NAME)
        return 0

    ipc_server = SingleInstanceServer(parent=app)
    ipc_server.start()

    window = MainWindow(initial_video=initial_video, ipc_server=ipc_server)
    window.show()
    try:
        return app.exec()
    finally:
        ipc_server.shutdown()


if __name__ == "__main__":
    import velopack

    velopack.App().run()
    raise SystemExit(main())
