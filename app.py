from __future__ import annotations

import re
import json
import threading
import tempfile
import uuid
import os
import time
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

import whisper
from deep_translator import GoogleTranslator, MyMemoryTranslator
from fastapi import FastAPI, File, Form, UploadFile
from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from gtts import gTTS

BASE_DIR = Path(__file__).resolve().parent
SENTENCES_PATH = BASE_DIR / "sentences.txt"
STATIC_DIR = BASE_DIR / "static"
JOBS_DIR = BASE_DIR / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Shadowing Whisper Service")

MODEL_NAME = os.getenv("WHISPER_MODEL", "tiny")
MAX_VIDEO_SIZE = 1_000_000_000
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
SUPPORTED_LANGUAGES = {"en", "ru"}
TRANSLATOR_LANGUAGE_NAMES = {"en": "english", "ru": "russian"}
_model = None
_video_tasks: dict[str, dict] = {}
_tasks_lock = threading.Lock()
_ssl_insecure_enabled = False


def get_model():
    global _model
    if _model is None:
        try:
            _model = whisper.load_model(MODEL_NAME)
        except (ssl.SSLCertVerificationError, urllib.error.URLError):
            enable_insecure_ssl()
            _model = whisper.load_model(MODEL_NAME)
    return _model


def load_sentences() -> list[str]:
    if not SENTENCES_PATH.exists():
        return []
    lines = [line.strip() for line in SENTENCES_PATH.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if line]


def normalize_text(text: str) -> str:
    lowered = text.lower().strip()
    cleaned = re.sub(r"[^a-z0-9\s]", " ", lowered)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def similarity(expected: str, actual: str) -> float:
    expected_norm = normalize_text(expected)
    actual_norm = normalize_text(actual)
    if not expected_norm and not actual_norm:
        return 1.0
    if not expected_norm or not actual_norm:
        return 0.0
    return SequenceMatcher(None, expected_norm, actual_norm).ratio()


def format_timestamp(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    sec = seconds % 60
    millis = int((sec - int(sec)) * 1000)
    return f"{hours:02}:{minutes:02}:{int(sec):02},{millis:03}"


def write_srt(path: Path, segments: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for i, segment in enumerate(segments, start=1):
            start = format_timestamp(float(segment.get("start", 0.0)))
            end = format_timestamp(float(segment.get("end", 0.0)))
            text = (segment.get("text") or "").strip()
            f.write(f"{i}\n{start} --> {end}\n{text}\n\n")


def parse_timestamp(value: str) -> float:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def parse_srt(path: Path) -> list[dict]:
    content = path.read_text(encoding="utf-8-sig")
    blocks = re.split(r"\n\s*\n", content.strip())
    segments = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        start, end = [part.strip() for part in lines[1].split("-->", 1)]
        segments.append({
            "start": parse_timestamp(start),
            "end": parse_timestamp(end),
            "text": " ".join(lines[2:]),
        })
    if not segments:
        raise RuntimeError("No valid subtitle entries found in the SRT file.")
    return segments


def set_task(task_id: str, **kwargs) -> None:
    with _tasks_lock:
        current = _video_tasks.get(task_id, {})
        current.update(kwargs)
        _video_tasks[task_id] = current


def enable_insecure_ssl() -> None:
    global _ssl_insecure_enabled
    if _ssl_insecure_enabled:
        return
    ssl._create_default_https_context = ssl._create_unverified_context
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl._create_unverified_context())))
    os.environ["PYTHONHTTPSVERIFY"] = "0"
    _ssl_insecure_enabled = True


def sanitize_stem(filename: str) -> str:
    stem = Path(filename).stem or "video"
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", stem).strip("._-")
    return cleaned or "video"


def _chunked(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def translate_segments(segments: list[dict], source_language: str, target_language: str) -> list[dict]:
    if source_language == target_language:
        return [
            {
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": (seg.get("text") or "").strip(),
            }
            for seg in segments
        ]
    source_lines = [(seg.get("text") or "").strip() for seg in segments]
    translated_lines = [""] * len(source_lines)
    non_empty_positions = [i for i, text in enumerate(source_lines) if text]
    # Translate multiple subtitle lines per request. The previous one-request-
    # per-line approach exhausted free-provider quotas on long SRT files.
    translated_by_batch = translate_batches_via_google_web(
        source_lines, non_empty_positions, source_language, target_language
    )
    for position, translated_text in translated_by_batch.items():
        translated_lines[position] = translated_text
    if len(translated_by_batch) == len(non_empty_positions):
        return [
            {
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": translated_text,
            }
            for seg, translated_text in zip(segments, translated_lines)
        ]

    # MyMemory is used as a fallback for batches rejected by Google.
    translators = [
        MyMemoryTranslator(
            source=TRANSLATOR_LANGUAGE_NAMES[source_language],
            target=TRANSLATOR_LANGUAGE_NAMES[target_language],
        ),
        GoogleTranslator(source=source_language, target=target_language),
    ]
    # GoogleTranslator sends one request per line internally. Throttle requests
    # and retry rate-limit/network errors for any batch lines that remain.
    missing = [(idx, source_lines[idx]) for idx in non_empty_positions if not translated_lines[idx]]
    for idx, source_text in missing:
        last_error = None
        for translator in translators:
            for attempt in range(2):
                try:
                    translated_lines[idx] = translator.translate(source_text)
                    break
                except Exception as exc:
                    last_error = exc
                    time.sleep(2 ** attempt)
            if translated_lines[idx]:
                break
        if not translated_lines[idx]:
            raise RuntimeError(
                f"Translation failed for subtitle {idx + 1}: {last_error}. "
                "Both translation providers rejected the request."
            )
        time.sleep(0.35)

    translated = []
    for seg, translated_text in zip(segments, translated_lines):
        translated.append(
            {
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": translated_text,
            }
        )
    return translated


def translate_batches_via_google_web(
    source_lines: list[str], positions: list[int], source_language: str, target_language: str
) -> dict[int, str]:
    translated: dict[int, str] = {}
    batch_positions: list[int] = []
    batch_texts: list[str] = []
    batch_length = 0

    def flush_batch() -> None:
        nonlocal batch_positions, batch_texts, batch_length
        if not batch_positions:
            return
        markers = [f"__SUBTITLE_{i}__" for i in range(len(batch_texts))]
        query = "\n".join(f"{marker} {text}" for marker, text in zip(markers, batch_texts))
        params = urllib.parse.urlencode({
            "client": "gtx", "sl": source_language, "tl": target_language, "dt": "t", "q": query,
        })
        try:
            url = f"https://translate.googleapis.com/translate_a/single?{params}"
            with urllib.request.urlopen(url, timeout=45, context=ssl._create_unverified_context()) as response:
                data = json.loads(response.read().decode("utf-8"))
            result = "".join(part[0] for part in (data[0] or []) if part and part[0])
            for local_index, marker in enumerate(markers):
                start = result.find(marker)
                if start < 0:
                    continue
                text_start = start + len(marker)
                next_marker = result.find("__SUBTITLE_", text_start)
                translated_text = result[text_start:next_marker if next_marker >= 0 else None].strip()
                if translated_text:
                    translated[batch_positions[local_index]] = translated_text
        except Exception:
            pass
        batch_positions, batch_texts, batch_length = [], [], 0

    for position in positions:
        text = source_lines[position]
        if batch_texts and (len(batch_texts) >= 20 or batch_length + len(text) > 3000):
            flush_batch()
        batch_positions.append(position)
        batch_texts.append(text)
        batch_length += len(text)
    flush_batch()
    return translated


def create_subtitled_video(
    video_path: Path,
    source_srt: Path,
    translated_srt: Path,
    output_path: Path,
    source_language: str,
    target_language: str,
) -> None:
    command = [
        "ffmpeg", "-y", "-i", str(video_path), "-i", str(source_srt), "-i", str(translated_srt),
        "-map", "0:v:0", "-map", "0:a:0?", "-map", "1:0", "-map", "2:0",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-c:s", "mov_text",
        "-metadata:s:s:0", f"language={source_language}", "-metadata:s:s:0", f"title={source_language.upper()}",
        "-metadata:s:s:1", f"language={target_language}", "-metadata:s:s:1", f"title={target_language.upper()}",
        str(output_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=3600)
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg export failed: {result.stderr[-1200:]}")


def process_video_job(
    task_id: str,
    video_path: Path,
    original_name: str,
    source_language: str,
    target_language: str,
    generate_source_srt: bool = True,
    generate_translated_srt: bool = True,
    generate_audio: bool = True,
    export_video: bool = True,
) -> None:
    try:
        started = time.time()
        set_task(task_id, status="processing", progress=10, message="Analyzing video...")
        model = get_model()
        set_task(task_id, status="processing", progress=20, message="Recognizing speech...")
        result = model.transcribe(str(video_path), language=source_language, task="transcribe", fp16=False)
        en_segments = result.get("segments") or []
        if not en_segments:
            raise RuntimeError("Whisper returned empty subtitles.")

        safe_stem = sanitize_stem(original_name)
        job_dir = JOBS_DIR / task_id
        source_srt = job_dir / f"{safe_stem}_{source_language}.srt"
        translated_suffix = target_language if target_language != source_language else f"{target_language}_translated"
        translated_srt = job_dir / f"{safe_stem}_{translated_suffix}.srt"
        ru_mp3 = job_dir / f"{safe_stem}_{target_language}.mp3"
        subtitled_video = job_dir / f"{safe_stem}_subtitled.mp4"

        set_task(task_id, status="processing", progress=50, message="Saving source subtitles...")
        if generate_source_srt or export_video:
            write_srt(source_srt, en_segments)

        needs_translation = generate_translated_srt or generate_audio or export_video
        ru_segments = []
        if needs_translation:
            set_task(task_id, status="processing", progress=65, message="Translating subtitles...")
            ru_segments = translate_segments(en_segments, source_language, target_language)
            write_srt(translated_srt, ru_segments)

        ru_text = " ".join((s.get("text") or "").strip() for s in ru_segments if (s.get("text") or "").strip())
        if generate_audio:
            set_task(task_id, status="processing", progress=78, message="Generating translated audio...")
            if not ru_text:
                raise RuntimeError("No translated text to synthesize.")
            gTTS(text=ru_text, lang=target_language, slow=False).save(str(ru_mp3))

        if export_video:
            set_task(task_id, status="processing", progress=88, message="Exporting video with subtitle tracks...")
            create_subtitled_video(video_path, source_srt, translated_srt, subtitled_video, source_language, target_language)

        elapsed = int(time.time() - started)
        set_task(
            task_id,
            status="completed",
            progress=100,
            message=f"Done in ~{elapsed}s.",
            files={
                **({"source_srt": {"name": source_srt.name, "url": f"/api/video-file/{task_id}/{source_srt.name}"}} if generate_source_srt else {}),
                **({"translated_srt": {"name": translated_srt.name, "url": f"/api/video-file/{task_id}/{translated_srt.name}"}} if generate_translated_srt else {}),
                **({"russian_audio": {"name": ru_mp3.name, "url": f"/api/video-file/{task_id}/{ru_mp3.name}"}} if generate_audio else {}),
                **({"subtitled_video": {"name": subtitled_video.name, "url": f"/api/video-file/{task_id}/{subtitled_video.name}"}} if export_video else {}),
            },
        )
    except Exception as exc:
        set_task(task_id, status="failed", message=str(exc))


@app.get("/api/sentences")
def get_sentences():
    return {"sentences": load_sentences()}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/video-process")
async def start_video_process(
    video: UploadFile = File(...),
    source_language: str = Form("en"),
    target_language: str = Form("ru"),
    generate_source_srt: bool = Form(True),
    generate_translated_srt: bool = Form(True),
    generate_audio: bool = Form(True),
    export_video: bool = Form(True),
):
    if source_language not in SUPPORTED_LANGUAGES or target_language not in SUPPORTED_LANGUAGES:
        raise HTTPException(status_code=400, detail="Unsupported language. Choose English or Russian.")
    task_id = uuid.uuid4().hex
    job_dir = JOBS_DIR / task_id
    job_dir.mkdir(parents=True, exist_ok=True)

    suffix = Path(video.filename or "video.mp4").suffix.lower() or ".mp4"
    if suffix not in VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported video format. Use MP4, MOV, MKV, AVI, WEBM or M4V.")
    if not any((generate_source_srt, generate_translated_srt, generate_audio, export_video)):
        raise HTTPException(status_code=400, detail="Choose at least one output.")
    input_path = job_dir / f"input{suffix}"
    content = await video.read()
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded video is empty.")
    if len(content) > MAX_VIDEO_SIZE:
        raise HTTPException(status_code=413, detail="Video is too large. Maximum size is 1 GB.")
    input_path.write_bytes(content)

    set_task(task_id, status="queued", progress=0, message="Queued...", files={})
    thread = threading.Thread(
        target=process_video_job,
        args=(task_id, input_path, video.filename or "video.mp4", source_language, target_language,
              generate_source_srt, generate_translated_srt, generate_audio, export_video),
        daemon=True,
    )
    thread.start()
    return {"task_id": task_id}


def process_srt_translation(task_id: str, srt_path: Path, original_name: str, source_language: str, target_language: str) -> None:
    try:
        set_task(task_id, status="processing", progress=15, message="Reading subtitles...")
        segments = parse_srt(srt_path)
        set_task(task_id, status="processing", progress=35, message="Translating subtitles...")
        translated = translate_segments(segments, source_language, target_language)
        output_name = f"{sanitize_stem(original_name)}_{target_language}_translated.srt"
        output_path = srt_path.parent / output_name
        write_srt(output_path, translated)
        set_task(task_id, status="completed", progress=100, message="Translation complete.", files={
            "translated_srt": {"name": output_name, "url": f"/api/video-file/{task_id}/{output_name}"},
        })
    except Exception as exc:
        set_task(task_id, status="failed", message=str(exc))


@app.post("/api/subtitle-translate")
async def start_subtitle_translation(
    subtitle: UploadFile = File(...),
    source_language: str = Form("en"),
    target_language: str = Form("ru"),
):
    if source_language not in SUPPORTED_LANGUAGES or target_language not in SUPPORTED_LANGUAGES:
        raise HTTPException(status_code=400, detail="Unsupported language. Choose English or Russian.")
    if Path(subtitle.filename or "subtitles.srt").suffix.lower() != ".srt":
        raise HTTPException(status_code=400, detail="Upload an SRT file.")
    content = await subtitle.read()
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded SRT file is empty.")
    task_id = uuid.uuid4().hex
    job_dir = JOBS_DIR / task_id
    job_dir.mkdir(parents=True, exist_ok=True)
    srt_path = job_dir / "input.srt"
    srt_path.write_bytes(content)
    set_task(task_id, status="queued", progress=0, message="Queued...", files={})
    threading.Thread(
        target=process_srt_translation,
        args=(task_id, srt_path, subtitle.filename or "subtitles.srt", source_language, target_language),
        daemon=True,
    ).start()
    return {"task_id": task_id}


@app.get("/api/video-process/{task_id}")
def get_video_process_status(task_id: str):
    with _tasks_lock:
        task = _video_tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.get("/api/video-file/{task_id}/{filename}")
def download_video_file(task_id: str, filename: str):
    job_dir = (JOBS_DIR / task_id).resolve()
    target = (job_dir / filename).resolve()
    if job_dir not in target.parents and job_dir != target.parent:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path=target, filename=target.name)


@app.post("/api/transcribe")
async def transcribe_audio(
    audio: UploadFile = File(...),
    expected: str = Form(...),
    language: str = Form("en"),
    threshold: float = Form(0.78),
):
    suffix = Path(audio.filename or "recording.webm").suffix or ".webm"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_file:
        content = await audio.read()
        temp_file.write(content)
        temp_path = temp_file.name

    model = get_model()
    try:
        result = model.transcribe(temp_path, language=language, fp16=False)
        recognized = (result.get("text") or "").strip()
        score = similarity(expected, recognized)
        auto_next = score >= threshold
    finally:
        Path(temp_path).unlink(missing_ok=True)

    return JSONResponse(
        {
            "recognized": recognized,
            "expected": expected,
            "score": round(score, 3),
            "threshold": threshold,
            "auto_next": auto_next,
        }
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
