#!/usr/bin/env python3
"""Satrahvin Seedhi video builder.

clips/*.mp4 (sorted by name) + script.json + config.json
  -> Google TTS (gTTS) voices per character, timed to the shot list
  -> burned-in Hindi captions
  -> output/final.mp4

Set FAKE_TTS=1 to test the pipeline without internet (beeps instead of speech).
"""
import glob, hashlib, json, os, subprocess, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
CFG = json.load(open("config.json", encoding="utf-8"))
SCRIPT = json.load(open("script.json", encoding="utf-8"))["shots"]
FAKE = os.environ.get("FAKE_TTS") == "1"

for d in ("tmp", "tts", "output"):
    os.makedirs(d, exist_ok=True)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("COMMAND FAILED:", " ".join(cmd))
        print(r.stderr[-3000:])
        sys.exit(1)
    return r.stdout


def probe_duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", path])
    return float(out.strip())


def has_audio(path):
    out = run(["ffprobe", "-v", "error", "-select_streams", "a",
               "-show_entries", "stream=codec_type", "-of", "csv=p=0", path])
    return "audio" in out


# ---------- 1. video: stills (Ken Burns) or Canva clips ----------
W, H, FPS = CFG["width"], CFG["height"], CFG["fps"]
keep_audio = CFG["keep_clip_audio"]
mode = CFG.get("mode", "auto")
IMG_EXT = ("png", "jpg", "jpeg", "webp")


def find_image(n):
    for ext in IMG_EXT:
        for name in (f"shot{n:02d}", f"shot{n}"):
            p = f"images/{name}.{ext}"
            if os.path.exists(p):
                return p
    return None


have_images = any(find_image(s["shot"]) for s in SCRIPT)
clips = sorted(glob.glob("clips/*.mp4"))
if mode == "auto":
    mode = "stills" if have_images else "clips"

MOTIONS = ["zoom_in", "pan_left", "zoom_out", "pan_right"]


def still_to_clip(img, dur, motion, out):
    n = max(1, int(round(dur * FPS)))
    # big canvas first so the slow zoom does not jitter
    base = f"scale={W*3}:{H*3}:force_original_aspect_ratio=increase,crop={W*3}:{H*3}"
    if motion == "zoom_out":
        z, x, y = f"1.15-0.15*on/{n}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif motion == "pan_left":
        z, x, y = "1.12", f"(iw-iw/zoom)*(1-on/{n})", "ih/2-(ih/zoom/2)"
    elif motion == "pan_right":
        z, x, y = "1.12", f"(iw-iw/zoom)*on/{n}", "ih/2-(ih/zoom/2)"
    else:  # zoom_in
        z, x, y = f"1+0.15*on/{n}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    vf = (f"{base},zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={W}x{H}:fps={FPS},"
          f"setsar=1,format=yuv420p")
    run(["ffmpeg", "-y", "-loop", "1", "-i", img, "-vf", vf, "-frames:v", str(n),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-an", out])


norm = []
if mode == "stills":
    last_img = None
    for i, s in enumerate(SCRIPT):
        img = find_image(s["shot"]) or last_img
        last_img = img
        out = f"tmp/still_{i:02d}.mp4"
        if img is None:
            run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                 f"color=c=black:s={W}x{H}:d={s['duration']}:r={FPS}", "-c:v", "libx264",
                 "-pix_fmt", "yuv420p", out])
        else:
            motion = s.get("motion") or MOTIONS[i % len(MOTIONS)]
            still_to_clip(img, float(s["duration"]), motion, out)
        norm.append(out)
    keep_audio = False
    print(f"Stills mode: {sum(1 for s in SCRIPT if find_image(s['shot']))} image(s) for {len(SCRIPT)} shots")
else:
    if not clips:
        sys.exit("Nothing to build. Put images in images/ (shot01.png ...) or Canva clips in clips/ (part1.mp4 ...).")
    for i, c in enumerate(clips):
        out = f"tmp/norm_{i:02d}.mp4"
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1"
        cmd = ["ffmpeg", "-y", "-i", c, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "20", "-pix_fmt", "yuv420p"]
        if keep_audio and has_audio(c):
            cmd += ["-c:a", "aac", "-ar", "44100", "-ac", "2"]
        else:
            cmd += ["-an"]
        run(cmd + [out])
        norm.append(out)

    if keep_audio:
        fixed = []
        for i, n in enumerate(norm):
            if has_audio(n):
                fixed.append(n)
            else:
                out = f"tmp/norm_a_{i:02d}.mp4"
                run(["ffmpeg", "-y", "-i", n, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                     "-shortest", "-c:v", "copy", "-c:a", "aac", out])
                fixed.append(out)
        norm = fixed

with open("tmp/list.txt", "w") as f:
    for n in norm:
        f.write(f"file '{os.path.abspath(n)}'\n")
run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "tmp/list.txt", "-c", "copy", "tmp/video.mp4"])
TOTAL = probe_duration("tmp/video.mp4")
print(f"Joined {len(norm)} piece(s) in {mode} mode, {TOTAL:.1f}s")

# ---------- 2. voices ----------

def make_tts(speaker, text):
    key = hashlib.md5(f"{speaker}|{text}|{FAKE}".encode("utf-8")).hexdigest()[:12]
    raw = f"tts/{key}_raw.mp3"
    final = f"tts/{key}.wav"
    if os.path.exists(final):
        return final
    if FAKE:
        secs = max(0.8, len(text) * 0.07)
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}",
             "-ar", "24000", raw])
    else:
        from gtts import gTTS
        gTTS(text=text, lang="hi").save(raw)
    v = CFG["voices"].get(speaker, CFG["voices"]["narrator"])
    sr = int(run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                  "stream=sample_rate", "-of", "default=nw=1:nk=1", raw]).strip())
    r = 2 ** (v["pitch"] / 12.0)
    tempo = (1.0 / r) * v["speed"]
    af = f"asetrate={sr*r:.0f},aresample={sr},atempo={tempo:.4f}"
    run(["ffmpeg", "-y", "-i", raw, "-af", af, "-ar", "44100", "-ac", "1", final])
    return final


# ---------- 3. timing ----------
events = []  # (start_sec, wav, text, speaker, speedup)
warnings = []
for shot in SCRIPT:
    if not shot["lines"]:
        continue
    s0 = float(shot["start"])
    if s0 >= TOTAL:
        continue  # that part of the video is not uploaded yet
    avail = float(shot["duration"]) - CFG["lead_in_sec"] - 0.1
    wavs = []
    for ln in shot["lines"]:
        w = make_tts(ln["speaker"], ln["text"])
        wavs.append((ln, w, probe_duration(w)))
    gap = 0.2
    need = sum(d for _, _, d in wavs) + gap * (len(wavs) - 1)
    speedup = 1.0
    if need > avail:
        speedup = min(need / avail, CFG["max_speedup"])
        if need / speedup > avail + 0.05:
            warnings.append(f"Shot {shot['shot']}: voice is {need:.1f}s but only {avail:.1f}s fits "
                            f"- shorten the line or lengthen the shot")
    t = s0 + CFG["lead_in_sec"]
    for ln, w, d in wavs:
        dd = d / speedup
        events.append((t, w, ln["text"], ln["speaker"], speedup, dd))
        t += dd + gap

# ---------- 4. mix audio ----------
inputs, filters, labels = [], [], []
idx = 0
for (t, w, text, sp, speedup, dd) in events:
    inputs += ["-i", w]
    ms = int(t * 1000)
    chain = f"[{idx}:a]"
    if speedup > 1.001:
        chain += f"atempo={speedup:.4f},"
    chain += f"adelay={ms}|{ms},volume={CFG['voice_volume']}[v{idx}]"
    filters.append(chain)
    labels.append(f"[v{idx}]")
    idx += 1

music = next(iter(sorted(glob.glob("music/*.mp3") + glob.glob("music/*.wav"))), None)
if music:
    inputs += ["-stream_loop", "-1", "-i", music]
    filters.append(f"[{idx}:a]volume={CFG['music_volume']},atrim=0:{TOTAL}[m]")
    labels.append("[m]")
    idx += 1
if keep_audio:
    inputs += ["-i", "tmp/video.mp4"]
    filters.append(f"[{idx}:a]volume={CFG['clip_audio_volume']}[c]")
    labels.append("[c]")
    idx += 1

if labels:
    filters.append("".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=longest,"
                   f"apad,atrim=0:{TOTAL:.3f}[aout]")
    run(["ffmpeg", "-y"] + inputs + ["-filter_complex", ";".join(filters),
         "-map", "[aout]", "-ar", "44100", "-ac", "2", "tmp/audio.wav"])
else:
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
         "-t", f"{TOTAL:.3f}", "tmp/audio.wav"])

# ---------- 5. captions ----------

def srt_time(x):
    ms = int(round(x * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def wrap(text, width=22):
    words, lines, cur = text.split(), [], ""
    for wd in words:
        if cur and len(cur) + 1 + len(wd) > width:
            lines.append(cur)
            cur = wd
        else:
            cur = (cur + " " + wd).strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines)


with open("output/captions.srt", "w", encoding="utf-8") as f:
    for n, (t, w, text, sp, speedup, dd) in enumerate(events, 1):
        f.write(f"{n}\n{srt_time(t)} --> {srt_time(min(t + dd + 0.15, TOTAL))}\n{wrap(text)}\n\n")

# ---------- 6. final render ----------
cmd = ["ffmpeg", "-y", "-i", "tmp/video.mp4", "-i", "tmp/audio.wav"]
if CFG["captions"] and events:
    style = ("FontName=Noto Sans Devanagari,FontSize=13,Bold=1,PrimaryColour=&H00FFFFFF,"
             "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,Alignment=2,MarginV=70")
    cmd += ["-vf", f"subtitles=output/captions.srt:force_style='{style}'"]
cmd += ["-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "medium", "-crf", "21",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest",
        "-movflags", "+faststart", "output/final.mp4"]
run(cmd)

print(f"\nDone: output/final.mp4 ({TOTAL:.1f}s, {len(events)} voice lines)")
for w in warnings:
    print("WARNING:", w)
