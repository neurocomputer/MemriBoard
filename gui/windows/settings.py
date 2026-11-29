"""
Окно настроек
"""

# pylint: disable=E0611, C0103, R0903, W0212

import os
import platform
from PyQt5 import uic
from PyQt5.QtWidgets import QDialog, QFileDialog
from PyQt5.QtCore import QThread, pyqtSignal
from manager.remote import DEFAULT_ADDRESS, RemoteConnect

class Settings(QDialog):
    """
    Окно настроек
    """

    GUI_PATH = os.path.join("gui","uies","settings.ui")
    lang_pack = {}

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.parent = parent
        # загрузка ui
        self.ui = uic.loadUi(self.GUI_PATH, self)
        self.change_language()
        # доп настройки
        self.setModal(True)
        # обработка кнопок
        self.ui.button_save.clicked.connect(self.save_settings)
        self.ui.button_cancel.clicked.connect(self.close)
        self.ui.button_update.clicked.connect(self.update_settings)
        self.ui.button_add_path.clicked.connect(self.add_path)
        self.ui.button_add_writable_cells_csv.clicked.connect(self.get_writable_cells)
        self.ui.button_connect.clicked.connect(self.connect)
        self.ui.button_disconnect.clicked.connect(self.disconnect)
        # заполнение параметров
        self.worker = None
        connect_dialog = getattr(parent, "connect_dialog", None)
        address = connect_dialog.ui.edit_server.text() if connect_dialog is not None else DEFAULT_ADDRESS
        self.ui.lineedit_uri.setText(address)
        self.fill_settings()

    def connect(self):
        if self.worker is not None and self.worker.isRunning():
            self.ui.text_log.append("Исполнитель уже подключён. Сначала отключите его.")
            return
        key = self.ui.lineedit_session_key.text()
        if not key.strip():
            self.ui.text_log.append("Введите ключ безопасности.")
            self.ui.lineedit_session_key.setFocus()
            return
        interface = RemoteConnect()
        if not interface.connect(self.ui.lineedit_uri.text(), key):
            self.ui.text_log.append(f"{interface.uri} — {interface.connection_error}")
            return
        connect_dialog = getattr(self.parent, "connect_dialog", None)
        if connect_dialog is not None:
            connect_dialog.ui.edit_server.setText(interface.uri)
        self.ui.text_log.append(f"Вход в сессию выполнен на {interface.uri}.")
        manager = self.parent.man
        if not manager.connected_flag or manager.conn.board_type == "remote":
            self.ui.text_log.append(
                "Для выполнения команд подключите локальную плату или симулятор "
                "и снова нажмите «Войти по ключу»."
            )
            return
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker = RemoteThread(parent=self, interface=interface, connector=manager.conn)
        self.worker.logging.connect(self.on_logging)
        self.worker.start()

    def on_logging(self, value):
        """
        Выводить в текстовое поле активность
        """
        self.ui.text_log.append(f'Статус: {value}')

    def disconnect(self):
        self.ui.text_log.clear()
        if self.worker is not None:
            self.worker.requestInterruption()
        self.close()

    def stop_remote_worker(self):
        if self.worker is not None:
            self.worker.requestInterruption()
            self.worker.wait()

    def change_language(self):
        """
        Изменение языка интерфейса
        """
        ok, self.lang_pack = self.parent.read_language_json("settings")
        if ok:
            self.ui.setWindowTitle(self.lang_pack.get("name"))
            self.ui.label_3.setText(self.lang_pack.get("update_from_ini_file"))
            self.ui.button_update.setText(self.lang_pack.get("update_button"))
            self.ui.label.setText(self.lang_pack.get("capacity"))
            self.ui.label_6.setText(self.lang_pack.get("bits"))
            self.ui.label_2.setText(self.lang_pack.get("caliber_coef"))
            self.ui.label_5.setText(self.lang_pack.get("program_cc"))
            self.ui.label_7.setText(self.lang_pack.get("a"))
            self.ui.label_4.setText(self.lang_pack.get("db_savepath"))
            self.ui.label_8.setText(self.lang_pack.get("working_cells_filepath"))
            self.ui.label_9.setText(self.lang_pack.get("language"))
            self.ui.button_save.setText(self.lang_pack.get("save"))
            self.ui.button_cancel.setText(self.lang_pack.get("cancel"))

    def fill_settings(self) -> None:
        """
        Заполнение основных настроек
        """
        self.ui.choose_adc_bit.setCurrentText(str(self.parent.man.adc_bit))
        self.ui.choose_gain.setValue(self.parent.man.gain)
        self.ui.choose_software_cc.setValue(self.parent.man.soft_cc)
        self.ui.lineedit_backup.setText(self.parent.man.get_meta_info()["backup"])
        self.ui.lineedit_writable_cells.setText(self.parent.man.get_meta_info()["writable_cells"])
        if self.parent.man.get_meta_info()["language"] in ["English", "Русский"]:
            self.ui.choose_language.setCurrentText(self.parent.man.get_meta_info()["language"])

    def save_settings(self) -> None:
        """
        Сохранение настроек
        """
        backup_path = self.ui.lineedit_backup.text()
        writable_cells = self.ui.lineedit_writable_cells.text()
        language = self.ui.choose_language.currentText()
        if len(backup_path) != 0:
            if platform.system() == "Linux" and backup_path[len(backup_path)-1] != "/":
                backup_path = backup_path + "/"
            elif platform.system() == "Windows" and backup_path[len(backup_path)-1] != '\\':
                backup_path = backup_path + '\\'
        if not os.path.isdir(backup_path):
            backup_path = os.path.join(os.getcwd(), "base.db")[:-7]
        if len(writable_cells) != 0:
            if not os.path.isfile(writable_cells):
                writable_cells = ''
        self.parent.man.save_settings(adc_bit = self.ui.choose_adc_bit.currentText(),
                                      gain = str(self.ui.choose_gain.value()),
                                      soft_cc = str(self.ui.choose_software_cc.value()),
                                      backup = backup_path,
                                      writable_cells = writable_cells,
                                      language = language)
        if self.parent.connect_dialog:
            self.parent.connect_dialog.change_language()
        self.parent.change_language()
        self.close()

    def add_path(self) -> None:
        """
        Выбрать папку для бэкапа бд
        """
        path = QFileDialog.getExistingDirectory(self, self.lang_pack.get("pick_backup"))
        if path[0]:
            self.ui.lineedit_backup.setText(path[0])

    def get_writable_cells(self) -> None:
        """
        Выбор csv с рабочими ячейками
        """
        path = QFileDialog.getOpenFileName(self, self.lang_pack.get("pick_cells"), filter="*.csv")
        if path[0]:
            self.ui.lineedit_writable_cells.setText(path[0])

    def update_settings(self) -> None:
        """
        Считать настройки из файла и обновить
        """
        self.parent.man.read_settings()
        self.fill_settings()

    def showEvent(self, event):
        event.ignore()
        self.change_language()

    def closeEvent(self, event):
        """
        Закрытие
        """
        event.ignore()
        self.hide()

class RemoteThread(QThread):

    logging = pyqtSignal(str)

    def __init__(self, parent, interface, connector):
        super().__init__(parent)
        self.interface = interface
        self.connector = connector

    def run(self):
        self.logging.emit('Поток запущен.')
        while not self.isInterruptionRequested():
            ok, task, ticket, claim = self.interface.claim_task()
            if not ok:
                self.msleep(100)
                continue
            if self.isInterruptionRequested() or not self.interface.confirm_task(ticket, claim):
                continue
            error = False
            try:
                result = self.connector.impact(task)
            except Exception:
                error = True
                result = None
                self.logging.emit("Ошибка выполнения задачи.")
            sent = self.interface.complete_task(result, ticket=ticket, claim=claim, error=error)
            while sent is None and not self.isInterruptionRequested():
                self.msleep(500)
                sent = self.interface.complete_task(result, ticket=ticket, claim=claim, error=error)
            if sent:
                self.logging.emit("Результат отправлен.")
            else:
                self.logging.emit("Результат не отправлен.")
        self.logging.emit('Поток остановлен.')