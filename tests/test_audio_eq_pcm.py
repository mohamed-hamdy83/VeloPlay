"""Real PCM audio-output tests for VeloPlay's @velo_eq equalizer (stdlib only, no numpy)."""

from __future__ import annotations

import math
import struct
import subprocess
import wave
from pathlib import Path

from src.config import find_media_tool, register_bin_directory
from src.database.db import LibraryDatabase
from src.player.adjustments import (
    EQ_FILTER_LABEL,
    EQ_PRESET_NAMES,
    AudioEqualizer,
    load_audio_equalizer,
    save_audio_equalizer,
)

register_bin_directory()

TEST_FREQS = (60, 1000, 8000)


def _generate_multitone_wav(out_path: Path, duration_sec: float = 2.0, sample_rate: int = 48000) -> None:
    ffmpeg = find_media_tool("ffmpeg.exe")
    assert ffmpeg is not None, "ffmpeg.exe not found in bin/ or PATH"
    expr = (
        "0.22*sin(2*PI*60*t)"
        "+0.22*sin(2*PI*1000*t)"
        "+0.22*sin(2*PI*8000*t)"
    )
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={expr}:s={sample_rate}:d={duration_sec}",
            "-c:a",
            "pcm_s16le",
            "-ac",
            "2",
            str(out_path),
        ],
        check=True,
    )


def _goertzel_band_db(wav_path: Path, freqs: tuple[int, ...] = TEST_FREQS) -> tuple[dict[int, float], float]:
    """Compute exact target-frequency magnitudes (dBFS) and peak amplitude via Goertzel DFT."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    assert sw == 2, f"Expected 16-bit PCM WAV, got {sw * 8}-bit"
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    peak = max(abs(s) for s in samples) / 32768.0 if samples else 0.0
    mono = [sum(samples[i : i + nch]) / (nch * 32768.0) for i in range(0, len(samples), nch)]

    # Skip filter startup/tail transients so steady-state biquad response is measured cleanly.
    start = int(0.25 * sr)
    end = max(start + 1000, len(mono) - int(0.15 * sr))
    seg = mono[start:end]
    n = len(seg)
    results: dict[int, float] = {}
    for freq in freqs:
        k = round(freq * n / sr)
        omega = 2.0 * math.pi * k / n
        coeff = 2.0 * math.cos(omega)
        s1 = 0.0
        s2 = 0.0
        for sample in seg:
            s0 = sample + coeff * s1 - s2
            s2 = s1
            s1 = s0
        power = max(0.0, s1 * s1 + s2 * s2 - coeff * s1 * s2)
        mag = math.sqrt(power) / (n / 2.0)
        results[freq] = 20.0 * math.log10(max(mag, 1e-12))
    return results, peak


def _render_through_libmpv(
    src_wav: Path,
    out_wav: Path,
    eq: AudioEqualizer,
    *,
    with_velo_norm: bool = False,
) -> tuple[list[dict], list[str]]:
    import mpv  # noqa: PLC0415

    logs: list[str] = []

    def _log_handler(level: str, component: str, message: str) -> None:
        if level in ("fatal", "error", "warn"):
            text = message.strip()
            if text:
                logs.append(f"[{level}/{component}] {text}")

    player = mpv.MPV(
        vo="null",
        ao="pcm",
        ao_pcm_file=str(out_wav),
        ao_pcm_waveheader="yes",
        audio_format="s16",
        log_handler=_log_handler,
        loglevel="warn",
    )
    try:
        if with_velo_norm:
            player.command("af", "add", "@velo_norm:lavfi=[anull]")
        entry = eq.build_af_entry()
        if entry is not None:
            player.command("af", "pre", entry)
        af_snapshot = list(player.af or [])
        player.play(str(src_wav))
        player.wait_for_playback()
        return af_snapshot, list(logs)
    finally:
        player.terminate()


def test_real_libmpv_eq_pcm_frequency_response_and_coexistence(tmp_path: Path) -> None:
    """Verify @velo_eq alters real libmpv PCM output with zero warnings, headroom, and @velo_norm safety."""
    assert EQ_FILTER_LABEL == "velo_eq"
    src_wav = tmp_path / "multitone_src.wav"
    _generate_multitone_wav(src_wav, duration_sec=2.0, sample_rate=48000)

    # Render Flat baseline
    flat_wav = tmp_path / "out_flat.wav"
    flat_af, flat_logs = _render_through_libmpv(src_wav, flat_wav, AudioEqualizer.from_preset("Flat"))
    assert flat_af == []
    assert flat_logs == [], f"Unexpected libmpv logs for Flat: {flat_logs}"
    flat_db, flat_peak = _goertzel_band_db(flat_wav)
    assert 0.3 < flat_peak < 0.8

    # Bass Boost (also verifying @velo_norm coexistence and ordering)
    bass_wav = tmp_path / "out_bass.wav"
    bass_eq = AudioEqualizer.from_preset("Bass Boost")
    bass_af, bass_logs = _render_through_libmpv(src_wav, bass_wav, bass_eq, with_velo_norm=True)
    bass_labels = [item.get("label") for item in bass_af if isinstance(item, dict)]
    assert bass_labels == ["velo_eq", "velo_norm"]
    assert bass_logs == [], f"Unexpected libmpv logs for Bass Boost: {bass_logs}"
    bass_db, bass_peak = _goertzel_band_db(bass_wav)
    assert bass_peak < 0.98, f"Bass Boost clipped PCM output: peak={bass_peak:.3f}"
    assert bass_db[60] - flat_db[60] >= 6.0, f"60 Hz did not boost enough: {bass_db[60] - flat_db[60]:.2f} dB"
    assert (bass_db[60] - bass_db[1000]) >= 10.0, f"Bass vs mid tilt too weak: {bass_db}"

    # Vocal/Dialogue: cuts 60 Hz rumble and boosts 1 kHz midrange
    vocal_wav = tmp_path / "out_vocal.wav"
    vocal_eq = AudioEqualizer.from_preset("Vocal/Dialogue")
    vocal_af, vocal_logs = _render_through_libmpv(src_wav, vocal_wav, vocal_eq)
    assert [item.get("label") for item in vocal_af] == ["velo_eq"]
    assert vocal_logs == [], f"Unexpected libmpv logs for Vocal/Dialogue: {vocal_logs}"
    vocal_db, vocal_peak = _goertzel_band_db(vocal_wav)
    assert vocal_peak < 0.98
    assert vocal_db[60] - flat_db[60] <= -10.0, f"60 Hz not cut enough: {vocal_db[60] - flat_db[60]:.2f} dB"
    assert vocal_db[1000] - flat_db[1000] >= 4.0, f"1 kHz not boosted enough: {vocal_db[1000] - flat_db[1000]:.2f} dB"

    # Treble Boost: boosts 8 kHz significantly while dipping 60 Hz
    treble_wav = tmp_path / "out_treble.wav"
    treble_eq = AudioEqualizer.from_preset("Treble Boost")
    _treble_af, treble_logs = _render_through_libmpv(src_wav, treble_wav, treble_eq)
    assert treble_logs == [], f"Unexpected libmpv logs for Treble Boost: {treble_logs}"
    treble_db, treble_peak = _goertzel_band_db(treble_wav)
    assert treble_peak < 0.98
    assert treble_db[8000] - flat_db[8000] >= 7.0, f"8 kHz not boosted enough: {treble_db[8000] - flat_db[8000]:.2f} dB"
    assert treble_db[60] - flat_db[60] <= -4.0

    # Custom single-band +12 dB boost at 62 Hz (index 1)
    custom_wav = tmp_path / "out_custom_62hz.wav"
    custom_eq = AudioEqualizer().with_band(1, 12)
    assert custom_eq.preamp_db < 0.0
    _custom_af, custom_logs = _render_through_libmpv(src_wav, custom_wav, custom_eq)
    assert custom_logs == [], f"Unexpected libmpv logs for Custom +12 dB: {custom_logs}"
    custom_db, custom_peak = _goertzel_band_db(custom_wav)
    assert custom_peak < 0.98
    assert custom_db[60] - flat_db[60] >= 6.0
    assert (custom_db[60] - custom_db[1000]) >= 10.5

    # Disabled EQ bypasses audio completely (matches Flat within 0.05 dB)
    bypass_wav = tmp_path / "out_bypass.wav"
    bypass_eq = bass_eq.with_enabled(False)
    assert bypass_eq.build_af_entry() is None
    bypass_af, bypass_logs = _render_through_libmpv(src_wav, bypass_wav, bypass_eq, with_velo_norm=True)
    assert [item.get("label") for item in bypass_af] == ["velo_norm"]
    assert bypass_logs == []
    bypass_db, _ = _goertzel_band_db(bypass_wav)
    for freq in TEST_FREQS:
        assert abs(bypass_db[freq] - flat_db[freq]) <= 0.05


def test_eq_presets_aliases_and_enabled_persistence(tmp_path: Path) -> None:
    """Ensure all 7 presets are distinct and legacy aliases / enabled state persist cleanly."""
    assert set(EQ_PRESET_NAMES) == {
        "Flat",
        "Bass Boost",
        "Vocal/Dialogue",
        "Cinema",
        "Rock",
        "Pop",
        "Treble Boost",
    }
    curves = {AudioEqualizer.from_preset(name).gains for name in EQ_PRESET_NAMES}
    assert len(curves) == len(EQ_PRESET_NAMES)

    # Legacy preset name aliases still resolve
    assert AudioEqualizer.from_dict({"preset": "Movie"}).preset_name == "Cinema"
    assert AudioEqualizer.from_dict({"preset": "Voice Clarity"}).preset_name == "Vocal/Dialogue"

    # Enabled state persists across SQLite save/load
    db = LibraryDatabase(db_path=tmp_path / "eq_state.db")
    try:
        eq = AudioEqualizer.from_preset("Rock").with_enabled(False)
        save_audio_equalizer(db, eq)
        loaded = load_audio_equalizer(db)
        assert loaded == eq
        assert loaded.enabled is False
        assert loaded.is_active is False
        assert loaded.build_af_entry() is None
        assert "mx_eq" not in (eq.with_enabled(True).build_af_entry() or "")
        assert (eq.with_enabled(True).build_af_entry() or "").startswith("@velo_eq:lavfi=[")
    finally:
        db.close()
