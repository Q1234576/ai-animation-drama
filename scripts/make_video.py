#!/usr/bin/env python3
"""几句话 -> 完整视频：生成动画 + 配乐 + 旁白字幕 + 剪辑拼接。

生成动画和配乐走 fal.ai（需要环境变量 FAL_KEY，用你自己的额度）；
旁白和字幕走 edge-tts（免费）；剪辑拼接走 ffmpeg（GitHub 免费运行）。
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WORK = Path("work")
WORK.mkdir(exist_ok=True)
FAL_KEY = os.environ.get("FAL_KEY", "")
COMPOSIO_API_KEY = os.environ.get("COMPOSIO_API_KEY", "")
VIDEO_MODEL = os.environ.get("VIDEO_MODEL", "fal-ai/kling-video/v3/standard/text-to-video")
MUSIC_MODEL = os.environ.get("MUSIC_MODEL", "fal-ai/lyria2")


def run(cmd):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True)


def fal_call(model, payload):
    """提交 fal 队列任务并等结果。"""
    if not FAL_KEY:
        sys.exit("缺少 FAL_KEY：请在仓库 Settings > Secrets and variables > Actions 里添加 FAL_KEY")
    req = urllib.request.Request(
        f"https://queue.fal.run/{model}",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Key {FAL_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        submit = json.load(r)
    status_url = submit["status_url"]
    response_url = submit["response_url"]
    while True:
        req = urllib.request.Request(status_url, headers={"Authorization": f"Key {FAL_KEY}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            status = json.load(r)
        state = status.get("status")
        print(model, state, flush=True)
        if state == "COMPLETED":
            break
        if state in ("FAILED", "ERROR"):
            sys.exit(f"fal 任务失败: {status}")
        time.sleep(10)
    req = urllib.request.Request(response_url, headers={"Authorization": f"Key {FAL_KEY}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def composio_execute(tool, arguments):
    req = urllib.request.Request(
        f"https://backend.composio.dev/api/v3.1/tools/execute/{tool}",
        data=json.dumps({"connected_account_id": "instant_account", "arguments": arguments, "user_id": "default"}).encode(),
        headers={"x-api-key": COMPOSIO_API_KEY, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def composio_call(model, payload):
    """用 Composio Instant 免费额度调用 fal 模型。"""
    submit = composio_execute("FAL_AI_SUBMIT_ASYNC_JOB", {"model_id": model, "input": payload})
    data = submit.get("data") or {}
    request_id = data.get("request_id")
    if not request_id:
        sys.exit(f"Composio 提交失败: {submit}")
    while True:
        result = composio_execute("FAL_AI_GET_QUEUE_REQUEST_RESULT", {"request_id": request_id})
        data = result.get("data") or {}
        state = data.get("status")
        print(model, state, flush=True)
        if state == "COMPLETED":
            return data.get("result") or data
        if state == "FAILED":
            sys.exit(f"Composio 任务失败: {result}")
        time.sleep(10)


def generate(model, payload):
    if COMPOSIO_API_KEY:
        return composio_call(model, payload)
    return fal_call(model, payload)


def find_url(obj, suffixes):
    if isinstance(obj, dict):
        url = obj.get("url")
        if isinstance(url, str) and url.split("?")[0].lower().endswith(suffixes):
            return url
        for v in obj.values():
            found = find_url(v, suffixes)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_url(v, suffixes)
            if found:
                return found
    return None


def download(url, dest):
    print("download", url, "->", dest, flush=True)
    urllib.request.urlretrieve(url, dest)


def split_scenes(story, max_scenes=6):
    parts = [p.strip() for p in re.split(r"[。！？!?；;\n]+", story) if p.strip()]
    if not parts:
        parts = [story.strip()]
    return parts[:max_scenes]


def main():
    story = os.environ["STORY"]
    style = os.environ.get("STYLE", "电影感动画，画面精美，动作流畅")
    music_prompt = os.environ.get("MUSIC_PROMPT", "gentle instrumental background music, no vocals")
    voice = os.environ.get("VOICE", "zh-CN-XiaoxiaoNeural")
    aspect = os.environ.get("ASPECT", "16:9")
    width, height = (1920, 1080) if aspect == "16:9" else (1080, 1920)

    scenes = split_scenes(story)
    print("分镜:", scenes, flush=True)

    # 1) 生成动画：每句话一个镜头
    clips = []
    for i, scene in enumerate(scenes):
        result = generate(VIDEO_MODEL, {
            "prompt": f"{scene}。风格：{style}。无文字，无水印。",
            "duration": "5",
            "aspect_ratio": aspect,
            "negative_prompt": "text, subtitles, watermark, deformed hands, blurry",
        })
        url = find_url(result, (".mp4", ".mov", ".webm"))
        if not url:
            sys.exit(f"第 {i+1} 个镜头没拿到视频地址: {result}")
        clip = WORK / f"clip{i}.mp4"
        download(url, clip)
        clips.append(clip)

    # 2) 配乐（Composio Instant 不支持配乐模型时跳过，只用旁白）
    music = WORK / "music.mp3"
    if COMPOSIO_API_KEY:
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "60", str(music)])
    else:
        result = fal_call(MUSIC_MODEL, {"prompt": music_prompt})
        url = find_url(result, (".mp3", ".wav", ".m4a", ".ogg"))
        if not url:
            sys.exit(f"配乐没拿到音频地址: {result}")
        download(url, music)

    # 3) 旁白 + 字幕（edge-tts，免费）
    narration = WORK / "narration.mp3"
    subtitles = WORK / "narration.srt"
    run(["edge-tts", "--voice", voice, "--text", story,
         "--write-media", str(narration), "--write-subtitles", str(subtitles)])

    # 4) 剪辑拼接：统一尺寸后拼接
    normalized = []
    for i, clip in enumerate(clips):
        out = WORK / f"norm{i}.mp4"
        run(["ffmpeg", "-y", "-i", str(clip),
             "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps=30,format=yuv420p",
             "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18", str(out)])
        normalized.append(out)
    concat_list = WORK / "concat.txt"
    concat_list.write_text("".join(f"file '{p.resolve()}'\n" for p in normalized))
    silent = WORK / "silent.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
         "-c", "copy", str(silent)])

    # 5) 合旁白 + 配乐（配乐压低音量）+ 烧字幕，出成品
    final = Path("final.mp4")
    sub_path = str(subtitles.resolve()).replace(":", "\\:")
    run(["ffmpeg", "-y", "-i", str(silent), "-i", str(narration),
         "-stream_loop", "-1", "-i", str(music),
         "-filter_complex",
         f"[0:v]subtitles='{sub_path}':force_style='FontName=Noto Sans CJK SC,FontSize=22,PrimaryColour=&HFFFFFF,OutlineColour=&H000000,BorderStyle=1,Outline=2,MarginV=40'[v];"
         "[1:a]volume=1.0[voice];[2:a]volume=0.15[music];"
         "[voice][music]amix=inputs=2:duration=first:dropout_transition=2[a]",
         "-map", "[v]", "-map", "[a]", "-shortest",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18",
         "-c:a", "aac", "-b:a", "192k", str(final)])
    print("成品:", final.resolve(), flush=True)


if __name__ == "__main__":
    main()
