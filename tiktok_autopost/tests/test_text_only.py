"""声が入っていない(テロップだけで見せる)動画の検出。pytest / ffprobe 不要。

航大の指示(2026-12-04):「まだ音楽が入ってないのがある。特に、文字だけで訴求してるやつ」
無音でなくても、環境音しか無い動画は実質無音に聞こえる。BGMを付ける対象に含める。

閾値は投稿済み7本の実測から引いた:
  会話あり   ucla 37.0 / dtsm 47.5 / statue 46.8 / nov3 49.4 / dolphin 50.5 / kpop 54.7
  テロップのみ rein 23.0
"""

from __future__ import annotations

from pathlib import Path

from tiktok_autopost import video_check

RULES = video_check.load_config()


def _facts(**over) -> video_check.VideoFacts:
    base = dict(
        width=1080, height=1920, duration_sec=7.9, fps=30.0,
        size_bytes=15_452_283, codec="hevc", rotation=0,
        audio_codec="aac", audio_max_dbfs=-0.8, audio_mean_dbfs=-14.2,
        speech_ratio=50.0,
    )
    base.update(over)
    return video_check.VideoFacts(**base)


def _check(facts, rules=RULES) -> video_check.CheckResult:
    original = video_check.probe
    video_check.probe = lambda _p: facts
    try:
        return video_check.check(Path("dummy.mp4"), rules)
    finally:
        video_check.probe = original


def _voice_warnings(result) -> list[str]:
    return [w for w in result.warnings if "声" in w]


def test_text_only_source_warns_but_does_not_block():
    # 実測: Reinstatement.mp4 (音は生きているが人の声が無い)
    r = _check(_facts(speech_ratio=23.0))
    assert r.ok and not r.rejections          # 投稿は止めない
    assert len(_voice_warnings(r)) == 1, r.warnings


def test_each_talking_video_passes_clean():
    # 実測値そのまま。会話ありは1本も警告を出してはいけない
    for name, ratio in (("ucla", 37.0), ("dtsm", 47.5), ("statue", 46.8),
                        ("nov3", 49.4), ("dolphin", 50.5), ("kpop", 54.7)):
        r = _check(_facts(speech_ratio=ratio))
        assert not _voice_warnings(r), f"{name} ({ratio}) に誤って警告が出た: {r.warnings}"


def test_threshold_sits_between_the_two_groups():
    floor = float(RULES["text_only_speech_ratio_pct"])
    assert 23.0 < floor < 37.0, f"閾値 {floor} が実測の間に無い"


def test_unmeasurable_speech_does_not_warn():
    # numpy が無い / 音声が短い等で測れない場合。測れないことを「声なし」にはしない
    assert not _voice_warnings(_check(_facts(speech_ratio=None)))


def test_silent_source_reports_silence_not_text_only():
    # 無音は先に無音として報告する。二重に警告しない
    r = _check(_facts(audio_max_dbfs=-59.9, audio_mean_dbfs=-73.3, speech_ratio=5.0))
    assert len(r.warnings) == 1 and "無音" in r.warnings[0], r.warnings


def test_no_audio_track_reports_missing_track():
    r = _check(_facts(audio_codec=None, audio_max_dbfs=None,
                      audio_mean_dbfs=None, speech_ratio=None))
    assert any("音声トラックが無い" in w for w in r.warnings), r.warnings


def test_can_be_switched_off():
    rules = dict(RULES, warn_text_only=False)
    assert not _voice_warnings(_check(_facts(speech_ratio=23.0), rules))


if __name__ == "__main__":
    import traceback
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"ok   {name}")
            except Exception:
                fails += 1; print(f"FAIL {name}"); traceback.print_exc()
    raise SystemExit(1 if fails else 0)
