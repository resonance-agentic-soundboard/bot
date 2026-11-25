import importlib.metadata
import threading
import time
from typing import Any, Dict, Optional


def get_installed_voice_versions() -> Dict[str, Optional[str]]:
    versions: Dict[str, Optional[str]] = {}
    for pkg in ("discord.py", "discord-ext-voice-recv", "davey", "PyNaCl"):
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except Exception:
            versions[pkg] = None
    return versions


VOICE_LIB_VERSIONS = get_installed_voice_versions()


class VcReceiveStats:
    """Thread-safe counters for raw UDP, transport decrypt, DAVE E2EE, sink RX, and TX packets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.raw_udp_rx_packets: int = 0
        self.raw_udp_rx_rtp: int = 0
        self.raw_udp_rx_other: int = 0
        self.last_raw_udp_ts: float = 0.0
        self.rx_packets_total: int = 0
        self.rx_voice_packets: int = 0
        self.rx_low_rms_frames: int = 0
        self.rx_sub_vad_frames: int = 0
        self.rx_user_none_drops: int = 0
        self.empty_pcm_drops: int = 0
        self.transport_decrypt_errors: int = 0
        self.reader_callback_errors: int = 0
        self.router_errors: int = 0
        self.router_restarts: int = 0
        self.dave_decrypt_errors: int = 0
        self.dave_unmapped_ssrc_drops: int = 0
        self.opus_decode_errors: int = 0
        self.tx_packets_sent: int = 0
        self.tx_bytes_sent: int = 0
        self.tx_errors: int = 0
        self.recent_peak_rms: float = 0.0
        self.last_peak_rms_ts: float = 0.0
        self.last_rx_ts: float = 0.0
        self.last_voice_ts: float = 0.0
        self.last_tx_ts: float = 0.0
        self.last_transport_error: str = ""
        self.last_reader_error: str = ""
        self.last_router_error: str = ""
        self.last_dave_error: str = ""
        self.last_tx_error: str = ""

    def record_raw_udp(self, *, is_rtp: bool) -> None:
        now = time.time()
        with self._lock:
            self.raw_udp_rx_packets += 1
            self.last_raw_udp_ts = now
            if is_rtp:
                self.raw_udp_rx_rtp += 1
            else:
                self.raw_udp_rx_other += 1

    def record_rx(self, *, voice: bool, rms: float = 0.0, sub_vad: bool = False) -> None:
        now = time.time()
        with self._lock:
            self.rx_packets_total += 1
            self.last_rx_ts = now
            if (now - self.last_peak_rms_ts) > 30.0 or rms > self.recent_peak_rms:
                self.recent_peak_rms = rms
                self.last_peak_rms_ts = now
            if voice:
                self.rx_voice_packets += 1
                self.last_voice_ts = now
                if sub_vad:
                    self.rx_sub_vad_frames += 1
            elif rms > 0.0:
                self.rx_low_rms_frames += 1

    def record_user_none(self) -> None:
        with self._lock:
            self.rx_user_none_drops += 1

    def record_empty_pcm(self) -> None:
        with self._lock:
            self.empty_pcm_drops += 1

    def record_transport_error(self, reason: str) -> None:
        with self._lock:
            self.transport_decrypt_errors += 1
            self.last_transport_error = reason[:240]

    def record_reader_error(self, reason: str) -> None:
        with self._lock:
            self.reader_callback_errors += 1
            self.last_reader_error = reason[:240]

    def record_router_error(self, reason: str) -> None:
        with self._lock:
            self.router_errors += 1
            self.last_router_error = reason[:240]

    def record_router_restart(self) -> None:
        with self._lock:
            self.router_restarts += 1

    def record_dave_error(self, reason: str) -> None:
        with self._lock:
            self.dave_decrypt_errors += 1
            self.last_dave_error = reason[:240]

    def record_unmapped_ssrc(self) -> None:
        with self._lock:
            self.dave_unmapped_ssrc_drops += 1

    def record_opus_error(self) -> None:
        with self._lock:
            self.opus_decode_errors += 1

    def record_tx(self, nbytes: int) -> None:
        now = time.time()
        with self._lock:
            self.tx_packets_sent += 1
            self.tx_bytes_sent += max(0, int(nbytes))
            self.last_tx_ts = now

    def record_tx_error(self, reason: str) -> None:
        with self._lock:
            self.tx_errors += 1
            self.last_tx_error = reason[:240]

    def snapshot(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            last_raw_ago = round(now - self.last_raw_udp_ts, 1) if self.last_raw_udp_ts > 0 else None
            last_rx_ago = round(now - self.last_rx_ts, 1) if self.last_rx_ts > 0 else None
            last_tx_ago = round(now - self.last_tx_ts, 1) if self.last_tx_ts > 0 else None
            recent_peak = int(self.recent_peak_rms) if (self.last_peak_rms_ts > 0 and (now - self.last_peak_rms_ts) <= 30.0) else 0
            return {
                "vcRawUdpRxPackets": self.raw_udp_rx_packets,
                "vcRawUdpRxRtp": self.raw_udp_rx_rtp,
                "vcRawUdpRxOther": self.raw_udp_rx_other,
                "vcLastRawUdpAgoSec": last_raw_ago,
                "vcRxPackets": self.rx_packets_total,
                "vcRxVoicePackets": self.rx_voice_packets,
                "vcLowRmsFrames": self.rx_low_rms_frames,
                "vcSubVadFrames": self.rx_sub_vad_frames,
                "vcRecentPeakRms": recent_peak,
                "vcUserNoneDrops": self.rx_user_none_drops,
                "vcEmptyPcmDrops": self.empty_pcm_drops,
                "vcTransportDecryptErrors": self.transport_decrypt_errors,
                "vcReaderErrors": self.reader_callback_errors,
                "vcRouterErrors": self.router_errors,
                "vcRouterRestarts": self.router_restarts,
                "vcDaveErrors": self.dave_decrypt_errors,
                "vcUnmappedSsrcDrops": self.dave_unmapped_ssrc_drops,
                "vcOpusErrors": self.opus_decode_errors,
                "vcTxPackets": self.tx_packets_sent,
                "vcTxBytes": self.tx_bytes_sent,
                "vcTxErrors": self.tx_errors,
                "vcLastTransportError": self.last_transport_error or None,
                "vcLastReaderError": self.last_reader_error or None,
                "vcLastRouterError": self.last_router_error or None,
                "vcLastDaveError": self.last_dave_error or None,
                "vcLastTxError": self.last_tx_error or None,
                "vcLastRxAgoSec": last_rx_ago,
                "vcLastTxAgoSec": last_tx_ago,
            }


class SyntheticVcUser:
    """Fallback identity when Discord's non-privileged member cache lacks a speaker's Member object."""

    def __init__(self, user_id: int) -> None:
        self.id = int(user_id)
        self.name = f"User-{str(user_id)[-4:]}"
        self.display_name = self.name
        self.bot = False
        self.display_avatar = None


vc_rx_stats = VcReceiveStats()
