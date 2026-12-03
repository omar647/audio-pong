import argparse
import csv
import json
import math
import os
import platform
import queue
import shutil
import subprocess
import threading
import random
import time
import wave
from collections import deque

import numpy as np
import sounddevice as sd
from pythonosc import dispatcher, osc_server, udp_client

FIELD_W, FIELD_H = 800, 450
MIC_RATE = 16000
MIC_BLOCK = 256
AUDIO_WIN = 800
HERE = os.path.dirname(os.path.abspath(__file__))
LEVEL_NAMES = {1: "easy", 2: "hard", 3: "insane"}

parser = argparse.ArgumentParser(description="Audio pong player")
parser.add_argument("mode", choices=["p1", "p2"])
parser.add_argument("--host_ip", type=str, default="127.0.0.1")
parser.add_argument("--host_port", type=int)
parser.add_argument("--player_ip", type=str, default="127.0.0.1")
parser.add_argument("--player_port", type=int)
parser.add_argument("--step", type=float, default=50, help="pixels the paddle moves per up/down")
parser.add_argument("--gate", type=float, help="mic volume threshold (RMS); default is auto")
parser.add_argument("--input_device", type=str)
parser.add_argument("--output_device", type=str)
parser.add_argument("--speakers", action="store_true", help="ignore commands while the game is talking (use if not on headphones)")
parser.add_argument("--debug", action="store_true")
args = parser.parse_args()

ME = 1 if args.mode == "p1" else 2
OPP = 3 - ME
HOST_PORT = args.host_port or (5005 if ME == 1 else 5006)
PLAYER_PORT = args.player_port or (5007 if ME == 1 else 5008)
MY_X = 50.0 if ME == 1 else FIELD_W - 50.0


def device_arg(value):
    if value is None:
        return None
    return int(value) if value.isdigit() else value


class Game:
    def __init__(self):
        self.state = None
        self.level = None
        self.speeds = deque(maxlen=15)
        self.ball_x, self.ball_y = FIELD_W / 2, FIELD_H / 2
        self.ball_vx = 0.0
        self.ball_time = 0.0
        self.paddle = {1: 225.0, 2: 225.0}
        self.scores = [0, 0]
        self.powerup = 0
        self.big = {1: False, 2: False}
        self.rally = 0
        self.cross_err = None
        self.show_opp = True
        self.lined = False


game = Game()


class Log:

    FIELDS = ["t", "mode", "level", "event", "mine", "theirs", "paddle_y", "ball_y", "error_px", "rally", "seconds", "detail"]

    def __init__(self):
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        self.path = os.path.join(HERE, "logs", time.strftime(f"p{ME}-%Y%m%d-%H%M%S.csv"))
        self.start = time.time()
        self.lock = threading.Lock()
        with open(self.path, "w", newline="") as f:
            csv.writer(f).writerow(self.FIELDS)

    def write(self, event, mode="game", **kw):
        row = dict(t=round(time.time() - self.start, 3), mode=mode, level=game.level, event=event,
                   mine=game.scores[ME - 1], theirs=game.scores[OPP - 1])
        row.update({k: round(v, 1) if isinstance(v, float) else v for k, v in kw.items()})
        with self.lock, open(self.path, "a", newline="") as f:
            csv.DictWriter(f, self.FIELDS).writerow(row)


log = Log()


class Voice:

    def __init__(self):
        self.q = queue.Queue()
        self.proc = None
        self.lock = threading.Lock()
        self.busy_until = 0.0
        self.system = platform.system()
        self.engine = None
        if self.system not in ("Darwin", "Windows") and not (shutil.which("espeak") or shutil.which("spd-say")):
            try:
                import pyttsx3
                self.engine = pyttsx3.init()
            except Exception:
                pass
        threading.Thread(target=self._run, daemon=True).start()

    def _command(self, text):
        if self.system == "Darwin":
            return ["say", "-r", "235", text]
        if self.system == "Windows":
            safe = text.replace("'", "''")
            return ["powershell", "-NoProfile", "-Command",
                    "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Rate=2; $s.Speak('" + safe + "')"]
        if shutil.which("espeak"):
            return ["espeak", "-s", "190", text]
        if shutil.which("spd-say"):
            return ["spd-say", "-w", text]
        return None

    def say(self, text, interrupt=True, done=None):
        print("[voice] " + text)
        if interrupt:
            while not self.q.empty():
                try:
                    _, ev = self.q.get_nowait()
                    if ev:
                        ev.set()
                except queue.Empty:
                    break
            with self.lock:
                if self.proc and self.proc.poll() is None:
                    self.proc.terminate()
        self.busy_until = time.time() + 0.5
        self.q.put((text, done))

    def say_and_wait(self, text):
        ev = threading.Event()
        self.say(text, interrupt=True, done=ev)
        ev.wait(15)

    def speaking(self):
        return time.time() < self.busy_until

    def _run(self):
        while True:
            text, done = self.q.get()
            self.busy_until = time.time() + 60
            cmd = self._command(text)
            try:
                if cmd:
                    with self.lock:
                        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self.proc.wait()
                elif self.engine:
                    self.engine.say(text)
                    self.engine.runAndWait()
            except Exception as e:
                print("[voice] error: " + str(e))
            self.busy_until = time.time() + 0.35
            if done:
                done.set()


voice = Voice()


class Synth:

    BALL_HARMONICS = np.array([1.0, 0.5, 0.33, 0.2, 0.1])
    PADDLE_HARMONICS = np.array([1.0, 0.0, 0.11, 0.0, 0.04])
    OPP_HARMONICS = np.array([1.0, 0.0, 0.0, 0.3])

    def __init__(self):
        self.stream = sd.OutputStream(channels=2, dtype="float32", blocksize=256, latency="low",
                                      device=device_arg(args.output_device), callback=self._callback)
        self.sr = int(self.stream.samplerate)
        self.lock = threading.Lock()
        self.master = 0.4 if args.speakers else 0.8
        self.target = dict(ball_f=220.0, ball_amp=0.0, ball_pan=0.5, pulse=0.0,
                           pad_f=220.0, pad_amp=0.0, pad_pan=0.1 if ME == 1 else 0.9, wobble=0.0,
                           opp_f=220.0, opp_amp=0.0, opp_pan=0.9 if ME == 1 else 0.1)
        self.cur = dict(self.target)
        self.ph_ball = self.ph_pad = self.ph_pulse = self.ph_wobble = self.ph_opp = self.ph_trem = 0.0
        self.sounds = []
        self.hit_sample = self._load_wav(os.path.join(HERE, "hit.wav"))
        self.stream.start()

    def _load_wav(self, path):
        try:
            with wave.open(path, "rb") as w:
                n, ch, width, rate = w.getnframes(), w.getnchannels(), w.getsampwidth(), w.getframerate()
                raw = w.readframes(n)
            dtype = {1: np.uint8, 2: np.int16, 4: np.int32}[width]
            data = np.frombuffer(raw, dtype=dtype).astype(np.float32)
            if width == 1:
                data = (data - 128) / 128
            else:
                data /= float(2 ** (8 * width - 1))
            data = data.reshape(-1, ch).mean(axis=1)
            t_new = np.arange(int(len(data) * self.sr / rate)) / self.sr
            return np.interp(t_new, np.arange(len(data)) / rate, data).astype(np.float32)
        except Exception:
            return None

    def set(self, **kw):
        self.target.update(kw)

    def play(self, mono, pan=0.5, gain=1.0):
        mono = np.asarray(mono, dtype=np.float32) * gain
        stereo = np.stack([mono * math.cos(pan * math.pi / 2), mono * math.sin(pan * math.pi / 2)], axis=1)
        with self.lock:
            self.sounds.append([stereo, 0])

    def _tone(self, freq, dur, harmonics=(1.0,), attack=0.005, decay=None):
        t = np.arange(int(self.sr * dur)) / self.sr
        wave_ = sum(a * np.sin(2 * np.pi * freq * (k + 1) * t) for k, a in enumerate(harmonics))
        env = np.minimum(1.0, t / attack)
        env *= np.exp(-t / decay) if decay else np.minimum(1.0, (dur - t) / 0.02)
        return wave_ * env

    def _seq(self, notes, dur, gap=0.0, **kw):
        parts = []
        for f in notes:
            parts.append(self._tone(f, dur, **kw))
            parts.append(np.zeros(int(self.sr * gap)))
        return np.concatenate(parts)

    def bounce(self, top, pan):
        self.play(self._tone(1600 if top else 520, 0.06, (1.0, 0.3), decay=0.015), pan, 0.5)

    def paddle_hit(self, mine):
        pan = (0.05 if ME == 1 else 0.95) if mine else (0.95 if ME == 1 else 0.05)
        if mine and self.hit_sample is not None:
            self.play(self.hit_sample, pan, 0.9)
        else:
            self.play(self._tone(180 if not mine else 400, 0.12, (1.0, 0.6, 0.3), decay=0.03), pan, 0.7)

    def won_point(self):
        self.play(self._seq([523, 659, 784, 1047], 0.09, harmonics=(1.0, 0.3)), 0.5, 0.45)

    def lost_point(self):
        self.play(self._seq([392, 311, 233], 0.16, harmonics=(1.0, 0.7, 0.5, 0.3)), 0.5, 0.4)

    def chime(self):
        self.play(self._seq([880, 1175], 0.12, harmonics=(1.0, 0.2), decay=0.1), 0.5, 0.4)

    def sparkle(self):
        self.play(self._seq([1319, 1568, 1976, 2637], 0.05, harmonics=(1.0,)), 0.5, 0.3)

    def freeze(self):
        self.play(self._seq([660, 440, 330], 0.1, harmonics=(1.0, 0.0, 0.3)), 0.5, 0.35)

    def target_hit(self):
        self.play(self._seq([784, 1047], 0.08, harmonics=(1.0, 0.3)), 0.5, 0.4)

    def target_miss(self):
        self.play(self._tone(200, 0.2, (1.0, 0.5, 0.3)), 0.5, 0.3)

    def move_cue(self, direction):
        notes = {-1: [600, 900], 1: [900, 600], 0: [700]}[direction]
        self.play(self._seq(notes, 0.035, harmonics=(1.0,)), 0.1 if ME == 1 else 0.9, 0.3)

    def lined(self):
        self.play(self._seq([1568, 1568], 0.04, harmonics=(1.0,)), 0.1 if ME == 1 else 0.9, 0.35)

    def edge(self):
        self.play(self._tone(150, 0.08, (1.0, 0.5), decay=0.03), 0.1 if ME == 1 else 0.9, 0.5)

    def ack(self):
        self.play(self._tone(1000, 0.04, (1.0,), decay=0.02), 0.5, 0.3)

    def beep(self):
        self.play(self._tone(880, 0.25, (1.0,)), 0.5, 0.4)

    def playing(self):
        c = self.cur
        freqs = []
        if c["ball_amp"] > 0.01:
            freqs += [c["ball_f"] * (k + 1) for k in range(len(self.BALL_HARMONICS))]
        if c["pad_amp"] > 0.01:
            freqs += [c["pad_f"] * (k + 1) for k, a in enumerate(self.PADDLE_HARMONICS) if a]
        if c["opp_amp"] > 0.01:
            freqs += [c["opp_f"] * (k + 1) for k, a in enumerate(self.OPP_HARMONICS) if a]
        return freqs

    def _ramp(self, key, n, rate=None):
        a = self.cur[key]
        b = self.target[key]
        if rate is not None:
            b = a + (b - a) * rate
        self.cur[key] = b
        return np.linspace(a, b, n, endpoint=False)

    def _callback(self, out, frames, time_info, status):
        sr = self.sr
        ball_f = self._ramp("ball_f", frames, 0.5)
        ball_amp = self._ramp("ball_amp", frames, 0.4)
        ball_pan = self._ramp("ball_pan", frames, 0.6)
        pulse = self._ramp("pulse", frames, 0.5)
        pad_f = self._ramp("pad_f", frames, 0.5)
        pad_amp = self._ramp("pad_amp", frames, 0.4)
        pad_pan = self._ramp("pad_pan", frames)
        wobble = self._ramp("wobble", frames)
        opp_f = self._ramp("opp_f", frames, 0.5)
        opp_amp = self._ramp("opp_amp", frames, 0.3)
        opp_pan = self._ramp("opp_pan", frames)

        ph = self.ph_ball + np.cumsum(2 * np.pi * ball_f / sr)
        self.ph_ball = float(ph[-1] % (2 * np.pi))
        ball = sum(a * np.sin((k + 1) * ph) for k, a in enumerate(self.BALL_HARMONICS)) / 2.1
        pph = self.ph_pulse + np.cumsum(2 * np.pi * pulse / sr)
        self.ph_pulse = float(pph[-1] % (2 * np.pi))
        ticks = np.where(pulse > 0.1, 0.3 + 0.7 * (0.5 + 0.5 * np.cos(pph)) ** 6, 1.0)
        ball *= ball_amp * ticks

        qph = self.ph_pad + np.cumsum(2 * np.pi * pad_f / sr)
        self.ph_pad = float(qph[-1] % (2 * np.pi))
        pad = sum(a * np.sin((k + 1) * qph) for k, a in enumerate(self.PADDLE_HARMONICS)) / 1.15
        wph = self.ph_wobble + np.cumsum(np.full(frames, 2 * np.pi * 7 / sr))
        self.ph_wobble = float(wph[-1] % (2 * np.pi))
        pad *= pad_amp * (1 - wobble * (0.5 + 0.5 * np.sin(wph)))

        oph = self.ph_opp + np.cumsum(2 * np.pi * opp_f / sr)
        self.ph_opp = float(oph[-1] % (2 * np.pi))
        tph = self.ph_trem + np.cumsum(np.full(frames, 2 * np.pi * 4 / sr))
        self.ph_trem = float(tph[-1] % (2 * np.pi))
        opp = sum(a * np.sin((k + 1) * oph) for k, a in enumerate(self.OPP_HARMONICS)) / 1.3
        opp *= opp_amp * (0.6 + 0.4 * np.sin(tph))

        left = (ball * np.cos(ball_pan * np.pi / 2) + pad * np.cos(pad_pan * np.pi / 2)
                + opp * np.cos(opp_pan * np.pi / 2))
        right = (ball * np.sin(ball_pan * np.pi / 2) + pad * np.sin(pad_pan * np.pi / 2)
                 + opp * np.sin(opp_pan * np.pi / 2))
        mix = np.stack([left, right], axis=1)

        with self.lock:
            alive = []
            for s in self.sounds:
                buf, pos = s
                n = min(frames, len(buf) - pos)
                mix[:n] += buf[pos:pos + n]
                s[1] = pos + n
                if s[1] < len(buf):
                    alive.append(s)
            self.sounds = alive
        out[:] = np.clip(mix * self.master, -1, 1).astype(np.float32)


class PitchMap:
    def __init__(self, low, high):
        self.set(low, high)

    def set(self, low, high):
        self.low, self.high = float(low), float(high)
        self.span = math.log2(self.high / self.low)

    def y_from_freq(self, f):
        frac = min(1.0, max(0.0, math.log2(f / self.low) / self.span))
        return min(FIELD_H - 1.0, max(1.0, FIELD_H * (1.0 - frac)))

    def freq_from_y(self, y):
        frac = 1.0 - min(1.0, max(0.0, y / FIELD_H))
        return self.low * 2 ** (frac * self.span)


pitch_map = PitchMap(220, 880)


def whistle_score(x, sr):
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    freqs = np.fft.rfftfreq(len(x), 1 / sr)
    band = (freqs > 900) & (freqs < 4000)
    total = spec[(freqs > 80)].sum() + 1e-12
    k = np.argmax(np.where(band, spec, 0))
    peak = spec[max(0, k - 2):k + 3].sum()
    return peak / total, freqs[k]


class ToneFilter:

    N = 512
    HOP = 256

    def __init__(self, rate):
        self.rate = rate
        self.win = np.sqrt(0.5 - 0.5 * np.cos(2 * np.pi * np.arange(self.N) / self.N))
        self.inbuf = np.zeros(self.N)
        self.acc = np.zeros(self.N)
        self.pending = np.zeros(0)
        self.ready = np.zeros(0)

    def __call__(self, chunk, freqs):
        self.pending = np.concatenate([self.pending, chunk])
        out = []
        bin_hz = self.rate / self.N
        while len(self.pending) >= self.HOP:
            hop, self.pending = self.pending[:self.HOP], self.pending[self.HOP:]
            self.inbuf = np.concatenate([self.inbuf[self.HOP:], hop])
            spec = np.fft.rfft(self.inbuf * self.win)
            for f in freqs:
                b = int(round(f / bin_hz))
                spec[max(0, b - 2):b + 3] = 0
            self.acc += np.fft.irfft(spec, self.N) * self.win
            out.append(self.acc[:self.HOP].copy())
            self.acc = np.concatenate([self.acc[self.HOP:], np.zeros(self.HOP)])
        self.ready = np.concatenate([self.ready] + out)
        result, self.ready = self.ready[:len(chunk)], self.ready[len(chunk):]
        if len(result) < len(chunk):
            result = np.concatenate([np.zeros(len(chunk) - len(result)), result])
        return result.astype(np.float32)


class Ears:

    def __init__(self, on_whistle, recognizer):
        self.on_whistle = on_whistle
        self.recognizer = recognizer
        self.tones = ToneFilter(MIC_RATE) if args.speakers else None
        self.quiet_until = 0.0
        self.q = queue.Queue()
        self.buf = np.zeros(AUDIO_WIN, dtype=np.float32)
        self.gate = args.gate
        self.floor = None
        self.startup = []
        self.whistle_frames = 0
        self.last_whistle = 0.0
        self.fed = 0
        self.loud = False
        self.track = deque(maxlen=2000)
        try:
            self.stream = sd.InputStream(samplerate=MIC_RATE, channels=1, dtype="float32", blocksize=MIC_BLOCK, latency="low",
                                         device=device_arg(args.input_device), callback=self._callback)
            self.rate = MIC_RATE
        except Exception:
            self.stream = sd.InputStream(channels=1, dtype="float32", device=device_arg(args.input_device),
                                         callback=self._callback)
            self.rate = int(self.stream.samplerate)
        threading.Thread(target=self._run, daemon=True).start()
        self.stream.start()

    def _callback(self, indata, frames, time_info, status):
        self.q.put(indata[:, 0].copy())

    def _resample(self, x):
        if self.rate == MIC_RATE:
            return x
        n = int(round(len(x) * MIC_RATE / self.rate))
        return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)

    def _run(self):
        pending = np.zeros(0, dtype=np.float32)
        while True:
            pending = np.concatenate([pending, self._resample(self.q.get())])
            while len(pending) >= MIC_BLOCK:
                chunk, pending = pending[:MIC_BLOCK], pending[MIC_BLOCK:]
                self._process(chunk)

    def now(self):
        return self.fed / MIC_RATE

    def onset(self, t_end):
        frames = [(t, loud) for t, loud in list(self.track) if t <= t_end]
        start, gap, seen = t_end, 0.0, False
        for t, loud in reversed(frames):
            if loud:
                seen, gap, start = True, 0.0, t - MIC_BLOCK / MIC_RATE
            elif seen:
                gap += MIC_BLOCK / MIC_RATE
                if gap > 0.15:
                    break
        return start

    def loud_time(self, t0, t1):
        return sum(MIC_BLOCK / MIC_RATE for t, loud in list(self.track) if t0 <= t <= t1 and loud)

    def _process(self, chunk):
        if self.tones:
            chunk = self.tones(chunk, synth.playing())
        self.fed += len(chunk)
        self.buf = np.concatenate([self.buf[len(chunk):], chunk])
        rms = float(np.sqrt(np.mean(chunk ** 2)))
        gate = self.gate
        if gate is None:
            if self.floor is None:
                self.startup.append(rms)
                gate = 0.008
                if len(self.startup) >= 60:
                    self.floor = float(np.percentile(self.startup, 20))
            else:
                gate = max(0.006, self.floor * 4)
                if rms < self.floor:
                    self.floor += 0.3 * (rms - self.floor)
                elif rms < gate:
                    self.floor += 0.02 * (rms - self.floor)
        self.loud = rms >= gate
        if args.speakers and voice.speaking():
            self.quiet_until = time.time() + 0.4
        self.track.append((self.now(), self.loud and time.time() > self.quiet_until))
        if self.recognizer:
            muted = voice.speaking() and args.speakers
            self.recognizer.feed(np.zeros_like(chunk) if muted else chunk)
        if not self.loud:
            self.whistle_frames = 0
            return
        score, wf = whistle_score(self.buf, MIC_RATE)
        if args.debug:
            print(f"vol {rms:.4f} (gate {gate:.4f})" + (f" whistle {wf:.0f} Hz" if score > 0.45 else ""))
        if score > 0.45:
            self.whistle_frames += 1
            if self.whistle_frames >= 8 and time.time() - self.last_whistle > 1.5:
                self.last_whistle = time.time()
                self.on_whistle()
        else:
            self.whistle_frames = 0


COMMANDS = {
    "play": "start",
    "pause": "pause", "menu": "pause",
    "easy": "easy", "hard": "hard", "insane": "insane",
    "hi": "hi",
    "power": "power", "big": "power",
    "help": "help", "score": "score", "status": "status", "where": "where",
    "up": "up", "down": "down", "stop": "stop",
    "louder": "louder", "quieter": "quieter", "softer": "quieter",
    "practice": "practice", "opponent": "opponent",
    "level": "level", "tutorial": "tutorial",
}


MOVES = {"up": -1, "down": 1, "stop": 0}
IN_GAME = {"pause", "power", "where", "score", "status", "level", "hi", "opponent", "louder", "quieter", "help"}
IN_PRACTICE = {"practice", "start", "pause", "louder", "quieter"}
IN_TUTORIAL = {"tutorial", "pause", "louder", "quieter"}


class Recognizer:

    def __init__(self, on_command, on_move, ears):
        self.ears = ears
        self.on_move = on_move
        self.acted = 0
        from vosk import KaldiRecognizer, Model, SetLogLevel
        SetLogLevel(-1)
        self.on_command = on_command
        self.model = Model(lang="en-us")
        lists = {
            "game": [w for w, c in COMMANDS.items() if w in MOVES or c in IN_GAME],
            "move": [w for w, c in COMMANDS.items() if w in MOVES or c in IN_PRACTICE | IN_TUTORIAL],
            "menu": [w for w in COMMANDS if w not in MOVES],
        }
        self.recs = {}
        for mode, words in lists.items():
            self.recs[mode] = KaldiRecognizer(self.model, MIC_RATE, json.dumps(sorted(words) + ["[unk]"]))
            self.recs[mode].SetWords(True)
        self.mode = "menu"
        self.rec = self.recs["menu"]
        self.fed = {mode: 0 for mode in self.recs}
        self.offset = 0.0

    def current_mode(self):
        if game.state == 1:
            return "game"
        if practice.running or tutorial.running:
            return "move"
        return "menu"

    def feed(self, chunk):
        pcm = (np.clip(chunk, -1, 1) * 32767).astype(np.int16).tobytes()
        mode = self.current_mode()
        if mode != self.mode:
            self.mode, self.rec, self.acted = mode, self.recs[mode], 0
            self.rec.Reset()
        self.offset = self.ears().now() - (self.fed[mode] + len(chunk)) / MIC_RATE
        self.fed[mode] += len(chunk)
        if not self.rec.AcceptWaveform(pcm):
            heard = json.loads(self.rec.PartialResult()).get("partial", "").split()
            for word in heard[self.acted:]:
                if word in MOVES and self.ears().loud_time(self.ears().now() - 0.6, self.ears().now()) >= 0.08:
                    if args.debug:
                        print("[speech] move: " + word)
                    self.on_move(word)
            self.acted = max(self.acted, len(heard))
            return
        result = json.loads(self.rec.Result())
        acted, self.acted = self.acted, 0
        words = result.get("result", [])
        for w in words:
            w["start"] += self.offset
            w["end"] += self.offset
        if args.debug and result.get("text"):
            print("[speech] heard: " + result["text"] + " " + str([(w["word"], round(w["conf"], 2)) for w in words]))
        if words and all(w["word"] in MOVES or w["word"] == "[unk]" for w in words):
            if acted == 0:
                for w in words:
                    if w["word"] in MOVES and w["conf"] >= 0.85:
                        self.on_move(w["word"])
            return
        found = [w for w in words if w["word"] in COMMANDS and w["conf"] >= 0.85]
        if len(found) != 1:
            return
        best = found[0]
        neighbours = [w for w in words if w is not best and w["conf"] >= 0.5
                      and w["end"] > best["start"] - 0.4 and w["start"] < best["end"] + 0.4]
        if neighbours or len([w for w in words if w["word"] in COMMANDS and w["conf"] >= 0.5]) > 1:
            if args.debug:
                print("[speech] ignored: commands must be said on their own")
            return
        window = (max(best["start"], best["end"] - 0.7), best["end"] + 0.05)
        if self.ears().loud_time(*window) < 0.08:
            if args.debug:
                print(f"[speech] ignored '{best['word']}': no voice in the mic, recognizer noise")
            return
        begin = self.ears().onset(best["end"] + 0.05)
        spoken_before = any(w is not best and best["start"] - 1.0 < w["end"] <= best["start"] for w in words)
        if game.state != 1 and (spoken_before or self.ears().loud_time(begin - 1.0, begin - 0.05) > 0.15):
            if args.debug:
                print(f"[speech] ignored '{best['word']}': part of a longer sentence")
            return
        self.on_command(COMMANDS[best["word"]])


client = udp_client.SimpleUDPClient(args.host_ip, HOST_PORT)


def send(address, value=0):
    client.send_message(address, value)


def score_line():
    mine, theirs = game.scores[ME - 1], game.scores[OPP - 1]
    if mine > theirs:
        return f"You lead {mine} to {theirs}."
    if mine < theirs:
        return f"You trail {mine} to {theirs}."
    return f"Tied {mine} all."


def powerup_line():
    p = game.powerup
    if p == 0:
        return "No power up."
    if p in (1, 2):
        return "You are frozen." if p == ME else "Opponent is frozen."
    owner = p - 2
    if game.big[owner]:
        return "Your paddle is big." if owner == ME else "Opponent's paddle is big."
    return "Big paddle ready, whistle to use it." if owner == ME else "Opponent can use a big paddle."


def height_word(y):
    return ["at the top", "high", "in the middle", "low", "at the bottom"][min(4, int(y / (FIELD_H / 5)))]


def where_line():
    return (f"Your paddle is {height_word(game.paddle[ME])}. "
            f"Opponent's paddle is {height_word(game.paddle[OPP])}. "
            f"Ball is {height_word(game.ball_y)}, on the {'left' if game.ball_x < FIELD_W / 2 else 'right'}.")


def level_name():
    return LEVEL_NAMES.get(game.level, "not known yet")


def menu_line():
    if game.level is None:
        return "Menu. Say easy, hard, or insane to choose a level, say play to start."
    return f"Menu. Level {level_name()}. Say easy, hard, or insane to choose, say play to start."


def help_line():
    if game.state == 1:
        return ("Say up or down to move your paddle one step. Say it again for another step, or stop to halt. "
                "Your paddle tone goes higher as it goes up; match the ball's note to meet it. "
                "Whistle or say power for big paddle. Say where, score, level, status, pause, or hi. "
                "Say opponent to turn the opponent's paddle sound on or off.")
    return ("Say each command on its own. Say tutorial for a guided tour of the sounds. "
            "Say easy, hard, or insane to pick the level, and level to hear it. Say play to start. "
            "Say hi to greet your opponent. Say practice to train moving to a note. Say louder or quieter. "
            "In a game, say up, down, or stop to move your paddle.")


def ball_sound(x, y, toward):
    dist = min(1.0, abs(x - MY_X) / (FIELD_W - 100))
    if toward:
        amp, pulse = 0.25 + 0.45 * (1 - dist), 3 + 11 * (1 - dist)
    else:
        amp, pulse = 0.12, 0.0
    synth.set(ball_f=pitch_map.freq_from_y(y), ball_amp=amp,
              ball_pan=min(1.0, max(0.0, x / FIELD_W)), pulse=pulse)


def update_ball_sound():
    if game.state != 1 or time.time() - game.ball_time > 0.3:
        synth.set(ball_amp=0.0, pad_amp=0.0, opp_amp=0.0)
        return
    toward = (game.ball_vx < 0) if ME == 1 else (game.ball_vx > 0)
    ball_sound(game.ball_x, game.ball_y, toward)
    lined = toward and abs(game.ball_y - game.paddle[ME]) <= (50 if game.big[ME] else 25)
    if lined and not game.lined:
        synth.lined()
    game.lined = lined
    synth.set(pad_f=pitch_map.freq_from_y(game.paddle[ME]), pad_amp=0.3 if lined else 0.16,
              wobble=0.8 if game.powerup == ME else 0.0,
              opp_f=pitch_map.freq_from_y(game.paddle[OPP]),
              opp_amp=0.07 if game.show_opp and not toward else 0.0)


def on_ball(address, x, y):
    now = time.time()
    if now - game.ball_time < 0.2 and abs(x - game.ball_x) < 40:
        game.ball_vx = x - game.ball_x if x != game.ball_x else game.ball_vx
        if 1 < abs(x - game.ball_x) < 12:
            game.speeds.append(abs(x - game.ball_x))
            if game.level is None and len(game.speeds) >= 10:
                v = float(np.median(game.speeds))
                game.level = 1 if v < 3.1 else 2 if v < 4.5 else 3
                voice.say(f"Level {level_name()}.", interrupt=False)
    else:
        game.ball_vx = 0.0
    line = 60 if ME == 1 else FIELD_W - 60
    if game.cross_err is None and ((ME == 1 and x < line <= game.ball_x) or (ME == 2 and x > line >= game.ball_x)):
        game.cross_err = y - game.paddle[ME]
    game.ball_x, game.ball_y, game.ball_time = x, y, now
    update_ball_sound()


def on_paddle_msg(address, p1, p2):
    game.paddle[1], game.paddle[2] = p1, p2


def on_game(address, g):
    prev = game.state
    game.state = g
    log.write("game_on" if g == 1 else "game_off")
    if g == 1:
        practice.stop()
        if prev != 1:
            synth.set(ball_amp=0.0)
            voice.say(f"Game on, level {level_name()}. Say up or down." if game.level else "Game on. Say up or down.")
    else:
        synth.set(ball_amp=0.0, pad_amp=0.0, opp_amp=0.0)
        voice.say(("Paused. " if prev == 1 else "") + menu_line())


def on_level(address, n):
    game.level = n
    game.speeds.clear()
    if game.state != 1:
        voice.say(f"Level {LEVEL_NAMES.get(n, n)}. Say play to start.")


def on_ballbounce(address, n):
    synth.bounce(n == 1, min(1.0, max(0.0, game.ball_x / FIELD_W)))


def on_hitpaddle(address, n):
    synth.paddle_hit(n == ME)
    game.rally += 1
    if n == ME:
        log.write("return", paddle_y=game.paddle[ME], ball_y=game.ball_y, error_px=game.ball_y - game.paddle[ME])
    else:
        log.write("opp_return")
    game.cross_err = None


def on_ballout(address, n):
    scorer = 2 if n == 1 else 1
    game.ball_time = 0
    synth.set(ball_amp=0.0)
    if scorer != ME:
        err = game.cross_err if game.cross_err is not None else game.ball_y - game.paddle[ME]
        log.write("miss", paddle_y=game.paddle[ME], ball_y=game.ball_y, error_px=err, rally=game.rally)
    else:
        log.write("opp_miss", rally=game.rally)
    game.rally = 0
    game.cross_err = None
    if scorer == ME:
        synth.won_point()
    else:
        synth.lost_point()


def on_scores(address, s1, s2):
    game.scores = [s1, s2]
    voice.say(score_line())


def on_powerup(address, n):
    prev = game.powerup
    game.powerup = n
    log.write("powerup", detail=n)
    if n == 0:
        game.big = {1: False, 2: False}
        if prev:
            voice.say("Power up over.", interrupt=False)
        return
    if n == ME:
        synth.freeze()
    elif n == ME + 2:
        synth.sparkle()
    voice.say(powerup_line())


def on_bigpaddle(player):
    def handler(address, *a):
        game.big[player] = True
        synth.sparkle()
        voice.say("Your paddle is big!" if player == ME else "Opponent's paddle is big.")
    return handler


def on_hi(address, *a):
    synth.chime()
    voice.say("Your opponent says hi. They are ready.")


def on_my_paddle(y):
    send("/setpaddle", int(round(y)))
    practice.track(y)
    if tutorial.running:
        synth.set(pad_f=pitch_map.freq_from_y(y), pad_amp=0.16)


class Mover:

    GLIDE = 900

    def __init__(self):
        self.y = FIELD_H / 2
        self.target = self.y
        self.lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def active(self):
        return game.state == 1 or practice.running or tutorial.running

    def command(self, word):
        if not self.active():
            return
        direction = MOVES[word]
        with self.lock:
            if game.state == 1 and self.y == self.target:
                self.y = self.target = game.paddle[ME]
            before = self.target
            if direction:
                self.target = min(FIELD_H - 1.0, max(1.0, self.target + direction * args.step))
            else:
                self.target = self.y
            blocked = direction != 0 and self.target == before
        if blocked:
            synth.edge()
        else:
            synth.move_cue(direction)
        log.write("move", detail=word)

    def _run(self):
        while True:
            time.sleep(1 / 60)
            if not self.active():
                continue
            if game.state == 1 and game.powerup == ME:
                with self.lock:
                    self.y = self.target = game.paddle[ME]
                continue
            with self.lock:
                if self.y == self.target:
                    continue
                gap = self.target - self.y
                self.y += max(-self.GLIDE / 60, min(self.GLIDE / 60, gap))
                y = self.y
            on_my_paddle(y)


class Practice:

    TARGETS = 10
    TIMEOUT = 10.0
    HOLD = 0.3
    ZONE = 25

    def __init__(self):
        self.running = False
        self.y = None

    def track(self, y):
        if self.running:
            self.y = y
            synth.set(pad_f=pitch_map.freq_from_y(y), pad_amp=0.16)

    def stop(self):
        if self.running:
            self.running = False
            synth.set(ball_amp=0.0, pad_amp=0.0)

    def start(self):
        if not self.running:
            self.running = True
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        voice.say_and_wait(f"Practice. Say up or down to step your paddle tone onto each target note. "
                           f"{self.TARGETS} targets. Say practice again to finish early.")
        self.y = mover.y
        synth.set(pad_f=pitch_map.freq_from_y(self.y), pad_amp=0.16)
        results = []
        for i in range(self.TARGETS):
            if not self.running:
                return
            options = [mover.target + k * args.step for k in range(-4, 5)
                       if k and 20 <= mover.target + k * args.step <= FIELD_H - 20]
            target = random.choice(options)
            synth.set(ball_f=pitch_map.freq_from_y(target), ball_amp=0.3, ball_pan=0.5, pulse=0.0)
            begin = time.time()
            held_since = None
            matched = False
            while self.running and time.time() - begin < self.TIMEOUT:
                if self.y is not None and abs(self.y - target) < self.ZONE:
                    held_since = held_since or time.time()
                    if time.time() - held_since >= self.HOLD:
                        matched = True
                        break
                else:
                    held_since = None
                time.sleep(0.02)
            if not self.running:
                return
            took = time.time() - begin
            err = (self.y - target) if self.y is not None else float("nan")
            log.write("practice_target", mode="practice", paddle_y=self.y if self.y is not None else "",
                      ball_y=target, error_px=err, seconds=took, detail="matched" if matched else "timeout")
            results.append((matched, took))
            synth.set(ball_amp=0.0)
            if matched:
                synth.target_hit()
            else:
                synth.target_miss()
            time.sleep(0.6)
        self.running = False
        synth.set(ball_amp=0.0, pad_amp=0.0)
        hits = [t for m, t in results if m]
        avg = f", in {np.mean(hits):.1f} seconds on average" if hits else ""
        log.write("practice_done", mode="practice", detail=f"{len(hits)}/{len(results)}")
        voice.say(f"Practice done. You matched {len(hits)} of {len(results)}{avg}. " + menu_line())


practice = Practice()


class StopTutorial(Exception):
    pass


class Tutorial:

    def __init__(self):
        self.running = False
        self.whistled = threading.Event()

    def start(self):
        if not self.running:
            self.running = True
            threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.running = False
        voice.say("Tutorial stopped. " + menu_line())

    def _say(self, text):
        if not self.running:
            raise StopTutorial
        voice.say_and_wait(text)
        if not self.running:
            raise StopTutorial

    def _wait(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if not self.running:
                raise StopTutorial
            time.sleep(0.05)

    def _demo(self, text, sound, gap=0.8):
        self._say(text)
        sound()
        self._wait(gap)

    def _ball_path(self, x0, x1, y0, y1, seconds, toward):
        steps = int(seconds * 30)
        for i in range(steps + 1):
            k = i / steps
            ball_sound(x0 + (x1 - x0) * k, y0 + (y1 - y0) * k, toward)
            self._wait(1 / 30)
        synth.set(ball_amp=0.0)

    def _run(self):
        far, near = (FIELD_W - 60, 60) if ME == 1 else (60, FIELD_W - 60)
        try:
            self._say("Tutorial. You play with your voice, and everything you need to know is in what you hear. "
                      "Say pause at any time to stop.")
            synth.set(pad_f=pitch_map.freq_from_y(mover.y), pad_amp=0.16)
            self._say("First, your paddle. Each up or down moves it one step, about a ninth of the screen. Say stop to halt it. "
                      f"Your paddle has its own tone on your {'left' if ME == 1 else 'right'}: higher when it's up, lower when it's down. "
                      "Try it now.")
            self._wait(10)
            mover.direction = 0
            synth.set(pad_amp=0.0)
            self._say("This is the ball. Its pitch is its height, on the same scale as your paddle tone. Here it rises to the top.")
            self._ball_path(FIELD_W / 2, FIELD_W / 2, FIELD_H - 20, 20, 2.5, False)
            self._say("And moves left to right. You hear it in that ear.")
            self._ball_path(60, FIELD_W - 60, FIELD_H / 2, FIELD_H / 2, 2.5, False)
            self._say("When the ball comes toward you, it gets louder and ticks faster, like a parking sensor.")
            self._ball_path(far, near, 150, 300, 3.0, True)
            self._say("When it moves away, it goes quiet.")
            self._ball_path(near, far, 300, 150, 2.0, False)
            self._say("To hit it, move your paddle until its tone matches the ball's note, before the ball reaches you. "
                      "When the two tones sound like one note, you are lined up.")
            pan = 0.5
            self._demo("A bounce off the top wall.", lambda: synth.bounce(True, pan))
            self._demo("Off the bottom wall.", lambda: synth.bounce(False, pan))
            self._demo("You hit the ball.", lambda: synth.paddle_hit(True))
            self._demo("Your opponent hits the ball.", lambda: synth.paddle_hit(False))
            self._demo("You win a point.", synth.won_point, 1.2)
            self._demo("You lose a point.", synth.lost_point, 1.2)
            self._demo("A power up for you.", synth.sparkle)
            self._demo("You are frozen.", synth.freeze)
            self._say("When you get a big paddle power up, whistle to use it. Try a whistle now.")
            self.whistled.clear()
            end = time.time() + 6
            while time.time() < end and not self.whistled.is_set():
                self._wait(0.05)
            self._say("Got your whistle." if self.whistled.is_set() else "No whistle heard. You can also say power.")
            self._say("Last, commands. Say each one on its own. In the menu: easy, hard, or insane, then play. "
                      "During a game: up, down, stop, pause, where, score, level, status, or hi. Say help at any time.")
            self._say("Tutorial done. Say practice to train moving to a note, or play to start. " + menu_line())
        except StopTutorial:
            pass
        finally:
            self.running = False
            synth.set(ball_amp=0.0, pad_amp=0.0)


tutorial = Tutorial()


def on_whistle():
    if tutorial.running:
        tutorial.whistled.set()
        synth.ack()
    elif game.state == 1:
        use_power()


def use_power():
    if game.powerup == ME + 2 and not game.big[ME]:
        send("/setbigpaddle", 0)
        synth.ack()
    else:
        voice.say("No big paddle available.")


def run_command(cmd, typed=False):
    playing = game.state == 1
    allowed = (IN_GAME if playing
               else IN_PRACTICE if practice.running else IN_TUTORIAL if tutorial.running
               else set(COMMANDS.values()))
    if cmd not in allowed and not typed:
        if args.debug:
            print(f"[command] ignored '{cmd}' in this mode")
        return
    if args.debug:
        print("[command] " + cmd)
    synth.ack()
    log.write("command", detail=cmd)
    if tutorial.running and cmd in ("tutorial", "pause"):
        tutorial.stop()
        return
    if cmd == "start":
        practice.stop()
        if playing:
            voice.say("Already playing.")
        else:
            send("/setgame", 1)
    elif cmd == "pause":
        if playing:
            send("/setgame", 0)
        elif practice.running:
            practice.stop()
            voice.say("Practice stopped. " + menu_line())
        else:
            voice.say(menu_line())
    elif cmd in ("easy", "hard", "insane"):
        if playing:
            voice.say("Say pause first to change the level.")
        else:
            send("/setlevel", {"easy": 1, "hard": 2, "insane": 3}[cmd])
    elif cmd == "hi":
        send("/hi", 0)
        voice.say("Hi sent to your opponent.")
    elif cmd == "power":
        use_power()
    elif cmd == "help":
        voice.say(help_line())
    elif cmd == "where":
        voice.say(where_line() if playing else "The game is not running. " + menu_line())
    elif cmd == "score":
        voice.say(score_line())
    elif cmd == "level":
        if game.level is None:
            voice.say("I don't know the level yet. Start the game and ask again, or pick a level.")
        else:
            voice.say(f"{'Playing on' if playing else 'The game is set to'} level {level_name()}.")
    elif cmd == "tutorial":
        practice.stop()
        tutorial.start()
    elif cmd == "status":
        state = f"Playing, level {level_name()}." if playing else menu_line()
        side = "left" if ME == 1 else "right"
        voice.say(f"You are player {ME} on the {side}. {state} {score_line()} {powerup_line()}")
    elif cmd == "practice":
        if playing:
            voice.say("Say pause first to practice.")
        elif practice.running:
            practice.stop()
            voice.say("Practice stopped. " + menu_line())
        else:
            practice.start()
    elif cmd == "opponent":
        game.show_opp = not game.show_opp
        voice.say("Opponent paddle sound " + ("on." if game.show_opp else "off."))
    elif cmd == "louder":
        synth.master = min(2.0, synth.master * 1.4)
        voice.say("Louder.")
    elif cmd == "quieter":
        synth.master = max(0.1, synth.master / 1.4)
        voice.say("Quieter.")


synth = Synth()

dispatcher_player = dispatcher.Dispatcher()
dispatcher_player.map("/hi", on_hi)
dispatcher_player.map("/game", on_game)
dispatcher_player.map("/ball", on_ball)
dispatcher_player.map("/paddle", on_paddle_msg)
dispatcher_player.map("/ballout", on_ballout)
dispatcher_player.map("/ballbounce", on_ballbounce)
dispatcher_player.map("/hitpaddle", on_hitpaddle)
dispatcher_player.map("/scores", on_scores)
dispatcher_player.map("/level", on_level)
dispatcher_player.map("/powerup", on_powerup)
dispatcher_player.map("/p1bigpaddle", on_bigpaddle(1))
dispatcher_player.map("/p2bigpaddle", on_bigpaddle(2))

player_server = osc_server.ThreadingOSCUDPServer((args.player_ip, PLAYER_PORT), dispatcher_player)
threading.Thread(target=player_server.serve_forever, daemon=True).start()

try:
    recognizer = Recognizer(run_command, lambda word: mover.command(word), lambda: ears)
except Exception as e:
    recognizer = None
    print("[speech] offline recognizer unavailable (" + str(e) + "); install with: pip install vosk")

ears = None
mover = Mover()
ears = Ears(on_whistle, recognizer)

print(f"> player {ME} -> host {args.host_ip}:{HOST_PORT}, listening on {args.player_ip}:{PLAYER_PORT}")
print(f"> logging to {log.path}")
voice.say(f"Audio pong. You are player {ME}, on the {'left' if ME == 1 else 'right'}. "
          "New here? Say tutorial. Say help at any time.")
send("/connect", args.player_ip)


def watchdog():
    while True:
        time.sleep(0.1)
        if game.state == 1 and time.time() - game.ball_time > 0.3:
            synth.set(ball_amp=0.0)


threading.Thread(target=watchdog, daemon=True).start()

try:
    while True:
        try:
            line = input("> ").strip()
        except EOFError:
            while True:
                time.sleep(3600)
        if not line:
            continue
        parts = line.split()
        if parts[0] in MOVES and len(parts) == 1:
            mover.command(parts[0])
        elif parts[0] in COMMANDS and len(parts) == 1:
            run_command(COMMANDS[parts[0]], typed=True)
        elif len(parts) == 2:
            send("/" + parts[0], int(parts[1]))
        else:
            send("/" + parts[0], 0)
except KeyboardInterrupt:
    pass
