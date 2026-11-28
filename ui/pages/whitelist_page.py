from typing import Any, Callable, Dict, List

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    PlainTextEdit,
    PrimaryPushButton,
    SettingCardGroup,
    StrongBodyLabel,
)

from ui.fluent_cards import ComboCard, FluentScrollPage, SwitchCard


class WhitelistPage(FluentScrollPage):
    """Windows 11 Fluent İzinli Katılımcı Listesi (Whitelist) sayfası."""

    saveRequested = Signal()

    def __init__(self, translator: Callable[..., str], parent=None) -> None:
        super().__init__(
            object_name="whitelistPage",
            title=translator("nav_whitelist"),
            parent=parent,
        )
        self.t = translator

        self._action_map = {
            self.t("opt_wl_wait"): "wait",
            self.t("opt_wl_deny"): "deny",
            self.t("opt_wl_notify"): "notify_telegram",
        }
        self._action_rev = {v: k for k, v in self._action_map.items()}

        self._build_ui()

    def _build_ui(self) -> None:
        # 1. Filtreleme Kuralları Grubu
        g_rules = SettingCardGroup(self.t("section_whitelist"), self.view)

        self.enabledCard = SwitchCard(
            FIF.ACCEPT,
            self.t("lbl_wl_enabled"),
            parent=g_rules,
        )
        self.unknownActionCard = ComboCard(
            FIF.PEOPLE,
            self.t("lbl_wl_unknown"),
            texts=list(self._action_map.keys()),
            width=240,
            parent=g_rules,
        )

        g_rules.addSettingCards([self.enabledCard, self.unknownActionCard])
        self.vBoxLayout.addWidget(g_rules)

        # 2. İsim Listesi Kartı
        list_card = CardWidget(self.view)
        list_lay = QVBoxLayout(list_card)
        list_lay.setContentsMargins(16, 14, 16, 16)
        list_lay.setSpacing(8)

        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        icon = IconWidget(FIF.PEOPLE, list_card)
        icon.setFixedSize(16, 16)
        title_lbl = StrongBodyLabel(self.t("section_whitelist"), list_card)
        self.countLabel = CaptionLabel("0", list_card)
        self.countLabel.setTextColor(QColor("#606060"), QColor("#a6a6a6"))

        header_row.addWidget(icon)
        header_row.addWidget(title_lbl)
        header_row.addStretch(1)
        header_row.addWidget(self.countLabel)
        list_lay.addLayout(header_row)

        hint_lbl = CaptionLabel(self.t("lbl_wl_hint"), list_card)
        hint_lbl.setTextColor(QColor("#606060"), QColor("#a6a6a6"))
        hint_lbl.setWordWrap(True)
        list_lay.addWidget(hint_lbl)

        self.namesEdit = PlainTextEdit(list_card)
        self.namesEdit.setMinimumHeight(220)
        self.namesEdit.textChanged.connect(self._update_count)
        list_lay.addWidget(self.namesEdit)

        self.vBoxLayout.addWidget(list_card)

        # Alt Kaydet Çubuğu
        save_bar = QWidget(self.view)
        save_layout = QHBoxLayout(save_bar)
        save_layout.setContentsMargins(0, 8, 0, 8)
        save_layout.addStretch(1)

        self.saveBtn = PrimaryPushButton(FIF.SAVE, self.t("btn_save"), save_bar)
        self.saveBtn.setMinimumWidth(168)
        self.saveBtn.setFixedHeight(36)
        self.saveBtn.clicked.connect(self.saveRequested.emit)
        save_layout.addWidget(self.saveBtn)

        self.vBoxLayout.addWidget(save_bar)

    def _update_count(self) -> None:
        lines = [line.strip() for line in self.namesEdit.toPlainText().splitlines() if line.strip()]
        self.countLabel.setText(str(len(lines)))

    def set_whitelist_names(self, names: List[str]) -> None:
        """Portaldan çekilen isim listesini doğrudan editöre yazar."""
        cleaned = [n.strip() for n in names if n and n.strip()]
        self.namesEdit.setPlainText("\n".join(cleaned))
        self._update_count()

    # ------------------------------------------------------------------
    # ConfigManager Veri Bağlama
    # ------------------------------------------------------------------
    def load_config(self, data: Dict[str, Any]) -> None:
        self.enabledCard.setChecked(bool(data.get("whitelist_enabled", False)))
        action = data.get("whitelist_unknown_action", "wait")
        self.unknownActionCard.setCurrentText(
            self._action_rev.get(action, self.t("opt_wl_wait"))
        )
        self.set_whitelist_names(data.get("whitelist_names", []))

    def collect_config(self) -> Dict[str, Any]:
        names = [
            line.strip()
            for line in self.namesEdit.toPlainText().splitlines()
            if line.strip()
        ]
        return {
            "whitelist_enabled": self.enabledCard.isChecked(),
            "whitelist_names": names,
            "whitelist_unknown_action": self._action_map.get(
                self.unknownActionCard.currentText(), "wait"
            ),
        }