"""Turn the frames captured by kaya-demo-video.mjs into an H.264 MP4 at a steady 30 fps, with the voiceover.

Chrome's screencast sends a frame only when the screen changes, so each frame is held until the next one's timestamp.
Each narration WAV (make_kaya_voice.ps1) is placed where the script started that segment (cues.json).
Usage: python make_kaya_video.py <frames dir> <out.mp4> <ffmpeg> [<voice dir>]
       (ffmpeg: a full build with libx264 and aac, e.g. from imageio-ffmpeg)
"""
import json
import subprocess
import sys
from pathlib import Path

frames_dir, out, ffmpeg = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
voice_dir = Path(sys.argv[4]) if len(sys.argv) > 4 else None
frames = json.loads((frames_dir / "frames.json").read_text())
start = frames[0]["t"]
lines = []
for cur, nxt in zip(frames, frames[1:] + [None]):
    dur = (nxt["t"] - cur["t"]) if nxt else 1.5
    lines += [f"file '{cur['name']}'", f"duration {max(dur, 0.001):.4f}"]
lines.append(f"file '{frames[-1]['name']}'")  # the concat demuxer needs the last file twice to honour its duration
(frames_dir / "list.txt").write_text("\n".join(lines) + "\n")

cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(frames_dir / "list.txt")]
audio = []
if voice_dir:
    cues = json.loads((frames_dir / "cues.json").read_text())
    parts = []
    for i, c in enumerate(cues, start=1):
        cmd += ["-i", str(voice_dir / f"{c['id']}.wav")]
        ms = max(0, round((c["t"] - start) * 1000))
        parts.append(f"[{i}:a]aresample=48000,adelay={ms}|{ms}[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(1, len(cues) + 1))
    graph = ";".join(parts) + f";{mix}amix=inputs={len(cues)}:duration=longest:normalize=0,volume=1.6,alimiter=limit=0.95[voice]"
    audio = ["-filter_complex", graph, "-map", "0:v", "-map", "[voice]", "-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    print("voice cues:", ", ".join(f"{c['id']}@{c['t'] - start:.1f}s" for c in cues))
out.parent.mkdir(parents=True, exist_ok=True)
cmd += audio + ["-vf", "fps=30,scale=1920:1080:flags=lanczos:out_range=tv,format=yuv420p", "-pix_fmt", "yuv420p", "-color_range", "tv", "-c:v", "libx264", "-preset", "slow",
                "-crf", "18", "-movflags", "+faststart", str(out)]
subprocess.run(cmd, check=True)
print(f"{out} ({out.stat().st_size / 1e6:.1f} MB, {frames[-1]['t'] - start + 1.5:.0f} s)")
