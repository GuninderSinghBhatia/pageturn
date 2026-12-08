"""Render the launch film from the recorded reader clips and the saved Claude evaluation."""
import json
import os
from pathlib import Path
import subprocess
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
VIDEO = ROOT / "site/public/video"
WORK = ROOT / "scripts/demo-video/out/launch"
WORK.mkdir(parents=True, exist_ok=True)
FONTS = Path(os.environ["WINDIR"]) / "Fonts"
PAPER, INK, GRAY, BLUE, ORANGE = "#FAFAF9", "#171717", "#575965", "#2F5FD8", "#BD510C"
WIDTH, HEIGHT, FPS = 1280, 720, 30
REPORT = json.loads((ROOT / "rag-service/evals/reader_claude_optimized.json").read_text())
CASE = next(case for case in REPORT["cases"] if case["question"] == "Who tends the lighthouse?")


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)], check=True)


def text(draw, x, y, value, size, color=INK, bold=False):
    font = ImageFont.truetype(str(FONTS / ("segoeuib.ttf" if bold else "segoeui.ttf")), size)
    draw.text((x, y), value, fill=color, font=font, anchor="lt")


def canvas(section):
    im = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    d = ImageDraw.Draw(im)
    mark = Image.open(ROOT / "site/public/logo.png").convert("RGBA").resize((44, 44), Image.Resampling.LANCZOS)
    im.paste(mark, (60, 40), mark)
    text(d, 117, 46, "PageTurn", 30, bold=True)
    text(d, 60, 140, section, 23, BLUE, True)
    d.line((60, 102, 1220, 102), fill="#DCDDDC", width=2)
    return im, d


def shot(title, lines, subtitle, clip, name, duration, speed=1):
    im, d = canvas(title)
    for row, line in enumerate(lines):
        text(d, 58, 230 + row * 78, line, 63, ORANGE if row == len(lines)-1 else INK, True)
    for row, line in enumerate(subtitle):
        text(d, 60, 512 + row * 37, line, 26, GRAY)
    d.rounded_rectangle((546, 131, 1222, 642), 8, fill="#DFDFDC")
    plate = WORK / f"{name}.png"
    im.save(plate)
    ff("-loop", "1", "-framerate", FPS, "-i", plate, "-i", VIDEO / f"clips/{clip}.mp4",
       "-filter_complex", f"[1:v]setpts=PTS/{speed},fps=30,scale=664:498,tpad=stop_mode=clone:stop_duration=8[v];[0:v][v]overlay=552:137",
       "-t", duration, "-an", *ENCODE, WORK / f"{name}.mp4")


def card(name, im, duration, reveals=()):
    frame = WORK / f"{name}.png"
    im.save(frame)
    masks = [f"drawbox=x={x}:y={y}:w={w}:h={h}:color=0xFAFAF9:t=fill:enable='lt(t,{at})'"
             for x, y, w, h, at in reveals]
    ff("-loop", "1", "-framerate", FPS, "-i", frame, "-t", duration,
       *(["-vf", ",".join(masks)] if masks else []), *ENCODE, WORK / f"{name}.mp4")


def score(duration):
    """Original 120 BPM instrumental, with a four-chord bassline and syncopated lead."""
    sr = 44100
    mix = np.zeros((round(duration * sr), 2))
    rng = np.random.default_rng(120)
    def add(at, signal, pan=0):
        first = round(at * sr)
        n = min(len(signal), len(mix) - first)
        if n > 0:
            mix[first:first+n] += signal[:n, None] * np.array([1-pan, 1+pan])
    def tone(at, midi, length, volume, pan=0):
        t = np.arange(round(length * sr)) / sr
        phase = 2 * np.pi * 440 * 2 ** ((midi-69)/12) * t
        env = np.minimum(1, t/.009) * np.exp(-3*t/length) * np.minimum(1, (length-t)/.04)
        add(at, volume * env * (np.sin(phase) + .24*np.sin(2*phase) + .10*np.sin(3*phase)), pan)
    for beat in range(int(duration * 2)):
        at = beat / 2
        root, third = [(50, 4), (45, 4), (47, 3), (43, 4)][beat//4 % 4]
        t = np.arange(int(.22*sr)) / sr
        add(at, .48*np.exp(-19*t)*np.sin(2*np.pi*(48*t+2*(1-np.exp(-32*t)))))
        tone(at+.035, root-12, .37, .32)
        for note in [root+12, root+12+third, root+19]:
            tone(at+.25, note, .19, .072, -.18)
        if beat % 2:
            add(at, .14*rng.normal(size=len(t))*np.exp(-25*t))
        for offset in [0, .25]:
            noise = np.diff(rng.normal(size=round(.075*sr)+1))
            add(at+offset, .055*noise*np.exp(-np.arange(len(noise))/(sr*.021)), .2)
        if beat % 4 in [0, 2, 3]:
            tone(at+.125, root+[24, 0, 31, 24+third][beat%4], .30, .12, .25)
    mix *= np.minimum(1, (duration-np.arange(len(mix))/sr)/.6)[:, None]
    pcm = (np.tanh(mix*1.3)*27000).astype("<i2")
    with wave.open(str(WORK / "music.wav"), "wb") as wav:
        wav.setparams((2, 2, sr, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())


ENCODE = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
# Each incoming scene overlaps the previous one by half a beat.
scenes = [("opening", 4.25), ("ask", 6.25), ("who", 4.25), ("agent", 4.25),
          ("answer", 4.25), ("test", 6.25), ("close", 4)]
shot("The PDF reader for Windows", ["Your notes,", "right on", "the page."],
     ["Highlight a passage.", "Keep a note beside the line."], "highlight", "opening", 4.25)
shot("Ask the book", ["Ask a", "question."], ["Follow a citation back", "to the page it came from."], "ask", "ask", 6.25, 1.7)
shot("Spoiler Shield", ["Who is", "this?"], ["Look up a character up to", "your current reading position."], "who", "who", 4.25, 1.6)

im, d = canvas("Agentic Ask  /  Optional Python service")
text(d, 60, 208, "How agentic RAG works", 72, bold=True)
for i, (verb, detail) in enumerate([("Choose", "Pick a search tool"), ("Retrieve", "Find passages"), ("Check", "Verify the answer")]):
    x = 60+i*400
    d.line((x, 365, x+344, 365), fill=BLUE, width=4)
    text(d, x, 402, verb, 46, bold=True)
    text(d, x, 477, detail, 28, GRAY)
card("agent", im, 4.25, [(52+i*400, 350, 380, 190, .5+i*.5) for i in range(3)])

im, d = canvas("Agentic Ask  /  Recorded test result")
text(d, 60, 215, CASE["question"], 67, bold=True)
answer = CASE["answer"].split(";")[0] + "."
text(d, 60, 340, answer, 55, BLUE, True)
book, page = CASE["sources"][0]
text(d, 60, 460, f"Source    {book}, page {page}", 32, GRAY)
card("answer", im, 4.25, [(56, 322, 1170, 100, 1), (56, 445, 1170, 80, 1.5)])

im, d = canvas("Agentic Ask  /  Benchmark")
text(d, 60, 207, "50 reader questions.", 74, bold=True)
cases = REPORT["cases"]
for x, value, label in [(60, str(sum(c["correct"] for c in cases))+"/50", "Correct answers"),
                        (478, str(sum(c["faithful"] for c in cases))+"/50", "Evidence-backed answers"),
                        (918, "0/7", "Spoiler leaks")]:
    text(d, x, 365, value, 76, BLUE, True)
    text(d, x, 479, label, 26)
text(d, 60, 610, "Claude agent run on two synthetic books also used for tuning.", 24, GRAY)
card("test", im, 6.25, [(52, 350, 405, 190, .5), (465, 350, 445, 190, 1), (910, 350, 330, 190, 1.5)])

im, d = canvas("PageTurn for Windows")
text(d, 60, 218, "Open your next book.", 91, bold=True)
text(d, 62, 364, "Download PageTurn", 60, BLUE, True)
text(d, 64, 510, "pageturn-wheat.vercel.app", 35, GRAY)
card("close", im, 4)

elapsed = scenes[0][1]
inputs = []
filters = []
for i, (name, duration) in enumerate(scenes):
    inputs.extend(["-i", WORK / f"{name}.mp4"])
    if i:
        prev = "0:v" if i == 1 else f"v{i-1}"
        transition = "smoothleft" if i in (1, 3, 5) else "fade"
        filters.append(f"[{prev}][{i}:v]xfade=transition={transition}:duration=0.25:offset={elapsed-.25}[v{i}]")
        elapsed += duration-.25
score(elapsed)
ff(*inputs, "-i", WORK / "music.wav", "-filter_complex_threads", "2", "-filter_complex", ";".join(filters),
   "-map", f"[v{len(scenes)-1}]", "-map", f"{len(scenes)}:a", "-t", elapsed, *ENCODE,
   "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", WORK / "demo.mp4")
ff("-ss", "0.65", "-i", WORK / "demo.mp4", "-frames:v", "1", "-q:v", "2", WORK / "poster.jpg")
for name in ("demo.mp4", "poster.jpg"):
    (WORK / name).replace(VIDEO / name)
