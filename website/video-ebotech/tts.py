"""Buat suara narator (edge-tts) + timeline.json untuk video EBO TECH.
Jalankan: python tts.py   -> voice.wav, timeline.json
Kecepatan otomatis dinaikkan sedikit bila total > 45,5 detik."""
import asyncio, json, os, subprocess, sys, wave
import edge_tts

HERE = os.path.dirname(os.path.abspath(__file__))
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
N = json.load(open(os.path.join(HERE, "naskah.json"), encoding="utf-8"))
SR = 24000

async def synth(text, rate, mp3):
    c = edge_tts.Communicate(text, N["voice"], rate=rate, boundary="WordBoundary")
    words = []
    with open(mp3, "wb") as f:
        async for ch in c.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                words.append({"w": ch["text"], "s": ch["offset"] / 1e7, "e": (ch["offset"] + ch["duration"]) / 1e7})
    return words

def to_pcm(mp3):
    wav = mp3[:-4] + ".wav"
    subprocess.run([FFMPEG, "-loglevel", "error", "-y", "-i", mp3, "-ac", "1", "-ar", str(SR), "-sample_fmt", "s16", wav], check=True)
    with wave.open(wav) as w:
        return w.readframes(w.getnframes())

def build(rate):
    os.makedirs(os.path.join(HERE, "tmp"), exist_ok=True)
    gap, t, pcm, segs = N["gap"], 0.4, b"\x00\x00" * int(SR * 0.4), []
    for i, sg in enumerate(N["segments"]):
        mp3 = os.path.join(HERE, "tmp", f"seg{i}.mp3")
        words = asyncio.run(synth(sg["text"], rate, mp3))
        data = to_pcm(mp3)
        dur = len(data) / 2 / SR
        segs.append({**sg, "start": round(t, 3), "end": round(t + dur, 3),
                     "words": [{"w": w["w"], "s": round(t + w["s"], 3), "e": round(t + w["e"], 3)} for w in words]})
        pcm += data
        if i < len(N["segments"]) - 1:
            pcm += b"\x00\x00" * int(SR * gap); t += dur + gap
        else:
            t += dur
    tail = N["tail"]; pcm += b"\x00\x00" * int(SR * tail); total = t + tail
    return segs, pcm, total

for rate in [N["rate"], "+0%", "+4%", "+8%", "+12%"]:
    segs, pcm, total = build(rate)
    print(f"rate {rate}: total {total:.1f} s")
    if total <= 45.5:
        break
with wave.open(os.path.join(HERE, "voice.wav"), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)
json.dump({"total": round(total, 3), "rate": rate, "segments": segs}, open(os.path.join(HERE, "timeline.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("OK voice.wav + timeline.json", round(total, 1), "detik")
