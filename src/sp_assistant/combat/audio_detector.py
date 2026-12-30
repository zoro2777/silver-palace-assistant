"""Pure-Python Windows WASAPI loopback audio transient detector for AV combat flash fusion.

Zero external binary dependencies (uses standard Windows CoreAudio COM via ctypes + NumPy FFT),
so PyInstaller bundles stay self-contained and cleanly degrade to visual-only when muted/headless.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class AudioFlashCue:
    """Detected high-frequency metallic/warning transient in game audio."""

    timestamp: float
    strength: float
    hf_ratio: float
    rms: float


class AudioSpectralAnalyzer:
    """Lightweight FFT spectral-flux detector targeting yellow/red enemy warning chimes.

    Yellow parry (谐振) and red dodge-counter (闪避反击) audio cues exhibit a crisp
    high-frequency metallic/harmonic transient (2.2 kHz - 6.8 kHz) standing out above
    broadband combat rumble (150 Hz - 1.8 kHz).
    """

    def __init__(
        self,
        sample_rate: int = 48000,
        *,
        ema_alpha: float = 0.18,
        flux_ratio_threshold: float = 2.35,
        min_hf_ratio: float = 0.30,
        min_rms: float = 0.012,
        cooldown_sec: float = 0.35,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.ema_alpha = ema_alpha
        self.flux_ratio_threshold = flux_ratio_threshold
        self.min_hf_ratio = min_hf_ratio
        self.min_rms = min_rms
        self.cooldown_sec = cooldown_sec
        self._hf_ema: float | None = None
        self._frames: int = 0
        self._last_cue_ts: float = -1e9

    def reset(self) -> None:
        self._hf_ema = None
        self._frames = 0
        self._last_cue_ts = -1e9

    def process_pcm(self, mono_float32: np.ndarray, now: float | None = None) -> AudioFlashCue | None:
        """Analyze a mono float32 PCM chunk (values in [-1, 1]) and emit AudioFlashCue on chime."""
        ts = time.monotonic() if now is None else now
        if mono_float32 is None or mono_float32.size < 128:
            return None

        samples = np.asarray(mono_float32, dtype=np.float32)
        rms = float(np.sqrt(np.mean(samples * samples)))
        if rms < self.min_rms:
            if self._hf_ema is not None:
                self._hf_ema *= 1.0 - self.ema_alpha * 0.5
            self._frames += 1
            return None

        n = samples.size
        window = np.hanning(n).astype(np.float32)
        mag = np.abs(np.fft.rfft(samples * window))
        freqs = np.fft.rfftfreq(n, d=1.0 / self.sample_rate)

        hf_mask = (freqs >= 2200.0) & (freqs <= 6800.0)
        lf_mask = (freqs >= 150.0) & (freqs <= 1800.0)
        hf_energy = float(np.mean(mag[hf_mask] ** 2)) if np.any(hf_mask) else 0.0
        lf_energy = float(np.mean(mag[lf_mask] ** 2)) if np.any(lf_mask) else 1e-12
        hf_ratio = hf_energy / (hf_energy + lf_energy + 1e-12)

        self._frames += 1
        base = hf_energy if self._hf_ema is None else max(self._hf_ema, 1e-9)
        flux_ratio = hf_energy / base

        if self._hf_ema is None:
            self._hf_ema = hf_energy
        else:
            capped = min(hf_energy, self._hf_ema * 2.0 + 1e-6)
            self._hf_ema = (1.0 - self.ema_alpha) * self._hf_ema + self.ema_alpha * capped

        if (
            self._frames >= 2
            and flux_ratio >= self.flux_ratio_threshold
            and hf_ratio >= self.min_hf_ratio
            and (ts - self._last_cue_ts) >= self.cooldown_sec
        ):
            self._last_cue_ts = ts
            strength = min(1.0, (flux_ratio / self.flux_ratio_threshold) * 0.6 + hf_ratio * 0.4)
            return AudioFlashCue(
                timestamp=ts,
                strength=round(strength, 3),
                hf_ratio=round(hf_ratio, 3),
                rms=round(rms, 4),
            )
        return None


# --- Minimal Windows CoreAudio WASAPI Loopback COM definitions (Win32 only) ---

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> _GUID:
        import uuid

        u = uuid.UUID(text)
        b = u.bytes_le
        g = cls()
        ctypes.memmove(ctypes.byref(g), b, 16)
        return g


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


def _com_vtable_fn(obj_ptr: ctypes.c_void_p, index: int, restype, *argtypes):
    vtable = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return fn_type(vtable[index])


class WasapiAudioCueWatcher:
    """Background Windows WASAPI loopback listener feeding AudioSpectralAnalyzer.

    Degrades gracefully to a silent no-op if COM/WASAPI is unavailable, headless, or muted.
    """

    def __init__(self, analyzer: AudioSpectralAnalyzer | None = None) -> None:
        self.analyzer = analyzer or AudioSpectralAnalyzer()
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_cue: AudioFlashCue | None = None
        self.available: bool = False
        self.chunks_processed: int = 0
        self.cues_detected: int = 0

    def start(self) -> None:
        if sys.platform != "win32":
            self.available = False
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.analyzer.reset()
        self.chunks_processed = 0
        self.cues_detected = 0
        with self._lock:
            self._last_cue = None
        self._thread = threading.Thread(target=self._run_loopback, name="sp_wasapi_watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None

    def inject_cue(self, cue: AudioFlashCue) -> None:
        """Allow deterministic tests or external audio sources to post an audio flash cue."""
        with self._lock:
            self._last_cue = cue
            self.cues_detected += 1

    def get_recent_cue(self, now: float | None = None, window_sec: float = 0.20) -> AudioFlashCue | None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            if self._last_cue is None:
                return None
            if (ts - self._last_cue.timestamp) <= window_sec:
                return self._last_cue
            return None

    def _run_loopback(self) -> None:
        ole32 = ctypes.windll.ole32
        hr_init = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
        com_inited = hr_init in (0, 1)

        enumerator = ctypes.c_void_p()
        device = ctypes.c_void_p()
        audio_client = ctypes.c_void_p()
        capture_client = ctypes.c_void_p()
        wfx_ptr = ctypes.c_void_p()
        started = False

        try:
            clsid_enum = _GUID.from_str("BCDE0395-E52F-467C-8E3D-C4579291692E")
            iid_enum = _GUID.from_str("A95664D2-9614-4F35-A746-DE8DB63617E6")
            iid_audio_client = _GUID.from_str("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
            iid_capture_client = _GUID.from_str("C8ADBD64-E71E-48a0-A4DE-185C395CD317")

            hr = ole32.CoCreateInstance(
                ctypes.byref(clsid_enum),
                None,
                23,  # CLSCTX_ALL
                ctypes.byref(iid_enum),
                ctypes.byref(enumerator),
            )
            if hr != 0 or not enumerator.value:
                return

            # IMMDeviceEnumerator::GetDefaultAudioEndpoint (vtable index 4): eRender=0, eConsole=0
            get_default = _com_vtable_fn(
                enumerator, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
            )
            if get_default(enumerator, 0, 0, ctypes.byref(device)) != 0 or not device.value:
                return

            # IMMDevice::Activate (vtable index 3)
            activate = _com_vtable_fn(
                device,
                3,
                ctypes.c_long,
                ctypes.POINTER(_GUID),
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            if (
                activate(device, ctypes.byref(iid_audio_client), 23, None, ctypes.byref(audio_client)) != 0
                or not audio_client.value
            ):
                return

            # IAudioClient::GetMixFormat (vtable index 8)
            get_mix_fmt = _com_vtable_fn(audio_client, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))
            if get_mix_fmt(audio_client, ctypes.byref(wfx_ptr)) != 0 or not wfx_ptr.value:
                return

            wfx = ctypes.cast(wfx_ptr, ctypes.POINTER(_WAVEFORMATEX)).contents
            sample_rate = int(wfx.nSamplesPerSec) or 48000
            channels = max(1, int(wfx.nChannels))
            bits = int(wfx.wBitsPerSample)
            self.analyzer.sample_rate = sample_rate

            # IAudioClient::Initialize (vtable index 3): AUDCLNT_SHAREMODE_SHARED=0, LOOPBACK=0x00020000
            initialize = _com_vtable_fn(
                audio_client,
                3,
                ctypes.c_long,
                ctypes.c_int,
                wintypes.DWORD,
                ctypes.c_longlong,
                ctypes.c_longlong,
                ctypes.c_void_p,
                ctypes.c_void_p,
            )
            # 100ms buffer duration in 100-ns units = 1_000_000
            if initialize(audio_client, 0, 0x00020000, 1_000_000, 0, wfx_ptr, None) != 0:
                return

            # IAudioClient::GetService (vtable index 14)
            get_service = _com_vtable_fn(
                audio_client, 14, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
            )
            if (
                get_service(audio_client, ctypes.byref(iid_capture_client), ctypes.byref(capture_client)) != 0
                or not capture_client.value
            ):
                return

            # IAudioClient::Start (vtable index 10)
            start_fn = _com_vtable_fn(audio_client, 10, ctypes.c_long)
            if start_fn(audio_client) != 0:
                return
            started = True
            self.available = True

            get_next_packet = _com_vtable_fn(capture_client, 5, ctypes.c_long, ctypes.POINTER(wintypes.UINT))
            get_buffer = _com_vtable_fn(
                capture_client,
                3,
                ctypes.c_long,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(wintypes.UINT),
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.POINTER(ctypes.c_uint64),
            )
            release_buffer = _com_vtable_fn(capture_client, 4, ctypes.c_long, wintypes.UINT)

            while not self._stop_event.is_set():
                pkt_len = wintypes.UINT(0)
                if get_next_packet(capture_client, ctypes.byref(pkt_len)) != 0:
                    break
                if pkt_len.value == 0:
                    self._stop_event.wait(0.010)
                    continue

                while pkt_len.value > 0 and not self._stop_event.is_set():
                    data_ptr = ctypes.c_void_p()
                    num_frames = wintypes.UINT(0)
                    flags = wintypes.DWORD(0)
                    hr_buf = get_buffer(
                        capture_client,
                        ctypes.byref(data_ptr),
                        ctypes.byref(num_frames),
                        ctypes.byref(flags),
                        None,
                        None,
                    )
                    if hr_buf != 0:
                        break
                    try:
                        n_frames = int(num_frames.value)
                        is_silent = bool(flags.value & 0x2)  # AUDCLNT_BUFFERFLAGS_SILENT
                        if n_frames > 0 and not is_silent and data_ptr.value:
                            total_samples = n_frames * channels
                            if bits == 32:
                                raw = (ctypes.c_float * total_samples).from_address(data_ptr.value)
                                arr = np.ctypeslib.as_array(raw).reshape((n_frames, channels))
                                mono = arr.mean(axis=1).astype(np.float32, copy=True)
                            elif bits == 16:
                                raw = (ctypes.c_int16 * total_samples).from_address(data_ptr.value)
                                arr = np.ctypeslib.as_array(raw).reshape((n_frames, channels))
                                mono = (arr.mean(axis=1) / 32768.0).astype(np.float32, copy=True)
                            else:
                                mono = None

                            if mono is not None:
                                self.chunks_processed += 1
                                cue = self.analyzer.process_pcm(mono, now=time.monotonic())
                                if cue is not None:
                                    with self._lock:
                                        self._last_cue = cue
                                        self.cues_detected += 1
                    finally:
                        release_buffer(capture_client, num_frames)

                    if get_next_packet(capture_client, ctypes.byref(pkt_len)) != 0:
                        break
        except Exception:
            self.available = False
        finally:
            if started and audio_client.value:
                try:
                    stop_fn = _com_vtable_fn(audio_client, 11, ctypes.c_long)
                    stop_fn(audio_client)
                except Exception:
                    pass
            if wfx_ptr.value:
                try:
                    ole32.CoTaskMemFree(wfx_ptr)
                except Exception:
                    pass
            for ptr in (capture_client, audio_client, device, enumerator):
                if ptr.value:
                    try:
                        rel_fn = _com_vtable_fn(ptr, 2, wintypes.ULONG)
                        rel_fn(ptr)
                    except Exception:
                        pass
            if com_inited:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass
