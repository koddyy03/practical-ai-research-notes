"""投稿前の動画ゲート。ffprobe で実寸を見て、縦型以外は落とす。

横動画を投稿しないことが要件なので、回転メタデータ (rotate=90 等) を
考慮した「表示上の」幅・高さで判定する。コンテナ上は 1920x1080 でも
rotate=-90 が付いていれば実際には縦なので、そこを取り違えない。

使い方 (CLI):
    python3 -m tiktok_autopost.video_check /path/to/video.mp4
終了コード 0 = 投稿可、1 = 却下 (理由を stdout の JSON に入れる)。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

CONFIG_PATH = Path(__file__).parent / "config" / "post_rules.json"


class VideoCheckError(Exception):
    """ffprobe が読めない等、判定自体ができない場合。"""


@dataclass
class VideoFacts:
    width: int
    height: int
    duration_sec: float
    fps: float
    size_bytes: int
    codec: str
    rotation: int
    # 音声。ffprobe/ffmpeg が無い環境では測れないので None を許す。
    audio_codec: str | None = None
    audio_max_dbfs: float | None = None
    audio_mean_dbfs: float | None = None
    # 人の声が入っているかの指標(0-100)。会話あり 37〜55 / テロップのみ 23 が実測値。
    speech_ratio: float | None = None

    @property
    def has_audio_track(self) -> bool:
        return bool(self.audio_codec)

    @property
    def is_portrait(self) -> bool:
        return self.height > self.width

    def as_dict(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "orientation": "portrait" if self.is_portrait else ("square" if self.width == self.height else "landscape"),
            "duration_sec": round(self.duration_sec, 2),
            "fps": round(self.fps, 2),
            "size_bytes": self.size_bytes,
            "codec": self.codec,
            "rotation": self.rotation,
            "audio_codec": self.audio_codec,
            "audio_max_dbfs": self.audio_max_dbfs,
            "audio_mean_dbfs": self.audio_mean_dbfs,
            "speech_ratio": self.speech_ratio,
        }


@dataclass
class CheckResult:
    ok: bool
    facts: VideoFacts
    rejections: list[str] = field(default_factory=list)
    # 投稿は止めないが航大に伝えるべきこと (無音など)。
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "rejections": self.rejections,
            "warnings": self.warnings,
            "facts": self.facts.as_dict(),
        }


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _ffprobe(path: Path) -> dict:
    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_streams", "-show_format",
        str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        # ffmpeg 一式が入っていない実行環境がある。そこでゲートごと落ちると
        # 「横動画を投稿しない」という必須要件が効かなくなるので、
        # 標準ライブラリだけの MP4 パーサで同じ事実を取りにいく。
        return _fallback_probe(path)
    except subprocess.TimeoutExpired as exc:
        raise VideoCheckError("ffprobe がタイムアウトした") from exc
    if out.returncode != 0:
        raise VideoCheckError(f"ffprobe 失敗: {out.stderr.strip()[:400]}")
    return json.loads(out.stdout)


def _fallback_probe(path: Path) -> dict:
    from . import mp4_probe

    try:
        return mp4_probe.probe_mp4(path)
    except Exception as exc:  # noqa: BLE001 - 判定不能として一本化する
        raise VideoCheckError(
            f"ffprobe が無く、MP4 として読むこともできない: {exc}"
        ) from exc


def _parse_rotation(stream: dict) -> int:
    """side_data_list か tags.rotate から回転角を取る。見つからなければ 0。"""
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            try:
                return int(round(float(side["rotation"])))
            except (TypeError, ValueError):
                continue
    raw = (stream.get("tags") or {}).get("rotate")
    if raw is not None:
        try:
            return int(round(float(raw)))
        except (TypeError, ValueError):
            pass
    return 0


def _parse_fps(stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = stream.get(key)
        if not raw or raw in ("0/0", "0"):
            continue
        try:
            value = float(Fraction(raw))
        except (ValueError, ZeroDivisionError):
            continue
        if value > 0:
            return value
    return 0.0


def _measure_loudness(path: Path) -> tuple[float | None, float | None]:
    """ffmpeg -af volumedetect で max/mean dBFS を測る。

    音声トラックは有るのに中身が実質無音、という素材が実際に混ざる
    (編集アプリが元音声をミュートして書き出すと -60dB 付近の空トラックになる)。
    ffmpeg が無い環境では測れないので (None, None) を返し、警告は出さない。
    """
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path),
             "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, timeout=300,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None, None
    peak = mean = None
    for line in out.stderr.splitlines():
        if "max_volume:" in line:
            peak = _parse_db(line)
        elif "mean_volume:" in line:
            mean = _parse_db(line)
    return peak, mean


def _parse_db(line: str) -> float | None:
    try:
        return float(line.rsplit(":", 1)[1].strip().removesuffix("dB").strip())
    except (IndexError, ValueError):
        return None


def _measure_speech_ratio(path: Path) -> float | None:
    """「人の声が入っているか」の指標を返す(0-100)。測れなければ None。

    声は 300-3400Hz の包絡が 2-8Hz(音節のリズム)で強く揺れる。環境音は揺れない。
    **1秒窓ごとに測って中央値を返す。** 動画全体で1回だけ変調スペクトルを取ると、
    尺が長いほど全体の音量のゆっくりした変動が 0.5-2Hz に乗って 2-8Hz の割合を薄め、
    **声が入っているのに低く出る**(2026-12-05に filter.mp4 で実際に起きた。全体=30.6 で
    閾値割れしたが、1秒ごとでは全14区間が 31〜73% で声は全編に入っていた)。
    窓ごとに測れば尺に依存しない。

    **この値だけで「声なし」を自動判定してはいけない。** 実測(2026-12-05、投稿済み8本):
        テロップのみ rein 41.6
        会話あり     filter 45.3 / dolphin 55.7 / ucla 56.9 / statue 61.3
                     dtsm 63.5 / nov3 65.4 / kpop 67.7
    テロップのみと会話ありの差が 3.7 しかなく、間に線を引くと必ずどちらかを誤判定する。
    全体で1回測る旧実装(尺依存)でも、1秒窓の中央値を取るこの実装でも分離できなかった。
    **BGMを付けるかはフレームを見て決める**(静止したテロップ1枚か、発話に合わせて
    1語ずつ出る字幕か)。この値は参考情報として facts に載せるだけ。

    **numpy が無い環境では None を返し、警告を出さない。**
    ffmpeg の astats だけで同じ指標を作る純Python版も試したが分離できなかった
    (2026-12-04)。その方式を再検討しないこと。
    """
    try:
        import numpy as np
    except ImportError:
        return None
    try:
        out = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path),
             "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
            capture_output=True, timeout=300,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    x = np.frombuffer(out.stdout, dtype=np.float32)
    sr, win, hop = 16000, 512, 160          # 32ms 窓 / 10ms ホップ
    if len(x) < sr * 2:                      # 2秒未満は判定しない
        return None
    freqs = np.fft.rfftfreq(win, 1 / sr)
    band = (freqs >= 300) & (freqs <= 3400)
    hann = np.hanning(win)

    def window_ratio(seg) -> float | None:
        n = (len(seg) - win) // hop
        if n < 50:
            return None
        env = np.empty(n)
        for i in range(n):
            spec = np.abs(np.fft.rfft(seg[i * hop:i * hop + win] * hann))
            env[i] = np.sqrt((spec[band] ** 2).sum())
        mean = env.mean()
        if mean <= 0:
            return None
        env = env / mean - 1.0
        power = np.abs(np.fft.rfft(env * np.hanning(n))) ** 2
        mod = np.fft.rfftfreq(n, hop / sr)
        total = power[(mod >= 0.5) & (mod <= 20)].sum()
        if total <= 0:
            return None
        return float(100.0 * power[(mod >= 2) & (mod <= 8)].sum() / total)

    ratios = []
    for s in range(0, len(x) - sr + 1, sr):   # 1秒ごと、重なり無し
        r = window_ratio(x[s:s + sr])
        if r is not None:
            ratios.append(r)
    if not ratios:
        return None
    return float(np.median(ratios))


def probe(path: Path) -> VideoFacts:
    data = _ffprobe(path)
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    if not streams:
        raise VideoCheckError("映像ストリームが無い")
    stream = streams[0]

    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    if width <= 0 or height <= 0:
        raise VideoCheckError("解像度が読めない")

    rotation = _parse_rotation(stream)
    # 90/270 度回転は表示上 縦横が入れ替わる
    if abs(rotation) % 180 == 90:
        width, height = height, width

    fmt = data.get("format") or {}
    duration = 0.0
    for raw in (stream.get("duration"), fmt.get("duration")):
        try:
            duration = float(raw)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            break

    try:
        size_bytes = int(fmt.get("size") or 0)
    except (TypeError, ValueError):
        size_bytes = 0
    if size_bytes <= 0:
        size_bytes = path.stat().st_size

    audio = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None
    )
    audio_codec = str(audio.get("codec_name") or "unknown") if audio else None
    peak_db = mean_db = speech = None
    if audio is not None:
        peak_db, mean_db = _measure_loudness(path)
        speech = _measure_speech_ratio(path)

    return VideoFacts(
        width=width,
        height=height,
        duration_sec=duration,
        fps=_parse_fps(stream),
        size_bytes=size_bytes,
        codec=str(stream.get("codec_name") or "unknown"),
        rotation=rotation,
        audio_codec=audio_codec,
        audio_max_dbfs=peak_db,
        audio_mean_dbfs=mean_db,
        speech_ratio=speech,
    )


def check(path: Path, config: dict | None = None) -> CheckResult:
    config = config or load_config()
    facts = probe(path)
    bad: list[str] = []

    if config.get("require_portrait", True) and not facts.is_portrait:
        bad.append(
            f"縦型ではない ({facts.width}x{facts.height}, "
            f"{facts.as_dict()['orientation']})"
        )

    min_side = int(config.get("min_side_px", 360))
    if min(facts.width, facts.height) < min_side:
        bad.append(f"短辺が {min_side}px 未満 ({facts.width}x{facts.height})")

    # TikTok は縦横とも 4096px までしか受け付けない。8K 素材がそのまま
    # 上がってくることがあるので、長辺にも上限を敷く。
    max_side = int(config.get("max_side_px", 4096))
    if max(facts.width, facts.height) > max_side:
        bad.append(f"長辺が {max_side}px 超過 ({facts.width}x{facts.height})")

    lo = float(config.get("min_duration_sec", 3))
    hi = float(config.get("max_duration_sec", 600))
    if facts.duration_sec <= 0:
        bad.append("尺が読めない")
    elif not (lo <= facts.duration_sec <= hi):
        bad.append(f"尺が {lo}-{hi}秒 の範囲外 ({facts.duration_sec:.1f}秒)")

    fps_lo = float(config.get("min_fps", 23))
    fps_hi = float(config.get("max_fps", 60))
    if facts.fps <= 0:
        bad.append("fps が読めない")
    elif not (fps_lo - 0.5 <= facts.fps <= fps_hi + 0.5):
        bad.append(f"fps が {fps_lo}-{fps_hi} の範囲外 ({facts.fps:.2f})")

    max_bytes = int(config.get("max_file_bytes", 1073741824))
    if facts.size_bytes > max_bytes:
        bad.append(
            f"ファイルサイズが上限超過 ({facts.size_bytes} > {max_bytes} bytes)"
        )

    warn: list[str] = []
    if config.get("warn_silent_audio", True):
        peak_floor = float(config.get("silent_audio_max_dbfs", -30.0))
        mean_floor = float(config.get("silent_audio_mean_dbfs", -45.0))
        peak, mean = facts.audio_max_dbfs, facts.audio_mean_dbfs
        if not facts.has_audio_track:
            warn.append("音声トラックが無い (TikTokでは完全な無音投稿になる)")
        elif (peak is not None and peak < peak_floor) or (
            mean is not None and mean < mean_floor
        ):
            warn.append(
                "音声が小さすぎて実質無音 "
                f"(ピーク {peak:.1f}dBFS / 平均 {mean:.1f}dBFS。"
                f"目安はピーク {peak_floor:.0f} 平均 {mean_floor:.0f} 以上)。"
                "書き出し時に元音声がミュートされている可能性が高い"
            )
    return CheckResult(ok=not bad, facts=facts, rejections=bad, warnings=warn)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="投稿前の動画ゲート (縦型/尺/fps/サイズ)")
    parser.add_argument("path", type=Path)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args(argv)

    try:
        result = check(args.path, load_config(args.config))
    except VideoCheckError as exc:
        print(json.dumps({"ok": False, "rejections": [str(exc)]}, ensure_ascii=False, indent=2))
        return 1

    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
