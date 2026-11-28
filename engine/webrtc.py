import logging
import time
from typing import Dict

from core.paths import APP_NAME

logger = logging.getLogger(APP_NAME)

# Playwright context.add_init_script() ile sayfa açılmadan önce enjekte edilir.
WEBRTC_HOOK_JS = """
(() => {
    if (window.__qd_webrtc_hooked) return;
    window.__qd_webrtc_hooked = true;
    window.__qd_pcs = [];
    const OrigPC = window.RTCPeerConnection || window.webkitRTCPeerConnection;
    if (!OrigPC) return;

    function WrappedPC(...args) {
        const pc = new OrigPC(...args);
        try {
            window.__qd_pcs.push(pc);
        } catch (e) {}
        return pc;
    }
    WrappedPC.prototype = OrigPC.prototype;
    Object.setPrototypeOf(WrappedPC, OrigPC);
    window.RTCPeerConnection = WrappedPC;
    if (window.webkitRTCPeerConnection) {
        window.webkitRTCPeerConnection = WrappedPC;
    }
})();
"""

_COLLECT_STATS_JS = """
async () => {
    const pcs = window.__qd_pcs || [];
    let totalBytes = 0;
    let maxAudioLevel = 0;
    let openConnections = 0;

    for (const pc of pcs) {
        if (!pc || pc.connectionState === 'closed' || pc.signalingState === 'closed') {
            continue;
        }
        openConnections++;
        try {
            const stats = await pc.getStats();
            stats.forEach((report) => {
                if (report.type === 'inbound-rtp') {
                    if (typeof report.bytesReceived === 'number') {
                        totalBytes += report.bytesReceived;
                    }
                    if (typeof report.audioLevel === 'number' && report.audioLevel > maxAudioLevel) {
                        maxAudioLevel = report.audioLevel;
                    }
                }
            });
        } catch (e) {}
    }
    return {
        openConnections,
        totalBytes,
        maxAudioLevel
    };
}
"""


class WebRTCMonitor:
    """Gelen WebRTC ses ve video akışını izleyerek 'unutulmuş/sessiz' oturumları yakalar."""

    def __init__(self, bytes_delta_threshold: int = 12000, audio_threshold: float = 0.015) -> None:
        self._bytes_delta_threshold = bytes_delta_threshold
        self._audio_threshold = audio_threshold
        self._last_total_bytes: int = 0
        self._last_active_ts: float = time.monotonic()
        self.last_stream_active: bool = True
        self.prompt_sent_ts: float = 0.0

    def reset_activity(self) -> None:
        self._last_active_ts = time.monotonic()
        self.prompt_sent_ts = 0.0
        self.last_stream_active = True

    def seconds_idle(self) -> float:
        return max(0.0, time.monotonic() - self._last_active_ts)

    def sample(self, page) -> Dict[str, float]:
        """Sayfadaki WebRTC istatistiklerini okur ve aktivite durumunu günceller."""
        try:
            data = page.evaluate(_COLLECT_STATS_JS)
        except Exception as exc:
            logger.debug("WebRTC sample hatası: %s", exc)
            return {"openConnections": 0, "bytesDelta": 0, "maxAudioLevel": 0.0, "active": False}

        total_bytes = int(data.get("totalBytes", 0))
        max_audio = float(data.get("maxAudioLevel", 0.0))
        open_conns = int(data.get("openConnections", 0))

        # Yeni oda veya yeniden bağlanma durumunda sayaç sıfırlanabilir
        if total_bytes < self._last_total_bytes:
            delta = total_bytes
        else:
            delta = total_bytes - self._last_total_bytes
        self._last_total_bytes = total_bytes

        # Yalnızca keep-alive paketleri (birkaç KB) değil gerçek medya/ses akışı var mı?
        is_active = open_conns > 0 and (
            delta >= self._bytes_delta_threshold or max_audio >= self._audio_threshold
        )
        self.last_stream_active = is_active

        if is_active:
            self._last_active_ts = time.monotonic()
            self.prompt_sent_ts = 0.0

        return {
            "openConnections": open_conns,
            "bytesDelta": delta,
            "maxAudioLevel": max_audio,
            "active": is_active,
        }