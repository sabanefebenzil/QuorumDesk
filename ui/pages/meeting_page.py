from typing import Any, Callable, Dict, List, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QWidget

from qfluentwidgets import (
    FluentIcon as FIF,
    MessageBox,
    PrimaryPushButton,
    SettingCardGroup,
)

from ui.fluent_cards import (
    ComboCard,
    FluentScrollPage,
    FolderCard,
    LineEditCard,
    SpinCard,
    SwitchCard,
)


class MeetingPage(FluentScrollPage):
    """Windows 11 Ayarlar tarzında Toplantı, Kayıt, Yenileme ve Kapanma sayfası."""

    saveRequested = Signal()

    def __init__(
        self,
        translator: Callable[..., str],
        provider_items: List[Tuple[str, str]],
        parent=None,
    ) -> None:
        super().__init__(
            object_name="meetingPage",
            title=translator("nav_meeting"),
            parent=parent,
        )
        self.t = translator
        self._legal_accepted = False

        # (id, görünen ad) eşlemeleri
        self._provider_map = {label: pid for pid, label in provider_items} or {
            "Google Meet": "google_meet"
        }
        self._provider_rev = {pid: label for label, pid in self._provider_map.items()}

        self._cloud_trigger_map = {
            self.t("opt_first_participant"): "first_participant",
            self.t("opt_immediate"): "immediate",
        }
        self._cloud_trigger_rev = {v: k for k, v in self._cloud_trigger_map.items()}

        self._build_groups()

    def _build_groups(self) -> None:
        # 1. Platform & Katılım Hazırlığı
        g_prep = SettingCardGroup(self.t("lbl_provider"), self.view)

        self.providerCard = ComboCard(
            FIF.GLOBE,
            self.t("lbl_provider"),
            texts=list(self._provider_map.keys()),
            width=240,
            parent=g_prep,
        )
        self.muteMicCard = SwitchCard(FIF.MICROPHONE, self.t("lbl_mute_mic"), parent=g_prep)
        self.muteCamCard = SwitchCard(FIF.CAMERA, self.t("lbl_mute_cam"), parent=g_prep)
        self.fullscreenCard = SwitchCard(FIF.FULL_SCREEN, self.t("lbl_fullscreen"), parent=g_prep)
        self.tiledCard = SwitchCard(FIF.TILES, self.t("lbl_tiled_layout"), parent=g_prep)
        self.infobarCard = SwitchCard(FIF.CLOSE, self.t("lbl_dismiss_infobar"), parent=g_prep)

        g_prep.addSettingCards(
            [
                self.providerCard,
                self.muteMicCard,
                self.muteCamCard,
                self.fullscreenCard,
                self.tiledCard,
                self.infobarCard,
            ]
        )
        self.vBoxLayout.addWidget(g_prep)

        # 2. Platform Bulut Kaydı
        g_cloud = SettingCardGroup(self.t("section_cloud_rec"), self.view)

        self.cloudEnabledCard = SwitchCard(FIF.CLOUD, self.t("lbl_cloud_rec"), parent=g_cloud)
        self.cloudTriggerCard = ComboCard(
            FIF.PLAY,
            self.t("lbl_cloud_trigger"),
            texts=list(self._cloud_trigger_map.keys()),
            width=240,
            parent=g_cloud,
        )
        self.stopCloudCard = SwitchCard(
            FIF.PAUSE, self.t("lbl_stop_cloud_before_end"), parent=g_cloud
        )

        g_cloud.addSettingCards(
            [self.cloudEnabledCard, self.cloudTriggerCard, self.stopCloudCard]
        )
        self.vBoxLayout.addWidget(g_cloud)

        # 3. Yerel Kayıt Botu (Recorder Bot)
        g_local = SettingCardGroup(self.t("section_local_rec"), self.view)

        self.recorderEnabledCard = SwitchCard(
            FIF.VIDEO, self.t("lbl_recorder_enabled"), parent=g_local
        )
        self.recorderEnabledCard.checkedChanged.connect(self._on_recorder_toggled)

        self.recorderNameCard = LineEditCard(
            FIF.ROBOT,
            self.t("lbl_recorder_name"),
            placeholder="QuorumDesk Recorder",
            width=260,
            parent=g_local,
        )
        self.recorderDirCard = FolderCard(
            FIF.FOLDER,
            self.t("lbl_recorder_dir"),
            button_text=self.t("btn_browse"),
            parent=g_local,
        )
        self.recorderDisclaimerCard = SwitchCard(
            FIF.CHAT, self.t("lbl_recorder_disclaimer"), parent=g_local
        )

        g_local.addSettingCards(
            [
                self.recorderEnabledCard,
                self.recorderNameCard,
                self.recorderDirCard,
                self.recorderDisclaimerCard,
            ]
        )
        self.vBoxLayout.addWidget(g_local)

        # 4. Süre Limiti Otomatik Yenileme
        g_renew = SettingCardGroup(self.t("section_renew"), self.view)

        self.renewEnabledCard = SwitchCard(FIF.SYNC, self.t("lbl_renew_enabled"), parent=g_renew)
        self.renewLimitCard = SpinCard(
            FIF.HISTORY,
            self.t("lbl_renew_limit"),
            minimum=5,
            maximum=600,
            parent=g_renew,
        )
        self.renewLeadCard = SpinCard(
            FIF.STOP_WATCH,
            self.t("lbl_renew_lead"),
            minimum=1,
            maximum=30,
            parent=g_renew,
        )

        g_renew.addSettingCards([self.renewEnabledCard, self.renewLimitCard, self.renewLeadCard])
        self.vBoxLayout.addWidget(g_renew)

        # 5. Üçlü Kapanma Kontrolü & Emniyet Sigortası
        g_shut = SettingCardGroup(self.t("section_shutdown"), self.view)

        self.shutdownPcCard = SwitchCard(
            FIF.POWER_BUTTON, self.t("lbl_shutdown_pc"), parent=g_shut
        )
        self.shutdownKwCard = LineEditCard(
            FIF.COMMAND_PROMPT,
            self.t("lbl_shutdown_kw"),
            placeholder="!kapat",
            width=180,
            parent=g_shut,
        )
        self.monitorCountCard = SwitchCard(
            FIF.PEOPLE, self.t("lbl_monitor_count"), parent=g_shut
        )
        self.emptyGraceCard = SpinCard(
            FIF.STOP_WATCH,
            self.t("lbl_empty_grace"),
            minimum=10,
            maximum=3600,
            step=10,
            parent=g_shut,
        )
        self.monitorWebrtcCard = SwitchCard(
            FIF.WIFI, self.t("lbl_monitor_webrtc"), parent=g_shut
        )
        self.webrtcIdleCard = SpinCard(
            FIF.HISTORY,
            self.t("lbl_webrtc_idle"),
            minimum=30,
            maximum=7200,
            step=30,
            parent=g_shut,
        )
        self.maxHoursCard = SpinCard(
            FIF.SPEED_HIGH,
            self.t("lbl_max_hours"),
            minimum=0.0,
            maximum=24.0,
            is_float=True,
            step=0.5,
            parent=g_shut,
        )

        g_shut.addSettingCards(
            [
                self.shutdownPcCard,
                self.shutdownKwCard,
                self.monitorCountCard,
                self.emptyGraceCard,
                self.monitorWebrtcCard,
                self.webrtcIdleCard,
                self.maxHoursCard,
            ]
        )
        self.vBoxLayout.addWidget(g_shut)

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

    def _on_recorder_toggled(self, checked: bool) -> None:
        if checked and not self._legal_accepted:
            dialog = MessageBox(
                self.t("legal_recorder_title"),
                self.t("legal_recorder_body"),
                self.window(),
            )
            if dialog.exec():
                self._legal_accepted = True
            else:
                self.recorderEnabledCard.setChecked(False)

    # ------------------------------------------------------------------
    # ConfigManager Veri Bağlama
    # ------------------------------------------------------------------
    def load_config(self, data: Dict[str, Any]) -> None:
        self._legal_accepted = bool(data.get("recorder_legal_accepted", False))

        pid = data.get("provider_id", "google_meet")
        default_prov = next(iter(self._provider_map.keys()), "Google Meet")
        self.providerCard.setCurrentText(self._provider_rev.get(pid, default_prov))

        self.muteMicCard.setChecked(bool(data.get("mute_mic_on_join", True)))
        self.muteCamCard.setChecked(bool(data.get("mute_cam_on_join", True)))
        self.fullscreenCard.setChecked(bool(data.get("fullscreen_mode", True)))
        layout_mode = str(data.get("meeting_layout_mode") or "tiled").strip().lower()
        self.tiledCard.setChecked(bool(data.get("auto_tiled_layout", True)) and layout_mode != "auto")
        self.infobarCard.setChecked(bool(data.get("dismiss_chrome_infobar", True)))

        self.cloudEnabledCard.setChecked(bool(data.get("cloud_recording_enabled", False)))
        trigger = data.get("cloud_recording_trigger", "first_participant")
        self.cloudTriggerCard.setCurrentText(
            self._cloud_trigger_rev.get(trigger, self.t("opt_first_participant"))
        )
        self.stopCloudCard.setChecked(bool(data.get("stop_cloud_recording_before_end", True)))

        self.recorderEnabledCard.setChecked(bool(data.get("recorder_bot_enabled", False)))
        self.recorderNameCard.setText(str(data.get("recorder_bot_name") or "QuorumDesk Recorder"))
        self.recorderDirCard.setText(str(data.get("recorder_output_dir") or ""))
        self.recorderDisclaimerCard.setChecked(bool(data.get("recorder_send_disclaimer", True)))

        self.renewEnabledCard.setChecked(bool(data.get("auto_renew_enabled", False)))
        self.renewLimitCard.setValue(int(data.get("auto_renew_limit_min") or 60))
        self.renewLeadCard.setValue(int(data.get("auto_renew_lead_min") or 2))

        self.shutdownPcCard.setChecked(bool(data.get("shutdown_pc_on_end", True)))
        self.shutdownKwCard.setText(str(data.get("shutdown_keyword") or "!kapat"))
        self.monitorCountCard.setChecked(bool(data.get("monitor_participant_count", True)))
        self.emptyGraceCard.setValue(int(data.get("empty_room_grace_sec") or 120))
        self.monitorWebrtcCard.setChecked(bool(data.get("monitor_webrtc", True)))
        self.webrtcIdleCard.setValue(int(data.get("webrtc_idle_sec") or 600))
        max_hours = data.get("max_session_hours", 4.0)
        self.maxHoursCard.setValue(float(4.0 if max_hours is None else max_hours))

    def collect_config(self) -> Dict[str, Any]:
        renew_limit = int(self.renewLimitCard.value())
        renew_lead = int(self.renewLeadCard.value())
        if renew_lead >= renew_limit:
            renew_lead = max(1, renew_limit - 1)
            self.renewLeadCard.setValue(renew_lead)

        tiled_enabled = self.tiledCard.isChecked()
        return {
            "provider_id": self._provider_map.get(
                self.providerCard.currentText(), "google_meet"
            ),
            "mute_mic_on_join": self.muteMicCard.isChecked(),
            "mute_cam_on_join": self.muteCamCard.isChecked(),
            "fullscreen_mode": self.fullscreenCard.isChecked(),
            "auto_tiled_layout": tiled_enabled,
            "meeting_layout_mode": "tiled" if tiled_enabled else "auto",
            "dismiss_chrome_infobar": self.infobarCard.isChecked(),
            "cloud_recording_enabled": self.cloudEnabledCard.isChecked(),
            "cloud_recording_trigger": self._cloud_trigger_map.get(
                self.cloudTriggerCard.currentText(), "first_participant"
            ),
            "stop_cloud_recording_before_end": self.stopCloudCard.isChecked(),
            "recorder_bot_enabled": self.recorderEnabledCard.isChecked(),
            "recorder_bot_name": self.recorderNameCard.text().strip() or "QuorumDesk Recorder",
            "recorder_output_dir": self.recorderDirCard.text().strip(),
            "recorder_send_disclaimer": self.recorderDisclaimerCard.isChecked(),
            "recorder_legal_accepted": self._legal_accepted,
            "auto_renew_enabled": self.renewEnabledCard.isChecked(),
            "auto_renew_limit_min": renew_limit,
            "auto_renew_lead_min": renew_lead,
            "shutdown_pc_on_end": self.shutdownPcCard.isChecked(),
            "shutdown_keyword": self.shutdownKwCard.text().strip() or "!kapat",
            "monitor_participant_count": self.monitorCountCard.isChecked(),
            "empty_room_grace_sec": int(self.emptyGraceCard.value()),
            "monitor_webrtc": self.monitorWebrtcCard.isChecked(),
            "webrtc_idle_sec": int(self.webrtcIdleCard.value()),
            "max_session_hours": float(self.maxHoursCard.value()),
        }