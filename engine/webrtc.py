import logging
import time
from typing import Any, Dict, Optional

from core.paths import APP_NAME

logger = logging.getLogger(APP_NAME)

# Playwright context.add_init_script() ile sayfa açılmadan önce enjekte edilir.
WEBRTC_HOOK_JS = """
(() => {
    if (window.__qd_webrtc_hooked) return;
    const OrigPC = window.RTCPeerConnection || window.webkitRTCPeerConnection;
    if (!OrigPC) return;

    window.__qd_webrtc_hooked = true;
    window.__qd_pcs = [];

    const WrappedPC = new Proxy(OrigPC, {
        construct(target, args, newTarget) {
            const pc = Reflect.construct(target, args, newTarget);
            (window.__qd_pcs ||= []).push(pc);
            return pc;
        }
    });

    window.RTCPeerConnection = WrappedPC;
    if (window.webkitRTCPeerConnection) {
        window.webkitRTCPeerConnection = WrappedPC;
    }
})();
"""

_COLLECT_STATS_JS = """
async () => {
    const activePcs = (window.__qd_pcs || []).filter(
        (pc) => pc && pc.connectionState !== 'closed' && pc.signalingState !== 'closed'
    );
    window.__qd_pcs = activePcs;

    let inboundBytes = 0;
    let outboundBytes = 0;
    let maxAudioLevel = 0;
    let openConnections = 0;

    for (const pc of activePcs) {
        if (pc.connectionState === 'failed' || pc.connectionState === 'disconnected') {
            continue;
        }
        openConnections++;
        try {
            const stats = await pc.getStats();
            stats.forEach((r) => {
                if (r.type === 'inbound-rtp') {
                    if (typeof r.bytesReceived === 'number') inboundBytes += r.bytesReceived;
                    if (typeof r.audioLevel === 'number' && r.audioLevel > maxAudioLevel) {
                        maxAudioLevel = r.audioLevel;
                    }
                } else if (r.type === 'outbound-rtp') {
                    if (typeof r.bytesSent === 'number') outboundBytes += r.bytesSent;
                } else if (r.type === 'media-source' && r.kind === 'audio') {
                    if (typeof r.audioLevel === 'number' && r.audioLevel > maxAudioLevel) {
                        maxAudioLevel = r.audioLevel;
                    }
                }
            });
        } catch (_) {}
    }

    return {
        openConnections,
        inboundBytes,
        outboundBytes,
        totalBytes: inboundBytes + outboundBytes,
        maxAudioLevel,
    };
}
"""


class WebRTCMonitor:
    """Gelen ve giden WebRTC ses/video akışını izleyerek sessiz oturumları yakalar."""

    def __init__(self, bytes_delta_threshold: int = 8000, audio_threshold: float = 0.015) -> None:
        self._bytes_delta_threshold = bytes_delta_threshold
        self._audio_threshold = audio_threshold
        self._last_total_bytes: Optional[int] = None
        self._last_active_ts: float = time.monotonic()
        self.last_stream_active: bool = True
        self.prompt_sent_ts: float = 0.0

    def reset_activity(self) -> None:
        self._last_total_bytes = None
        self._last_active_ts = time.monotonic()
        self.prompt_sent_ts = 0.0
        self.last_stream_active = True

    def seconds_idle(self) -> float:
        return max(0.0, time.monotonic() - self._last_active_ts)

    def sample(self, page) -> Dict[str, Any]:
        """Sayfadaki WebRTC istatistiklerini okur ve aktivite durumunu günceller."""
        empty = {
            "openConnections": 0,
            "bytesDelta": 0,
            "inboundBytes": 0,
            "outboundBytes": 0,
            "maxAudioLevel": 0.0,
            "active": False,
        }
        if page is None or page.is_closed():
            self.last_stream_active = False
            return empty

        try:
            data = page.evaluate(_COLLECT_STATS_JS)
        except Exception as exc:
            logger.debug("WebRTC sample hatası: %s", exc)
            return empty

        if not isinstance(data, dict):
            return empty

        open_conns = int(data.get("openConnections", 0))
        inbound_bytes = int(data.get("inboundBytes", 0))
        outbound_bytes = int(data.get("outboundBytes", 0))
        total_bytes = int(data.get("totalBytes", inbound_bytes + outbound_bytes))
        max_audio = float(data.get("maxAudioLevel", 0.0))

        is_warmup = self._last_total_bytes is None
        if is_warmup or total_bytes < self._last_total_bytes:
            delta = 0
        else:
            delta = total_bytes - self._last_total_bytes
        self._last_total_bytes = total_bytes

        is_active = open_conns > 0 and (
            is_warmup
            or delta >= self._bytes_delta_threshold
            or max_audio >= self._audio_threshold
        )
        self.last_stream_active = is_active

        if is_active:
            self._last_active_ts = time.monotonic()
            self.prompt_sent_ts = 0.0

        return {
            "openConnections": open_conns,
            "bytesDelta": delta,
            "inboundBytes": inbound_bytes,
            "outboundBytes": outbound_bytes,
            "maxAudioLevel": max_audio,
            "active": is_active,
        }