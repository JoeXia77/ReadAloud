import argparse
import base64
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import wave
import winsound
from tkinter import messagebox
from typing import Callable, Optional


ENGINE_WINDOWS = "windows"
ENGINE_PIPER = "piper"
DEFAULT_PIPER_MODEL = "zh_CN-xiao_ya-medium"
DEFAULT_PIPER_DATA_DIR = os.path.join("models", "piper")
_PIPER_CACHE = {"key": None, "voice": None, "synthesis_config_cls": None}
_PIPER_CACHE_LOCK = threading.Lock()
_PIPER_SYNTH_LOCK = threading.Lock()


def is_frozen_runtime() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_runtime_base_dir() -> str:
    if is_frozen_runtime():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def resolve_runtime_path(path: str) -> str:
    if os.path.isabs(path):
        return path
    return os.path.join(get_runtime_base_dir(), path)


def has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def build_windows_ps_script(text: str, rate: int, volume: int) -> str:
    text_b64 = base64.b64encode(text.encode("utf-16-le")).decode("ascii")
    prefer_chinese = "$true" if has_chinese(text) else "$false"

    return (
        "$ErrorActionPreference = 'Stop';"
        "$speaker = New-Object -ComObject SAPI.SpVoice;"
        f"$speaker.Rate = {rate};"
        f"$speaker.Volume = {volume};"
        f"$preferChinese = {prefer_chinese};"
        "if ($preferChinese) {"
        "  $voices = $speaker.GetVoices();"
        "  $selected = $null;"
        "  $bestScore = -1;"
        "  foreach ($v in $voices) {"
        "    $score = 0;"
        "    try { $lang = $v.GetAttribute('Language') } catch { $lang = '' };"
        "    try { $desc = $v.GetDescription() } catch { $desc = '' };"
        "    if ($lang -match '(^|;)804($|;)') { $score = 3 }"
        "    elseif ($lang -match '(^|;)404($|;)') { $score = 2 }"
        "    elseif ($lang -match '804|404') { $score = 1 };"
        "    if ($desc -match 'Chinese|Mandarin|Cantonese|Hong Kong|Taiwan') { $score += 1 };"
        "    if ($score -gt $bestScore) { $bestScore = $score; $selected = $v };"
        "  };"
        "  if ($selected -ne $null -and $bestScore -gt 0) { $speaker.Voice = $selected };"
        "};"
        f"$bytes = [Convert]::FromBase64String('{text_b64}');"
        "$text = [System.Text.Encoding]::Unicode.GetString($bytes);"
        "[void]$speaker.Speak($text);"
    )


def build_windows_speech_process(text: str, rate: int = 0, volume: int = 100) -> subprocess.Popen:
    ps_script = build_windows_ps_script(text, rate=rate, volume=volume)
    return subprocess.Popen(
        ["powershell", "-NoProfile", "-Command", ps_script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def speak_windows(text: str, rate: int = 0, volume: int = 100) -> int:
    proc = build_windows_speech_process(text=text, rate=rate, volume=volume)
    _, stderr = proc.communicate()
    if proc.returncode != 0:
        sys.stderr.write((stderr or "").strip() + "\n")
    return proc.returncode


def piper_length_scale_from_rate(rate: int) -> float:
    # Piper uses length scale: smaller is faster, larger is slower.
    scale = 1.0 - (rate * 0.05)
    return max(0.55, min(1.7, scale))


def get_venv_python_path() -> str:
    root_dir = get_runtime_base_dir()
    return os.path.join(root_dir, ".venv", "Scripts", "python.exe")


def is_running_in_project_venv() -> bool:
    venv_python = os.path.abspath(get_venv_python_path())
    current_python = os.path.abspath(sys.executable)
    return os.path.normcase(current_python) == os.path.normcase(venv_python)


def build_piper_env() -> dict:
    env = os.environ.copy()
    # Force UTF-8 for stdin/stdout/stderr in child Python processes.
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def add_venv_site_packages_to_path() -> None:
    if is_frozen_runtime():
        return
    root_dir = get_runtime_base_dir()
    site_packages = os.path.join(root_dir, ".venv", "Lib", "site-packages")
    if os.path.isdir(site_packages) and (site_packages not in sys.path):
        sys.path.insert(0, site_packages)


def get_piper_model_paths(model: str, data_dir: str) -> tuple[str, str]:
    resolved_data_dir = resolve_runtime_path(data_dir)
    model_path = os.path.join(resolved_data_dir, f"{model}.onnx")
    config_path = model_path + ".json"
    return model_path, config_path


def load_cached_piper_voice(model: str, data_dir: str) -> tuple[object, object, str]:
    if not (is_running_in_project_venv() or is_frozen_runtime()):
        return None, None, "In-process Piper requires running with .venv Python."

    model_path, config_path = get_piper_model_paths(model=model, data_dir=data_dir)
    if not os.path.isfile(model_path):
        return None, None, f"Piper model file not found: {model_path}"
    if not os.path.isfile(config_path):
        return None, None, f"Piper config file not found: {config_path}"

    model_key = (os.path.abspath(model_path), os.path.abspath(config_path))
    with _PIPER_CACHE_LOCK:
        if (_PIPER_CACHE["key"] == model_key) and (_PIPER_CACHE["voice"] is not None):
            return _PIPER_CACHE["voice"], _PIPER_CACHE["synthesis_config_cls"], ""

        try:
            add_venv_site_packages_to_path()
            from piper.config import SynthesisConfig  # type: ignore
            from piper.voice import PiperVoice  # type: ignore
        except Exception as exc:
            return None, None, f"Failed to import Piper runtime from .venv: {exc}"

        try:
            voice = PiperVoice.load(
                model_path=model_path,
                config_path=config_path,
                download_dir=data_dir,
            )
        except Exception as exc:
            return None, None, f"Failed to load Piper model '{model}': {exc}"

        _PIPER_CACHE["key"] = model_key
        _PIPER_CACHE["voice"] = voice
        _PIPER_CACHE["synthesis_config_cls"] = SynthesisConfig
        return voice, SynthesisConfig, ""


def piper_synthesize_in_process(
    text: str,
    rate: int,
    model: str,
    data_dir: str,
    output_wav: str,
    stop_event: threading.Event,
) -> tuple[int, str]:
    voice, synthesis_config_cls, load_err = load_cached_piper_voice(model=model, data_dir=data_dir)
    if voice is None:
        return 1, load_err

    syn_config = synthesis_config_cls(length_scale=piper_length_scale_from_rate(rate))

    try:
        with _PIPER_SYNTH_LOCK:
            with wave.open(output_wav, "wb") as wav_file:
                first_chunk = True
                for audio_chunk in voice.synthesize(text, syn_config=syn_config):
                    if stop_event.is_set():
                        return 130, ""

                    if first_chunk:
                        wav_file.setframerate(audio_chunk.sample_rate)
                        wav_file.setsampwidth(audio_chunk.sample_width)
                        wav_file.setnchannels(audio_chunk.sample_channels)
                        first_chunk = False

                    wav_file.writeframes(audio_chunk.audio_int16_bytes)

        if first_chunk:
            return 1, "No audio generated by Piper model for this input."

        return 0, ""
    except Exception as exc:
        return 1, f"Piper synthesis failed: {exc}"


def piper_synthesize_with_subprocess(
    text: str,
    rate: int,
    model: str,
    data_dir: str,
    output_wav: str,
    state: dict,
    state_lock: threading.Lock,
) -> tuple[int, str]:
    # Fallback mode when in-process Piper imports fail.
    data_dir = resolve_runtime_path(data_dir)
    python_exe = get_venv_python_path()
    if not os.path.exists(python_exe):
        return 1, "Piper environment not found. Expected .venv\\Scripts\\python.exe"

    command = [
        python_exe,
        "-m",
        "piper",
        "-m",
        model,
        "--data-dir",
        data_dir,
        "--length-scale",
        f"{piper_length_scale_from_rate(rate):.2f}",
        "-f",
        output_wav,
    ]

    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            env=build_piper_env(),
        )
        with state_lock:
            state["proc"] = proc

        _, stderr = proc.communicate(input=text.encode("utf-8"))
        stderr_text = (stderr or b"").decode("utf-8", errors="replace").strip()
        return proc.returncode, stderr_text
    except Exception as exc:
        return 1, str(exc)


def play_wav_with_stop(output_wav: str, stop_event: threading.Event) -> tuple[int, str]:
    try:
        with wave.open(output_wav, "rb") as wav_file:
            frame_rate = wav_file.getframerate() or 1
            duration_sec = wav_file.getnframes() / float(frame_rate)
    except Exception as exc:
        return 1, f"Failed to read wav file: {exc}"

    try:
        winsound.PlaySound(output_wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
        end_time = time.monotonic() + duration_sec + 0.15

        while time.monotonic() < end_time:
            if stop_event.is_set():
                winsound.PlaySound(None, winsound.SND_PURGE)
                return 130, ""
            time.sleep(0.05)

        winsound.PlaySound(None, winsound.SND_PURGE)
        return 0, ""
    except Exception as exc:
        return 1, f"Failed to play wav file: {exc}"


def speak_piper(
    text: str,
    rate: int,
    model: str,
    data_dir: str,
    state: dict,
    state_lock: threading.Lock,
    stop_event: threading.Event,
) -> tuple[int, str]:
    data_dir = resolve_runtime_path(data_dir)
    if not os.path.isdir(data_dir):
        return 1, f"Piper data directory not found: {data_dir}"

    tmp_fd, tmp_wav = tempfile.mkstemp(prefix="read_aloud_", suffix=".wav")
    os.close(tmp_fd)

    try:
        synth_code, synth_err = piper_synthesize_in_process(
            text=text,
            rate=rate,
            model=model,
            data_dir=data_dir,
            output_wav=tmp_wav,
            stop_event=stop_event,
        )

        if synth_code != 0 and synth_code != 130:
            # Fallback to subprocess synthesis when in-process mode is unavailable.
            synth_code, synth_err = piper_synthesize_with_subprocess(
                text=text,
                rate=rate,
                model=model,
                data_dir=data_dir,
                output_wav=tmp_wav,
                state=state,
                state_lock=state_lock,
            )

        if synth_code != 0:
            return synth_code, synth_err

        if stop_event.is_set():
            return 130, ""

        with state_lock:
            state["proc"] = None

        return play_wav_with_stop(output_wav=tmp_wav, stop_event=stop_event)
    finally:
        winsound.PlaySound(None, winsound.SND_PURGE)
        try:
            if os.path.exists(tmp_wav):
                os.remove(tmp_wav)
        except OSError:
            pass


def build_paragraph_batches(text: str, min_chars: int = 100) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    # Use blank-line-separated blocks as paragraphs to avoid over-fragmentation.
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", normalized) if p.strip()]
    if not paragraphs:
        paragraphs = [normalized]

    batches: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    for para in paragraphs:
        current_parts.append(para)
        current_len += len(para)
        if current_len >= min_chars:
            batches.append("\n\n".join(current_parts))
            current_parts = []
            current_len = 0

    if current_parts:
        leftover = "\n\n".join(current_parts)
        if batches and len(leftover) < min_chars:
            batches[-1] = batches[-1] + "\n\n" + leftover
        else:
            batches.append(leftover)

    return batches


def speak_in_batches(
    text: str,
    rate: int,
    volume: int,
    engine: str,
    piper_model: str,
    piper_data_dir: str,
    state: dict,
    state_lock: threading.Lock,
    stop_event: threading.Event,
    on_batch_start: Optional[Callable[[int, int], None]] = None,
) -> tuple[int, str]:
    batches = build_paragraph_batches(text, min_chars=100)
    if not batches:
        return 1, "No text provided."

    total = len(batches)
    for idx, batch_text in enumerate(batches, start=1):
        if stop_event.is_set():
            return 130, ""

        if on_batch_start is not None:
            on_batch_start(idx, total)

        if engine == ENGINE_PIPER:
            code, err = speak_piper(
                text=batch_text,
                rate=rate,
                model=piper_model,
                data_dir=piper_data_dir,
                state=state,
                state_lock=state_lock,
                stop_event=stop_event,
            )
        else:
            proc = build_windows_speech_process(text=batch_text, rate=rate, volume=volume)
            with state_lock:
                state["proc"] = proc
            _, stderr = proc.communicate()
            err = (stderr or "").strip()
            if stop_event.is_set():
                code = 130
            else:
                code = proc.returncode

        with state_lock:
            state["proc"] = None

        if code != 0:
            return code, err

    return 0, ""


def speak(
    text: str,
    rate: int = 0,
    volume: int = 100,
    engine: str = ENGINE_WINDOWS,
    piper_model: str = DEFAULT_PIPER_MODEL,
    piper_data_dir: str = DEFAULT_PIPER_DATA_DIR,
) -> int:
    state = {"proc": None}
    state_lock = threading.Lock()
    stop_event = threading.Event()
    code, err = speak_in_batches(
        text=text,
        rate=rate,
        volume=volume,
        engine=engine,
        piper_model=piper_model,
        piper_data_dir=piper_data_dir,
        state=state,
        state_lock=state_lock,
        stop_event=stop_event,
    )
    if code != 0 and code != 130 and err:
        sys.stderr.write(err + "\n")
    return 0 if code == 130 else code


def run_gui() -> None:
    root = tk.Tk()
    root.title("Read Aloud")
    root.geometry("980x620")
    root.minsize(780, 500)
    root.configure(bg="#e9edf2")
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)

    status_var = tk.StringVar(value="Ready. Paste text and click Read.")
    rate_var = tk.IntVar(value=0)
    volume_var = tk.IntVar(value=100)

    engine_labels = {
        ENGINE_PIPER: "Local Piper",
        ENGINE_WINDOWS: "Windows Built-in",
    }
    label_to_engine = {value: key for key, value in engine_labels.items()}

    default_model_path, _ = get_piper_model_paths(DEFAULT_PIPER_MODEL, DEFAULT_PIPER_DATA_DIR)
    piper_default = os.path.isfile(default_model_path)
    default_engine = ENGINE_PIPER if piper_default else ENGINE_WINDOWS
    engine_label_var = tk.StringVar(value=engine_labels[default_engine])
    piper_model_var = tk.StringVar(value=DEFAULT_PIPER_MODEL)
    piper_data_dir_var = tk.StringVar(value=DEFAULT_PIPER_DATA_DIR)

    state = {"proc": None, "stopping": False, "stop_event": None}
    state_lock = threading.Lock()

    main = tk.Frame(root, bg="#e9edf2")
    main.grid(row=0, column=0, sticky="nsew", padx=18, pady=18)
    main.columnconfigure(0, weight=4)
    main.columnconfigure(1, weight=1, minsize=280)
    main.rowconfigure(0, weight=1)

    editor_card = tk.Frame(
        main,
        bg="#ffffff",
        bd=1,
        relief="solid",
        highlightthickness=0,
    )
    editor_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
    editor_card.columnconfigure(0, weight=1)
    editor_card.rowconfigure(2, weight=1)

    tk.Label(
        editor_card,
        text="Read Aloud",
        font=("Segoe UI Semibold", 15),
        fg="#1f2937",
        bg="#ffffff",
    ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 2))

    tk.Label(
        editor_card,
        text="Paste any text below, then press Read.",
        font=("Segoe UI", 10),
        fg="#4b5563",
        bg="#ffffff",
    ).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 10))

    text_frame = tk.Frame(editor_card, bg="#ffffff")
    text_frame.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 10))
    text_frame.columnconfigure(0, weight=1)
    text_frame.rowconfigure(0, weight=1)

    text_box = tk.Text(
        text_frame,
        wrap="word",
        font=("Segoe UI", 11),
        fg="#111827",
        bg="#fbfdff",
        relief="flat",
        padx=12,
        pady=12,
        insertbackground="#111827",
        highlightthickness=1,
        highlightbackground="#d1d5db",
        highlightcolor="#2563eb",
    )
    text_box.grid(row=0, column=0, sticky="nsew")

    text_scroll = tk.Scrollbar(text_frame, command=text_box.yview)
    text_scroll.grid(row=0, column=1, sticky="ns")
    text_box.configure(yscrollcommand=text_scroll.set)

    status_label = tk.Label(
        editor_card,
        textvariable=status_var,
        anchor="w",
        font=("Segoe UI", 10),
        fg="#374151",
        bg="#f8fafc",
        padx=10,
        pady=8,
    )
    status_label.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 14))

    control_card = tk.Frame(
        main,
        bg="#ffffff",
        bd=1,
        relief="solid",
        highlightthickness=0,
    )
    control_card.grid(row=0, column=1, sticky="nsew")
    control_card.columnconfigure(0, weight=1)

    tk.Label(
        control_card,
        text="Controls",
        font=("Segoe UI Semibold", 13),
        fg="#1f2937",
        bg="#ffffff",
    ).grid(row=0, column=0, sticky="w", padx=14, pady=(14, 10))

    tk.Label(
        control_card,
        text="Engine",
        font=("Segoe UI", 10),
        fg="#374151",
        bg="#ffffff",
    ).grid(row=1, column=0, sticky="w", padx=14)

    engine_menu = tk.OptionMenu(
        control_card,
        engine_label_var,
        engine_labels[ENGINE_PIPER],
        engine_labels[ENGINE_WINDOWS],
    )
    engine_menu.config(font=("Segoe UI", 10), bg="#f3f4f6", relief="flat", highlightthickness=0)
    engine_menu["menu"].config(font=("Segoe UI", 10))
    engine_menu.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))

    piper_model_label = tk.Label(
        control_card,
        text="Piper model",
        font=("Segoe UI", 10),
        fg="#374151",
        bg="#ffffff",
    )
    piper_model_label.grid(row=3, column=0, sticky="w", padx=14)

    piper_model_entry = tk.Entry(
        control_card,
        textvariable=piper_model_var,
        font=("Segoe UI", 10),
        relief="solid",
        bd=1,
    )
    piper_model_entry.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 8))

    piper_dir_label = tk.Label(
        control_card,
        text="Piper data dir",
        font=("Segoe UI", 10),
        fg="#374151",
        bg="#ffffff",
    )
    piper_dir_label.grid(row=5, column=0, sticky="w", padx=14)

    piper_dir_entry = tk.Entry(
        control_card,
        textvariable=piper_data_dir_var,
        font=("Segoe UI", 10),
        relief="solid",
        bd=1,
    )
    piper_dir_entry.grid(row=6, column=0, sticky="ew", padx=14, pady=(0, 12))

    tk.Label(
        control_card,
        text="Rate",
        font=("Segoe UI", 10),
        fg="#374151",
        bg="#ffffff",
    ).grid(row=7, column=0, sticky="w", padx=14)

    rate_scale = tk.Scale(
        control_card,
        from_=-10,
        to=10,
        orient="horizontal",
        variable=rate_var,
        bg="#ffffff",
        fg="#111827",
        highlightthickness=0,
        length=220,
    )
    rate_scale.grid(row=8, column=0, sticky="ew", padx=14, pady=(0, 8))

    tk.Label(
        control_card,
        text="Volume (Windows engine)",
        font=("Segoe UI", 10),
        fg="#374151",
        bg="#ffffff",
    ).grid(row=9, column=0, sticky="w", padx=14)

    volume_scale = tk.Scale(
        control_card,
        from_=0,
        to=100,
        orient="horizontal",
        variable=volume_var,
        bg="#ffffff",
        fg="#111827",
        highlightthickness=0,
        length=220,
    )
    volume_scale.grid(row=10, column=0, sticky="ew", padx=14, pady=(0, 14))

    read_btn = tk.Button(
        control_card,
        text="Read",
        font=("Segoe UI Semibold", 10),
        fg="#ffffff",
        bg="#2563eb",
        activebackground="#1d4ed8",
        activeforeground="#ffffff",
        relief="flat",
        pady=8,
        cursor="hand2",
    )
    read_btn.grid(row=11, column=0, sticky="ew", padx=14, pady=(0, 8))

    stop_btn = tk.Button(
        control_card,
        text="Stop",
        font=("Segoe UI Semibold", 10),
        fg="#ffffff",
        bg="#dc2626",
        activebackground="#b91c1c",
        activeforeground="#ffffff",
        relief="flat",
        pady=8,
        cursor="hand2",
    )
    stop_btn.grid(row=12, column=0, sticky="ew", padx=14, pady=(0, 8))

    clear_btn = tk.Button(
        control_card,
        text="Clear",
        font=("Segoe UI", 10),
        fg="#1f2937",
        bg="#e5e7eb",
        activebackground="#d1d5db",
        activeforeground="#111827",
        relief="flat",
        pady=8,
        cursor="hand2",
    )
    clear_btn.grid(row=13, column=0, sticky="ew", padx=14, pady=(0, 14))

    def selected_engine() -> str:
        return label_to_engine.get(engine_label_var.get(), ENGINE_WINDOWS)

    def update_engine_specific_controls(*_args: object) -> None:
        is_piper = selected_engine() == ENGINE_PIPER
        piper_state = "normal" if is_piper else "disabled"
        volume_state = "disabled" if is_piper else "normal"

        piper_model_entry.config(state=piper_state)
        piper_dir_entry.config(state=piper_state)
        volume_scale.config(state=volume_state)

    def set_action_state(is_reading: bool) -> None:
        if is_reading:
            read_btn.config(state="disabled", bg="#93c5fd")
            stop_btn.config(state="normal", bg="#dc2626")
            return
        read_btn.config(state="normal", bg="#2563eb")
        stop_btn.config(state="disabled", bg="#fca5a5")

    def run_speech_in_thread(
        text: str,
        rate: int,
        volume: int,
        engine: str,
        piper_model: str,
        piper_data_dir: str,
    ) -> None:
        try:
            with state_lock:
                stop_event = state.get("stop_event")
            if not isinstance(stop_event, threading.Event):
                stop_event = threading.Event()

            def on_batch_start(idx: int, total: int) -> None:
                root.after(0, lambda: status_var.set(f"Reading {idx}/{total}..."))

            returncode, stderr = speak_in_batches(
                text=text,
                rate=rate,
                volume=volume,
                engine=engine,
                piper_model=piper_model,
                piper_data_dir=piper_data_dir,
                state=state,
                state_lock=state_lock,
                stop_event=stop_event,
                on_batch_start=on_batch_start,
            )

            with state_lock:
                was_stopping = state["stopping"]
                state["stopping"] = False
                state["proc"] = None
                state["stop_event"] = None

            def on_done() -> None:
                set_action_state(is_reading=False)
                if was_stopping or returncode == 130:
                    status_var.set("Stopped.")
                    return
                if returncode == 0:
                    status_var.set("Done.")
                    return
                status_var.set("Read failed.")
                err_text = (stderr or "").strip()
                if err_text:
                    messagebox.showerror("Read failed", err_text)

            root.after(0, on_done)
        except Exception as exc:  # pragma: no cover
            with state_lock:
                state["stopping"] = False
                state["proc"] = None
                state["stop_event"] = None

            def on_error() -> None:
                set_action_state(is_reading=False)
                status_var.set("Read failed.")
                messagebox.showerror("Read failed", str(exc))

            root.after(0, on_error)

    def on_read() -> None:
        text = text_box.get("1.0", "end-1c").strip()
        if not text:
            messagebox.showwarning("No text", "Please paste or enter some text first.")
            return

        with state_lock:
            running = state["proc"] is not None or state["stop_event"] is not None
        if running:
            return

        engine = selected_engine()
        piper_model = piper_model_var.get().strip()
        piper_data_dir = piper_data_dir_var.get().strip()

        if engine == ENGINE_PIPER:
            if not piper_model:
                messagebox.showwarning("Piper model", "Please enter a Piper model name.")
                return
            if not piper_data_dir:
                messagebox.showwarning("Piper data dir", "Please enter a Piper data directory.")
                return

        with state_lock:
            state["stopping"] = False
            state["stop_event"] = threading.Event()

        set_action_state(is_reading=True)
        status_var.set("Reading...")
        worker = threading.Thread(
            target=run_speech_in_thread,
            args=(
                text,
                rate_var.get(),
                volume_var.get(),
                engine,
                piper_model,
                piper_data_dir,
            ),
            daemon=True,
        )
        worker.start()

    def on_stop() -> None:
        with state_lock:
            proc = state.get("proc")
            stop_event = state.get("stop_event")
            state["stopping"] = True

        if isinstance(stop_event, threading.Event):
            stop_event.set()

        winsound.PlaySound(None, winsound.SND_PURGE)

        if proc is None:
            status_var.set("Stopped.")
            return

        status_var.set("Stopping...")
        try:
            proc.terminate()
        except Exception:
            pass

    def on_clear() -> None:
        text_box.delete("1.0", "end")
        status_var.set("Ready. Paste text and click Read.")

    def on_close() -> None:
        on_stop()
        root.destroy()

    engine_label_var.trace_add("write", update_engine_specific_controls)

    read_btn.config(command=on_read)
    stop_btn.config(command=on_stop)
    clear_btn.config(command=on_clear)
    set_action_state(is_reading=False)
    update_engine_specific_controls()

    if default_engine == ENGINE_PIPER:
        status_var.set("Ready. Local Piper is selected.")

    root.bind("<Control-Return>", lambda _event: on_read())
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read text aloud on Windows with built-in or local Piper speech synthesis."
    )
    parser.add_argument("text", nargs="*", help="Text to read aloud")
    parser.add_argument(
        "--rate",
        type=int,
        default=0,
        help="Speech speed from -10 (slow) to 10 (fast). Default: 0",
    )
    parser.add_argument(
        "--volume",
        type=int,
        default=100,
        help="Volume from 0 to 100 (Windows engine). Default: 100",
    )
    parser.add_argument(
        "--engine",
        choices=[ENGINE_WINDOWS, ENGINE_PIPER],
        default=ENGINE_WINDOWS,
        help="Speech engine for CLI mode.",
    )
    parser.add_argument(
        "--piper-model",
        default=DEFAULT_PIPER_MODEL,
        help=f"Piper model name. Default: {DEFAULT_PIPER_MODEL}",
    )
    parser.add_argument(
        "--piper-data-dir",
        default=DEFAULT_PIPER_DATA_DIR,
        help=f"Piper data directory. Default: {DEFAULT_PIPER_DATA_DIR}",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Open a desktop UI to paste text and click Read.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Force terminal mode when no text argument is provided.",
    )

    args = parser.parse_args()

    if args.rate < -10 or args.rate > 10:
        parser.error("--rate must be between -10 and 10")
    if args.volume < 0 or args.volume > 100:
        parser.error("--volume must be between 0 and 100")
    if args.gui and args.cli:
        parser.error("Use only one of --gui or --cli")

    if args.gui or (not args.text and not args.cli):
        run_gui()
        return 0

    text = " ".join(args.text).strip()
    if not text:
        text = input("Enter text to read aloud: ").strip()

    if not text:
        print("No text provided.")
        return 1

    return speak(
        text,
        rate=args.rate,
        volume=args.volume,
        engine=args.engine,
        piper_model=args.piper_model,
        piper_data_dir=args.piper_data_dir,
    )


if __name__ == "__main__":
    raise SystemExit(main())
