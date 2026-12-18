"""单独打开练习窗口，观察鼠标事件。"""
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import Qt


class PetWindow(QWidget):

    def mousePressEvent(self, event):
        print(event.button())


if __name__ == "__main__":
    app = QApplication([])

    window = PetWindow()

    window.setWindowTitle("Doro")

    window.setFixedSize(400, 600)

    window.setWindowFlag(Qt.WindowType.FramelessWindowHint)

    window.move(300, 200)

    window.show()

    app.exec()
