from typing import Callable, List, Optional, Union

from PySide6.QtCore import QRegularExpression, Qt, Signal
from PySide6.QtGui import QIcon, QRegularExpressionValidator
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    FluentIcon as FIF,
    FluentIconBase,
    LargeTitleLabel,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SettingCard,
    SwitchButton,
    Theme,
    ToolButton,
    setTheme,
    setThemeColor,
)


# ======================================================================
# 1. Windows Sistem Accent Color & Tema Senkronizasyonu
# ======================================================================
def get_windows_accent_color() -> Optional[str]:
    """Windows 11/10 sistem vurgu (accent) rengini Kayıt Defteri'nden okur."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            val, _ = winreg.QueryValueEx(key, "AccentColor")
            # DWORD formatı: 0xAABBGGRR
            r = val & 0xFF
            g = (val >> 8) & 0xFF
            b = (val >> 16) & 0xFF
            return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return None


def apply_fluent_theme(theme_name: str) -> None:
    """'dark' | 'light' | 'system' temasını ve Windows sistem vurgu rengini uygular."""
    mapping = {
        "dark": Theme.DARK,
        "light": Theme.LIGHT,
        "system": Theme.AUTO,
    }
    setTheme(mapping.get((theme_name or "system").lower(), Theme.AUTO))

    accent = get_windows_accent_color()
    if accent:
        setThemeColor(accent)


# ======================================================================
# 2. Windows 11 Standart Sayfa Şablonu (4px Grid + Şeffaf Mica Yüzey)
# ======================================================================
class FluentScrollPage(ScrollArea):
    """Mica arka planı alt kontrollere stil sızdırmadan yansıtan sayfa şablonu."""

    def __init__(self, object_name: str, title: str, subtitle: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.view = QWidget(self)
        self.view.setObjectName(f"{object_name}View")
        self.setWidget(self.view)

        if hasattr(self, "enableTransparentBackground"):
            self.enableTransparentBackground()
        else:
            self.setStyleSheet(
                f"QScrollArea#{object_name} {{ background: transparent; border: none; }}"
            )
            self.view.setStyleSheet(
                f"QWidget#{object_name}View {{ background: transparent; }}"
            )

        self.vBoxLayout = QVBoxLayout(self.view)
        self.vBoxLayout.setContentsMargins(28, 24, 28, 24)
        self.vBoxLayout.setSpacing(16)
        self.vBoxLayout.setAlignment(Qt.AlignmentFlag.AlignTop)

        header = QWidget(self.view)
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 4)
        header_layout.setSpacing(4)

        self.titleLabel = LargeTitleLabel(title, header)
        header_layout.addWidget(self.titleLabel)

        self.subtitleLabel: Optional[BodyLabel] = None
        if subtitle:
            self.subtitleLabel = BodyLabel(subtitle, header)
            self.subtitleLabel.setTextColor("#606060", "#a6a6a6")
            header_layout.addWidget(self.subtitleLabel)

        self.vBoxLayout.addWidget(header)


# ======================================================================
# 3. Yeniden Kullanılabilir Windows 11 Ayar Kartları (ConfigManager Uyumlu)
# ======================================================================
IconType = Union[str, QIcon, FluentIconBase]


class SwitchCard(SettingCard):
    """Windows 11 Ayarlar tarzı ToggleSwitch kartı."""

    checkedChanged = Signal(bool)

    def __init__(self, icon: IconType, title: str, content: str = "", parent=None) -> None:
        super().__init__(icon, title, content, parent)
        self.switchButton = SwitchButton(self)
        self.switchButton.setOnText("")
        self.switchButton.setOffText("")
        self.hBoxLayout.addWidget(self.switchButton, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)
        self.switchButton.checkedChanged.connect(self.checkedChanged.emit)

    def isChecked(self) -> bool:
        return self.switchButton.isChecked()

    def setChecked(self, checked: bool) -> None:
        self.switchButton.blockSignals(True)
        self.switchButton.setChecked(bool(checked))
        self.switchButton.blockSignals(False)


class ComboCard(SettingCard):
    """Windows 11 Ayarlar tarzı ComboBox kartı."""

    currentTextChanged = Signal(str)

    def __init__(
        self,
        icon: IconType,
        title: str,
        content: str = "",
        texts: Optional[List[str]] = None,
        width: int = 220,
        parent=None,
    ) -> None:
        super().__init__(icon, title, content, parent)
        self.comboBox = ComboBox(self)
        self.comboBox.setFixedWidth(width)
        if texts:
            self.comboBox.addItems(texts)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)
        self.comboBox.currentTextChanged.connect(self.currentTextChanged.emit)

    def currentText(self) -> str:
        return self.comboBox.currentText()

    def setCurrentText(self, text: str) -> None:
        self.comboBox.blockSignals(True)
        self.comboBox.setCurrentText(text)
        self.comboBox.blockSignals(False)


class LineEditCard(SettingCard):
    """Windows 11 Ayarlar tarzı TextBox / PasswordBox kartı."""

    def __init__(
        self,
        icon: IconType,
        title: str,
        content: str = "",
        placeholder: str = "",
        is_password: bool = False,
        width: int = 280,
        parent=None,
    ) -> None:
        super().__init__(icon, title, content, parent)
        self.lineEdit = PasswordLineEdit(self) if is_password else LineEdit(self)
        self.lineEdit.setFixedWidth(width)
        if placeholder:
            self.lineEdit.setPlaceholderText(placeholder)
        self.hBoxLayout.addWidget(self.lineEdit, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)

    def text(self) -> str:
        return self.lineEdit.text()

    def setText(self, text: str) -> None:
        self.lineEdit.setText(text or "")


class SpinCard(SettingCard):
    """Qt6 SpinBox kırpma sorununu tamamen ortadan kaldıran Fluent sayısal giriş kartı."""

    def __init__(
        self,
        icon: IconType,
        title: str,
        content: str = "",
        minimum: float = 0,
        maximum: float = 9999,
        is_float: bool = False,
        step: float = 1,
        width: int = 84,
        parent=None,
    ) -> None:
        super().__init__(icon, title, content, parent)
        self._min = float(minimum)
        self._max = float(maximum)
        self._step = float(step)
        self._is_float = is_float
        self._value: Union[int, float] = float(minimum) if is_float else int(minimum)

        box = QWidget(self)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.minusBtn = ToolButton(FIF.REMOVE, box)
        self.minusBtn.setFixedSize(32, 32)
        self.minusBtn.setAutoRepeat(True)
        self.minusBtn.setAutoRepeatDelay(300)
        self.minusBtn.setAutoRepeatInterval(60)
        self.minusBtn.clicked.connect(lambda: self._step_by(-self._step))

        self.valueEdit = LineEdit(box)
        self.valueEdit.setFixedWidth(max(76, min(width, 120)))
        self.valueEdit.setFixedHeight(32)
        self.valueEdit.setAlignment(Qt.AlignmentFlag.AlignCenter)

        pattern = r"^\d*([.,]\d?)?$" if is_float else r"^\d*$"
        self.valueEdit.setValidator(
            QRegularExpressionValidator(QRegularExpression(pattern), self.valueEdit)
        )
        self.valueEdit.editingFinished.connect(self._sync_from_text)

        self.plusBtn = ToolButton(FIF.ADD, box)
        self.plusBtn.setFixedSize(32, 32)
        self.plusBtn.setAutoRepeat(True)
        self.plusBtn.setAutoRepeatDelay(300)
        self.plusBtn.setAutoRepeatInterval(60)
        self.plusBtn.clicked.connect(lambda: self._step_by(self._step))

        lay.addWidget(self.minusBtn)
        lay.addWidget(self.valueEdit)
        lay.addWidget(self.plusBtn)

        self.hBoxLayout.addWidget(box, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)

        self.setValue(self._value)

    def _clamp(self, val: float) -> Union[int, float]:
        clamped = max(self._min, min(self._max, val))
        return round(clamped, 1) if self._is_float else int(round(clamped))

    def _sync_from_text(self) -> None:
        raw = self.valueEdit.text().strip().replace(",", ".")
        try:
            parsed = float(raw) if raw else self._min
        except ValueError:
            parsed = float(self._value)
        self.setValue(parsed)

    def _step_by(self, delta: float) -> None:
        self._sync_from_text()
        self.setValue(float(self._value) + delta)

    def value(self) -> Union[int, float]:
        self._sync_from_text()
        return self._value

    def setValue(self, val: Union[int, float]) -> None:
        try:
            self._value = self._clamp(float(val))
        except Exception:
            self._value = self._clamp(self._min)
        text = f"{float(self._value):.1f}" if self._is_float else str(int(self._value))
        self.valueEdit.setText(text)


class FolderCard(SettingCard):
    """Klasör yolu girişi + Gözat düğmesi içeren kart."""

    def __init__(
        self,
        icon: IconType,
        title: str,
        button_text: str,
        content: str = "",
        parent=None,
    ) -> None:
        super().__init__(icon, title, content, parent)
        box = QWidget(self)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.lineEdit = LineEdit(box)
        self.lineEdit.setFixedWidth(240)
        self.browseBtn = PushButton(button_text, box)
        self.browseBtn.clicked.connect(self._choose_dir)

        lay.addWidget(self.lineEdit)
        lay.addWidget(self.browseBtn)
        self.hBoxLayout.addWidget(box, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)

    def _choose_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "", self.lineEdit.text() or "")
        if chosen:
            self.lineEdit.setText(chosen)

    def text(self) -> str:
        return self.lineEdit.text()

    def setText(self, text: str) -> None:
        self.lineEdit.setText(text or "")


class ActionButtonCard(SettingCard):
    """Tek düğmeli (Standard veya Accent) Windows 11 ayar kartı."""

    def __init__(
        self,
        icon: IconType,
        title: str,
        button_text: str,
        content: str = "",
        primary: bool = False,
        on_click: Optional[Callable[[], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(icon, title, content, parent)
        self.button = (
            PrimaryPushButton(button_text, self) if primary else PushButton(button_text, self)
        )
        if on_click:
            self.button.clicked.connect(on_click)
        self.hBoxLayout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)