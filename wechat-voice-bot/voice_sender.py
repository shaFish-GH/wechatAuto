# -*- coding: utf-8 -*-
"""
免费「原生语音条」发送模块：虚拟声卡回环 + 模拟按住录音。

原理（微信 4.1.9+ 支持「按住右Alt」发语音）：
  1. VB-Cable 虚拟声卡把 TTS 声音「喂」给微信当麦克风；
  2. 按住右 Alt（VK_RMENU）触发微信「按住说话」录音；
  3. 同时把音频播放到虚拟声卡的「CABLE Input」播放设备（内部回环到麦克风）；
  4. 松开右 Alt，微信把录到的声音作为「原生波形语音条」发出。

前置要求（缺一不可）：
  1. 安装 VB-Cable 虚拟声卡驱动（VBCABLE_Setup_x64.exe），装完重启；
  2. 安装 ffmpeg 并加入系统 PATH；
  3. Windows 声音设置 → 输入设备选「CABLE Output」（把虚拟声卡设为默认麦克风）。
"""

import subprocess
import threading
import time
import wave
from contextlib import contextmanager

import numpy as np
import sounddevice as sd

# 微信语音条默认最短保持时间；微信 4.2.0.13 上 1.5 秒可能提示“说话时间太短”，
# 默认用 2.2 秒，但允许用户在设置里下调到 1.5 秒。
MIN_VOICE_HOLD = 2.2

try:
    import win32api
    import win32con
except ImportError:  # pragma: no cover
    win32api = None
    win32con = None

VK_RMENU = 0xA5  # 右 Alt 虚拟键码


_cable_playback_id = None


def find_cable_playback_device():
    """查找 VB-Cable 的「CABLE Input」播放设备 id，找不到返回 None。"""
    global _cable_playback_id
    if _cable_playback_id is not None:
        return _cable_playback_id
    devices = sd.query_devices()
    for i, d in enumerate(devices):
        if d.get("max_output_channels", 0) > 0 and "cable" in d.get("name", "").lower():
            _cable_playback_id = i
            return i
    return None


def mp3_to_wav(mp3_path, wav_path, sample_rate=16000):
    """用 ffmpeg 把 mp3 转成单声道 wav。"""
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", mp3_path, "-ar", str(sample_rate),
         "-ac", "1", "-f", "wav", wav_path],
        check=True, capture_output=True,
    )
    return wav_path


def _read_wav(wav_path):
    with wave.open(wav_path, "rb") as w:
        fs = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data.astype(np.float32) / 32768.0, fs


def _capture_devices():
    from pycaw.constants import AudioDeviceState
    from pycaw.pycaw import AudioUtilities

    found = []
    for device in AudioUtilities.GetAllDevices():
        name = device.FriendlyName or ""
        if device.state != AudioDeviceState.Active:
            continue
        if AudioUtilities.GetEndpointDataFlow(device.id) != "eCapture":
            continue
        found.append(device)
    return found


def _same_device_name(short_name, full_name):
    short_name = (short_name or "").strip()
    full_name = (full_name or "").strip()
    return bool(short_name) and (full_name == short_name or full_name.startswith(short_name) or short_name.startswith(full_name))


_mic_ids = {}
_mic_gate = threading.Lock()


def warm_mic_cache():
    """提前查出虚拟麦克风，正式录音时不用再枚举设备。"""
    if _mic_ids.get("cable"):
        return
    devices = _capture_devices()
    cable = next((item for item in devices if "cable output" in (item.FriendlyName or "").lower() and "point" not in (item.FriendlyName or "").lower()), None)
    if cable is None:
        return
    current_name = sd.query_devices(sd.default.device[0])["name"]
    previous = next((item for item in devices if _same_device_name(current_name, item.FriendlyName)), None)
    _mic_ids["cable"] = cable.id
    _mic_ids["previous"] = previous.id if previous is not None else ""


@contextmanager
def cable_as_default_microphone():
    """发语音前把系统默认麦克风换成 CABLE Output，结束后改回原来的麦克风。"""
    from pycaw.constants import ERole
    from pycaw.pycaw import AudioUtilities

    roles = [ERole.eConsole, ERole.eMultimedia, ERole.eCommunications]
    cable_id = _mic_ids.get("cable")
    previous_id = _mic_ids.get("previous")
    if not cable_id:
        devices = _capture_devices()
        cable = next((item for item in devices if "cable output" in (item.FriendlyName or "").lower() and "point" not in (item.FriendlyName or "").lower()), None)
        if cable is None:
            raise RuntimeError("未找到 VB-Cable 的 CABLE Output。请确认虚拟声卡已安装并重启过电脑。")
        current_name = sd.query_devices(sd.default.device[0])["name"]
        previous = next((item for item in devices if _same_device_name(current_name, item.FriendlyName)), None)
        cable_id = cable.id
        previous_id = previous.id if previous is not None else ""
        _mic_ids["cable"] = cable_id
        _mic_ids["previous"] = previous_id
    AudioUtilities.SetDefaultDevice(cable_id, roles)
    try:
        yield
    finally:
        if previous_id and previous_id != cable_id:
            try:
                AudioUtilities.SetDefaultDevice(previous_id, roles)
            except Exception:
                pass


def _hold_record(hold=True):
    """按下/松开右 Alt。必须带扩展键标志，否则系统会当成左 Alt，微信不会开始录音。"""
    if win32api is None or win32con is None:
        raise RuntimeError("缺少 pywin32，请安装：pip install pywin32")
    scan = win32api.MapVirtualKey(VK_RMENU, 0)
    flags = win32con.KEYEVENTF_EXTENDEDKEY
    if not hold:
        flags |= win32con.KEYEVENTF_KEYUP
    win32api.keybd_event(VK_RMENU, scan, flags, 0)


class LiveVoice:
    """边收到音频边按住右 Alt 录音。调用方先 arm，再 feed，最后 finish。"""

    def __init__(self, sample_rate, activate=None, min_hold=MIN_VOICE_HOLD):
        self.rate = int(sample_rate)
        self.activate = activate
        try:
            self.min_hold = max(1.5, min(3.0, float(min_hold if min_hold is not None else MIN_VOICE_HOLD)))
        except (TypeError, ValueError):
            self.min_hold = MIN_VOICE_HOLD
        self.started_at = None
        self._pending = np.empty(0, dtype=np.float32)
        self._pre = np.empty(0, dtype=np.float32)
        self._lock = threading.Lock()
        self._started = False
        self._alt_down = False
        self._alt_at = 0.0
        self._speech_frames = 0
        self._skip_silence = True
        self._stream = None
        self._mic_cm = None
        self._device = None
        self._arm_lock = threading.Lock()
        self._gate_held = False

    def arm(self):
        with self._arm_lock:
            if self._mic_cm is not None:
                return
            _mic_gate.acquire()
            self._gate_held = True
            try:
                self._mic_cm = cable_as_default_microphone()
                self._mic_cm.__enter__()
                if self.activate is not None:
                    self.activate()
                self._device = find_cable_playback_device()
                if self._device is None:
                    raise RuntimeError("未找到 VB-Cable 的 CABLE Input。请确认虚拟声卡已安装并重启过电脑。")
            except Exception:
                mic = self._mic_cm
                self._mic_cm = None
                if mic is not None:
                    try:
                        mic.__exit__(None, None, None)
                    except Exception:
                        pass
                self._release_gate()
                raise

    def arm_and_hold(self):
        """先把麦克风和聊天窗口准备好。真正的声音到了再按右 Alt。"""
        self.arm()

    def feed(self, pcm):
        if not pcm:
            return
        if len(pcm) % 2:
            pcm = pcm[:-1]
        if not pcm:
            return
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if self._skip_silence:
            loud = np.flatnonzero(np.abs(samples) > (500 / 32768.0))
            if loud.size == 0:
                self._pre = np.concatenate([self._pre, samples])[-int(self.rate * 0.02):]
                return
            self._skip_silence = False
            samples = np.concatenate([self._pre, samples])
            self._pre = np.empty(0, dtype=np.float32)
        with self._lock:
            self._pending = np.concatenate([self._pending, samples])
            self._speech_frames += len(samples)
            ready = self._speech_frames >= int(self.rate * 0.04)
        if ready:
            self._begin()

    def _callback(self, outdata, frames, _time_info, _status):
        with self._lock:
            take = min(frames, len(self._pending))
            if take:
                outdata[:take, 0] = self._pending[:take]
                self._pending = self._pending[take:]
            else:
                take = 0
        if take < frames:
            outdata[take:, 0] = 0

    def _begin(self):
        if self._mic_cm is None:
            self.arm()
        if self.activate is not None:
            ok = self.activate()
            if ok is False:
                time.sleep(0.2)
                ok = self.activate()
                if ok is False:
                    raise RuntimeError("聊天窗口或输入框没有就绪，未开始录音")
        with self._arm_lock:
            if self._started:
                return
            self._started = True
        # 输入框刚设完焦点，等微信的消息循环接住焦点再按右 Alt。
        time.sleep(0.12)
        _hold_record(True)
        self._alt_down = True
        self._alt_at = time.perf_counter()
        self.started_at = self._alt_at
        time.sleep(0.08)
        self._stream = sd.OutputStream(
            samplerate=self.rate,
            channels=1,
            dtype="float32",
            device=self._device,
            callback=self._callback,
            blocksize=512,
        )
        self._stream.start()

    def _drop_tail(self):
        with self._lock:
            samples = self._pending
            if len(samples) == 0:
                return
            loud = np.flatnonzero(np.abs(samples) > (500 / 32768.0))
            if loud.size == 0:
                self._speech_frames -= len(samples)
                self._pending = np.empty(0, dtype=np.float32)
                return
            keep = min(len(samples), int(loud[-1]) + 1 + int(self.rate * 0.04))
            dropped = len(samples) - keep
            if dropped > 0:
                self._pending = samples[:keep]
                self._speech_frames -= dropped

    def finish(self):
        try:
            if not self._started:
                with self._lock:
                    has_audio = self._speech_frames > 0
                if not has_audio:
                    raise RuntimeError("MiniMax 没有返回音频")
                self._begin()
            self._drop_tail()
            while True:
                with self._lock:
                    left = len(self._pending)
                if left == 0:
                    break
                time.sleep(0.005)
            stream = self._stream
            self._stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            if not self._alt_down:
                raise RuntimeError("没有按住微信录音")
            dur = max(0.0, self._speech_frames) / float(self.rate or 1)
            remain = max(self.min_hold, dur + 0.2) - (time.perf_counter() - self._alt_at)
            if remain > 0:
                time.sleep(remain)
        finally:
            self.close()

    def _release_gate(self):
        if self._gate_held:
            self._gate_held = False
            try:
                _mic_gate.release()
            except RuntimeError:
                pass

    def close(self):
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        if self._alt_down:
            self._alt_down = False
            try:
                _hold_record(False)
            except Exception:
                pass
        mic = self._mic_cm
        self._mic_cm = None
        if mic is None:
            self._release_gate()
            return

        def restore():
            try:
                mic.__exit__(None, None, None)
            except Exception:
                pass
            finally:
                self._release_gate()

        threading.Thread(target=restore, daemon=True).start()


def send_voice_bar(audio_file, duration=None, cable_device=None, activate=None, min_hold=None):
    """
    发送一条原生语音条。

    :param audio_file: 音频文件路径（mp3 或 wav）
    :param duration: 录音时长（秒），默认按音频实际长度
    :param cable_device: VB-Cable 播放设备 id，None 自动查找
    :param activate: 可选，一个可调用对象，用于先把聊天窗口激活到前台
    :param min_hold: 最短按住秒数，None 用默认值
    :return: 实际录音时长（秒）
    """
    try:
        hold = max(1.5, min(3.0, float(min_hold if min_hold is not None else MIN_VOICE_HOLD)))
    except (TypeError, ValueError):
        hold = MIN_VOICE_HOLD
    # 1. mp3 → wav
    if audio_file.lower().endswith(".mp3"):
        wav_path = audio_file + ".wav"
        mp3_to_wav(audio_file, wav_path)
    else:
        wav_path = audio_file

    audio, fs = _read_wav(wav_path)
    dur = duration or (len(audio) / fs)

    # 2. 定位虚拟声卡播放设备
    if cable_device is None:
        cable_device = find_cable_playback_device()
    if cable_device is None:
        raise RuntimeError("未找到 VB-Cable 的 CABLE Input。请确认虚拟声卡已安装并重启过电脑。")

    # 3. 先换成虚拟麦克风，再把聊天窗口拉到前台，然后才按右 Alt
    last_error = None
    for attempt in range(2):
        try:
            with cable_as_default_microphone():
                if activate is not None:
                    ok = activate()
                    if ok is False:
                        time.sleep(0.2)
                        ok = activate()
                        if ok is False:
                            raise RuntimeError("聊天窗口或输入框没有就绪，未发送语音")
                # 输入框刚设完焦点，等微信的消息循环接住焦点再按右 Alt。
                time.sleep(0.12)
                _hold_record(True)
                try:
                    started = time.perf_counter()
                    time.sleep(0.08)
                    sd.play(audio, fs, device=cable_device)
                    sd.wait()
                    remain = max(hold, dur + 0.2) - (time.perf_counter() - started)
                    if remain > 0:
                        time.sleep(remain)
                finally:
                    _hold_record(False)
            return dur
        except Exception as exc:
            detail = str(exc).strip() or f"{type(exc).__name__} {getattr(exc, 'args', '')}"
            last_error = RuntimeError(f"第{attempt + 1}次录音失败：{detail}")
            time.sleep(0.8)
    raise last_error


if __name__ == "__main__":
    # 自测：检查环境是否就绪
    dev = find_cable_playback_device()
    print("VB-Cable 播放设备 id:", dev)
    print("ffmpeg:", "可用" if subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode == 0 else "不可用")
