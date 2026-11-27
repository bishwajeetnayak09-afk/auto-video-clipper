"""
ClipHunter engine - finds highlight moments in gameplay videos.
No UI code lives here, so it can be tested on its own.

Two ways of finding moments:
  * MLBB Smart : reads the on-screen text (Double/Triple Kill banners, the team
                 kill score and YOUR kill count) with a free offline text reader.
  * Any Game   : looks for moments that stand out in sound and screen action.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.request
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no flashing console windows on Windows
HOME = Path.home() / ".cliphunter"
FRAME_W = 1600  # frames are shrunk to this width before reading text

# Where things sit on a Mobile Legends screen (fractions: left, top, right, bottom)
BANNER_BOX = (0.36, 0.12, 0.64, 0.30)   # "TRIPLE KILL" banner
SCORE_BOX = (0.38, 0.00, 0.62, 0.07)    # team kills + game clock
STATS_BOX = (0.49, 0.83, 0.66, 0.92)    # your K / D / A

# keyword, nice label, how exciting (weight)
BANNERS = [
    ("SAVAGE", "Savage", 14), ("MANIAC", "Maniac", 9), ("TRIPLE", "Triple Kill", 6),
    ("DOUBLE", "Double Kill", 3), ("KILLINGSPREE", "Killing Spree", 3),
    ("FIRSTBLOOD", "First Blood", 3), ("RAMPAGE", "Rampage", 5),
    ("UNSTOPPABLE", "Unstoppable", 5), ("GODLIKE", "Godlike", 6),
    ("LEGENDARY", "Legendary", 8),
]
W_MY_KILL, W_ALLY_KILL = 3, 1


# --------------------------------------------------------------------------- tools
def find_tool(name):
    path = shutil.which(name)
    if path:
        return path
    if os.name == "nt":
        local = os.path.expandvars("%LOCALAPPDATA%")
        patterns = [
            os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "ffmpeg-*", "bin", name + ".exe"),
            os.path.join(local, "Microsoft", "WinGet", "Links", name + ".exe"),
            os.path.join("C:\\", "ffmpeg", "bin", name + ".exe"),
            os.path.join("C:\\", "Program Files", "ffmpeg", "bin", name + ".exe"),
        ]
        for p in patterns:
            hits = glob.glob(p)
            if hits:
                return hits[0]
    return None


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


def have_ffmpeg():
    return bool(FFMPEG and FFPROBE)


def run(cmd):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NOWIN)


def mmss(t):
    t = int(max(0, t))
    return f"{t // 60:02d}:{t % 60:02d}"


def probe(video):
    r = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:stream_side_data=rotation:stream_tags=rotate:format=duration",
             "-of", "json", str(video)])
    try:
        d = json.loads(r.stdout.decode() or "{}")
        st = d["streams"][0]
        w, h = int(st["width"]), int(st["height"])
        rot = 0
        for sd in st.get("side_data_list", []):
            if "rotation" in sd:
                rot = int(float(sd["rotation"]))
        rot = rot or int(st.get("tags", {}).get("rotate", 0))
        if abs(rot) % 180 == 90:
            w, h = h, w
        return {"duration": float(d["format"]["duration"]), "w": w, "h": h}
    except Exception:
        raise ValueError("Could not read this video file.")


# --------------------------------------------------------------------------- data
@dataclass
class Event:
    t: float
    kind: str      # "banner", "my_kill", "ally_kill"
    label: str
    weight: float


@dataclass
class Clip:
    start: float
    end: float
    score: float
    title: str
    tags: list = field(default_factory=list)
    peak: float = 0.0          # moment used for the thumbnail
    my_kills: int = 0
    team_kills: int = 0
    caption: dict = field(default_factory=dict)

    @property
    def length(self):
        return self.end - self.start

    def describe(self):
        bits = list(self.tags)
        if self.my_kills:
            bits.append(f"{self.my_kills} of the player's own kills")
        if self.team_kills:
            bits.append(f"{self.team_kills} team kills")
        return ", ".join(bits) or "a big fight"


@dataclass
class Analysis:
    mode: str                       # "mlbb" or "any"
    duration: float
    events: list = field(default_factory=list)   # mlbb
    score: list = field(default_factory=list)    # any game (per-second score)


# --------------------------------------------------------------------------- text reader
class OcrMissing(Exception):
    pass


_ATTEMPTS = [
    dict(det_limit_side_len=800, det_limit_type="max", use_cls=False),                          # newer versions
    dict(det_model_path=None, det_limit_side_len=800, det_limit_type="max", use_angle_cls=False),  # older versions
    dict(),                                                                                      # slow but safe
]


class Reader:
    def __init__(self):
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception as e:
            raise OcrMissing(str(e))
        blank = np.zeros((60, 200, 3), np.uint8)
        last = None
        for kw in _ATTEMPTS:
            try:
                eng = RapidOCR(**kw)
                eng(blank)
                self.eng = eng
                return
            except Exception as e:  # try the next way of starting it
                last = e
        raise OcrMissing(f"The text reader would not start: {last}")

    def read(self, img):
        res, _ = self.eng(img)
        items = [(min(p[0] for p in box), text, float(score)) for box, text, score in (res or [])]
        items.sort()
        return items


def crop(frame, box, up=1):
    h, w = frame.shape[:2]
    l, t, r, b = box
    c = frame[int(h * t):int(h * b), int(w * l):int(w * r)]
    if up > 1:
        import cv2
        c = cv2.resize(c, None, fx=up, fy=up, interpolation=cv2.INTER_CUBIC)
    return np.ascontiguousarray(c)


def parse_banner(items):
    text = re.sub(r"[^A-Z]", "", "".join(t for _, t, s in items if s > 0.5).upper())
    best = None
    for key, label, weight in BANNERS:
        ok = key in text
        if not ok and len(text) >= 4:
            m = SequenceMatcher(None, key, text).find_longest_match(0, len(key), 0, len(text))
            ok = m.size >= max(5, len(key) - 1)
        if ok and (best is None or weight > best[1]):
            best = (label, weight)
    return best


def parse_score(items):
    """(ally kills, enemy kills) from the top-centre scoreboard."""
    nums, tpos = [], None
    for x, t, _ in items:
        if ":" in t:
            tpos = x
            continue
        d = re.sub(r"\D", "", t)
        if d and len(d) <= 3:
            nums.append((x, int(d)))
    if tpos is not None:
        left = [n for x, n in nums if x < tpos]
        right = [n for x, n in nums if x > tpos]
        if left and right:
            return left[-1], right[0]
    if len(nums) == 2:
        return nums[0][1], nums[1][1]
    return None


def parse_my_kills(items):
    nums = []
    for _, t, _ in items:
        nums += [int(n) for n in re.findall(r"\d+", t)]
    return nums[0] if len(nums) >= 3 and nums[0] <= 99 else None


class Counter:
    """Turns noisy readings of a number that only goes up into clean +1 events."""

    def __init__(self, max_step=5, confirm=2, drop_confirm=6):
        self.max_step, self.confirm, self.drop_confirm = max_step, confirm, drop_confirm
        self.value = None
        self.cand, self.cand_n, self.cand_t = None, 0, 0.0
        self.low, self.low_n = None, 0

    def _reset(self):
        self.cand, self.cand_n, self.low, self.low_n = None, 0, None, 0

    def feed(self, t, v):
        if v is None:
            return []
        if self.value is None:                       # first confirmed reading = starting point
            self.cand_n = self.cand_n + 1 if v == self.cand else 1
            self.cand = v
            if self.cand_n >= self.confirm:
                self.value = v
                self._reset()
            return []
        if v == self.value:
            self._reset()
            return []
        if self.value < v <= self.value + self.max_step:
            if v == self.cand:
                self.cand_n += 1
            else:
                self.cand, self.cand_n, self.cand_t = v, 1, t
            if self.cand_n >= self.confirm:
                n, t0 = v - self.value, self.cand_t
                self.value = v
                self._reset()
                return [t0] * n
            return []
        if v < self.value:                           # new match or a misread: only follow if it stays
            self.low_n = self.low_n + 1 if v == self.low else 1
            self.low = v
            if self.low_n >= self.drop_confirm:
                self.value = v
                self._reset()
        return []


# --------------------------------------------------------------------------- MLBB scan
def scan_mlbb(video, info, progress=None, stop=None, fps=1.0):
    """Reads the screen once per second. Returns a list of Events."""
    reader = Reader()
    w = FRAME_W
    h = int(round(w * info["h"] / info["w"] / 2)) * 2
    cmd = [FFMPEG, "-v", "error", "-i", str(video), "-an", "-vf", f"fps={fps},scale={w}:{h}",
           "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NOWIN)
    size = w * h * 3
    mine, ally = Counter(), Counter()
    events, last_seen, i = [], {}, 0
    try:
        while not (stop and stop.is_set()):
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            t = i / fps
            i += 1
            new = []

            hit = parse_banner(reader.read(crop(frame, BANNER_BOX)))
            if hit:
                label, weight = hit
                if t - last_seen.get(label, -99) > 5:       # same banner on screen for a few seconds = one event
                    new.append(Event(t, "banner", label, weight))
                last_seen[label] = t

            sc = parse_score(reader.read(crop(frame, SCORE_BOX, up=2)))
            for t0 in ally.feed(t, sc[0] if sc else None):
                new.append(Event(t0, "ally_kill", "Team kill", W_ALLY_KILL))

            for t0 in mine.feed(t, parse_my_kills(reader.read(crop(frame, STATS_BOX, up=2)))):
                new.append(Event(t0, "my_kill", "Your kill", W_MY_KILL))

            events += new
            if progress:
                progress(t, info["duration"], new)
    finally:
        proc.kill()
    return events


# --------------------------------------------------------------------------- any-game scan
MW, MH, MFPS = 96, 54, 2


def _audio_db(video, seconds):
    r = run([FFMPEG, "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"])
    raw = r.stdout[: len(r.stdout) // 2 * 2]
    s = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    out = np.zeros(seconds, np.float32)
    n = min(seconds, s.size // 8000)
    if n > 0:
        rms = np.sqrt((s[: n * 8000].reshape(n, 8000) ** 2).mean(axis=1))
        out[:n] = 20 * np.log10(rms + 1.0)
    return out


def _visual(video, seconds):
    r = run([FFMPEG, "-v", "error", "-i", str(video), "-an", "-vf",
             f"fps={MFPS},scale={MW}:{MH},format=gray", "-f", "rawvideo", "-"])
    size = MW * MH
    n = len(r.stdout) // size
    motion, flash = np.zeros(seconds, np.float32), np.zeros(seconds, np.float32)
    if n < 2:
        return motion, flash
    fr = np.frombuffer(r.stdout[: n * size], np.uint8).reshape(n, size)
    sec = np.arange(n) // MFPS
    per = np.bincount(sec, weights=(fr > 200).mean(axis=1)) / np.bincount(sec)
    flash[: min(seconds, len(per))] = per[:seconds]
    d = np.abs(np.diff(fr.astype(np.int16), axis=0)).mean(axis=1)
    sec = np.arange(len(d)) // MFPS
    per = np.bincount(sec, weights=d) / np.bincount(sec)
    motion[: min(seconds, len(per))] = per[:seconds]
    return motion, flash


def _stand_out(x, win=91):
    from numpy.lib.stride_tricks import sliding_window_view
    pad = win // 2
    base = np.median(sliding_window_view(np.pad(x, pad, mode="edge"), 2 * pad + 1), axis=1)
    return np.maximum(x - base, 0)


def _scale01(x):
    top = np.percentile(x, 98) or float(x.max())
    return np.zeros_like(x) if top <= 0 else np.clip(x / top, 0, 1.5)


def scan_any(video, info, progress=None, stop=None, audio_weight=0.6):
    seconds = int(info["duration"])
    if progress:
        progress(0, info["duration"], [])
    audio = _audio_db(video, seconds)
    if progress:
        progress(info["duration"] * 0.3, info["duration"], [])
    motion, flash = _visual(video, seconds)
    vis = 0.5 * _scale01(_stand_out(motion)) + 0.5 * _scale01(_stand_out(flash))
    score = audio_weight * _scale01(_stand_out(audio)) + (1 - audio_weight) * vis
    score = np.convolve(score, np.ones(9) / 9, mode="same")
    return [round(float(v), 4) for v in score]


# --------------------------------------------------------------------------- turning findings into clips
def clips_from_events(events, duration, lead=10, tail=4, merge=14, min_len=15, max_len=45, min_score=4, n=10):
    evs = sorted(events, key=lambda e: e.t)
    groups, cur = [], []
    for e in evs:
        if cur and e.t - cur[-1].t > merge:
            groups.append(cur)
            cur = []
        cur.append(e)
    if cur:
        groups.append(cur)

    clips = []
    for g in groups:
        if (g[-1].t + tail) - (g[0].t - lead) > max_len:       # too long: keep the heaviest stretch
            best, best_w = g, -1
            for a in g:
                sub = [e for e in g if a.t <= e.t <= a.t + max_len - lead - tail]
                wsum = sum(e.weight for e in sub)
                if wsum > best_w:
                    best, best_w = sub, wsum
            g = best
        score = sum(e.weight for e in g)
        if score < min_score:
            continue
        start, end = max(0.0, g[0].t - lead), min(duration, g[-1].t + tail)
        if end - start < min_len:
            need = min_len - (end - start)
            start = max(0.0, start - need * 0.7)
            end = min(duration, end + need * 0.3)
            if end - start < min_len:
                if start <= 0:
                    end = min(duration, min_len)
                else:
                    start = max(0.0, end - min_len)
        banners = sorted([e for e in g if e.kind == "banner"], key=lambda e: -e.weight)
        mk = sum(e.kind == "my_kill" for e in g)
        ak = sum(e.kind == "ally_kill" for e in g)
        title = banners[0].label if banners else (f"{mk} kill{'s' if mk != 1 else ''}" if mk else f"Team fight ({ak} kills)")
        tags = []
        for b in banners:
            if b.label not in tags:
                tags.append(b.label)
        peak = max(g, key=lambda e: e.weight).t
        clips.append(Clip(start, end, score, title, tags, peak, mk, ak))
    clips.sort(key=lambda c: -c.score)
    return clips[:n]


def clips_from_score(score, duration, n=10, lead=4, tail=3, min_len=12, max_len=40, gap=10, min_score=0.15):
    s = np.array(score, dtype=np.float32)
    total, clips = len(s), []
    for _ in range(n):
        if total == 0:
            break
        t = int(np.argmax(s))
        peak = float(s[t])
        if peak <= 0 or peak < min_score:
            break
        thr, half = peak * 0.5, max_len // 2
        left = right = t
        while left > 0 and s[left - 1] >= thr and t - left < half:
            left -= 1
        while right < total - 1 and s[right + 1] >= thr and right - t < half:
            right += 1
        start, end = max(0, left - lead), min(total, right + 1 + tail)
        if end - start < min_len:
            need = min_len - (end - start)
            start, end = max(0, start - need // 2), min(total, end + need - need // 2)
            if end - start < min_len:
                end = min(total, min_len) if start == 0 else end
                start = max(0, total - min_len) if end == total else start
        if end - start > max_len:
            start = max(start, t - max_len // 2)
            end = min(total, start + max_len)
        clips.append(Clip(float(start), float(min(end, duration)), peak, "Action moment", ["Loud + busy"], float(t)))
        s[max(0, start - gap): end + gap] = 0
    return clips


def make_clips(an, **kw):
    if an.mode == "mlbb":
        return clips_from_events(an.events, an.duration, lead=kw.get("lead", 10), tail=kw.get("tail", 4),
                                 n=kw.get("n", 10), min_score=kw.get("min_score", 4))
    return clips_from_score(an.score, an.duration, n=kw.get("n", 10), lead=min(kw.get("lead", 4), 8),
                            tail=min(kw.get("tail", 3), 6), min_score=0.15)


# --------------------------------------------------------------------------- saved results
def _cache_path(video, mode):
    st = Path(video).stat()
    key = hashlib.md5(f"{Path(video).resolve()}|{st.st_size}|{int(st.st_mtime)}|{mode}".encode()).hexdigest()[:16]
    d = HOME / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{key}.json"


def load_cache(video, mode):
    p = _cache_path(video, mode)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return Analysis(d["mode"], d["duration"], [Event(**e) for e in d["events"]], d["score"])
    except Exception:
        return None


def save_cache(video, an):
    try:
        d = {"mode": an.mode, "duration": an.duration, "events": [e.__dict__ for e in an.events], "score": an.score}
        _cache_path(video, an.mode).write_text(json.dumps(d), encoding="utf-8")
    except Exception:
        pass


# --------------------------------------------------------------------------- video output
def grab_frame(video, t, out, width=640):
    out = Path(out)
    if out.exists():
        return True
    out.parent.mkdir(parents=True, exist_ok=True)
    r = run([FFMPEG, "-y", "-v", "error", "-ss", f"{max(0, t):.2f}", "-i", str(video), "-frames:v", "1",
             "-vf", f"scale={width}:-2", str(out)])
    return r.returncode == 0 and out.exists()


def make_preview(video, start, end, out):
    r = run([FFMPEG, "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{end - start:.2f}",
             "-vf", "scale=-2:480", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
             "-c:a", "aac", "-b:a", "96k", str(out)])
    return r.returncode == 0


def cut_clip(video, start, end, out_path, fmt="vertical"):
    if fmt == "vertical":      # whole screen kept on a blurred background
        vf = ("split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg];"
              "[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
    elif fmt == "crop":        # fills the phone screen, sides are cut off
        vf = "crop=ih*9/16:ih,scale=1080:1920"
    else:
        vf = None
    encoders = (["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"],
                ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22"])
    for enc in encoders:       # Nvidia graphics card first, normal CPU as backup
        cmd = [FFMPEG, "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{end - start:.2f}"]
        if vf:
            cmd += ["-vf", vf]
        cmd += enc + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(out_path)]
        if run(cmd).returncode == 0:
            return True
    return False


def make_reel(paths, out_path):
    lst = Path(out_path).with_suffix(".txt")
    lst.write_text("".join("file '{}'\n".format(Path(p).resolve().as_posix().replace("'", r"'\''")) for p in paths),
                   encoding="utf-8")
    r = run([FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out_path)])
    lst.unlink(missing_ok=True)
    return r.returncode == 0


# --------------------------------------------------------------------------- Ollama (optional, local AI)
OLLAMA = "http://127.0.0.1:11434"


def ollama_models():
    """List of installed model names, or None if Ollama is not running."""
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=1.5) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except Exception:
        return None


def ollama_caption(model, clip):
    prompt = (
        "You write titles and captions for short vertical gameplay videos (YouTube Shorts / Instagram Reels) "
        "of a 5v5 mobile MOBA game. Be punchy and fun, no cringe, no emojis in the title.\n"
        f"The clip shows: {clip.describe()}, lasting {int(clip.length)} seconds.\n"
        'Reply with JSON only: {"title": "max 8 words", "caption": "one short sentence", '
        '"hashtags": ["five", "words", "without", "hash", "symbol"]}'
    )
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "format": "json",
                       "options": {"temperature": 0.8}}).encode()
    req = urllib.request.Request(OLLAMA + "/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        data = json.loads(json.load(r)["response"])
    tags = data.get("hashtags") or []
    if isinstance(tags, str):
        tags = re.findall(r"[A-Za-z0-9_]+", tags)
    return {"title": str(data.get("title", "")).strip(),
            "caption": str(data.get("caption", "")).strip(),
            "hashtags": " ".join("#" + str(t).lstrip("#").replace(" ", "") for t in tags[:6])}
