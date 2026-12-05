"""speech_ratio は情報として出すが、自動警告はしない。

航大の指示:
  2026-12-04「まだ音楽が入ってないのがある。特に、文字だけで訴求してるやつ」
  2026-12-04「声が入っててコンテンツになってるのは音楽入れなくていいよ」

当初は speech_ratio に閾値を引いて自動でBGM対象にしていたが、2026-12-05に
投稿済み8本で測り直したところ分離できないことが分かったので警告をやめた:

    テロップのみ rein   41.6
    会話あり     filter 45.3 / dolphin 55.7 / ucla 56.9 / statue 61.3
                 dtsm   63.5 / nov3   65.4 / kpop  67.7

差が 3.7 しかない。実際 filter.mp4 は旧実装で「声なし」と誤判定され、
BGM(元音声0)を付けていれば本人の声を消していた。
BGMを付けるかはフレームを見て決める。
"""

from __future__ import annotations

from pathlib import Path

from tiktok_autopost import video_check

RULES = video_check.load_config()

# 2026-12-05 の実測値(1秒窓の中央値)
MEASURED = {
    "rein": 41.6,     # テロップ1枚。声なし
    "filter": 45.3,   # 発話あり
    "dolphin": 55.7, "ucla": 56.9, "statue": 61.3,
    "dtsm": 63.5, "nov3": 65.4, "kpop": 67.7,
}


def _facts(**over) -> video_check.VideoFacts:
    base = dict(
        width=1080, height=1920, duration_sec=14.4, fps=30.0,
        size_bytes=27_393_220, codec="hevc", rotation=0,
        audio_codec="aac", audio_max_dbfs=0.0, audio_mean_dbfs=-14.9,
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


def test_no_measured_value_triggers_a_warning():
    """実測8本のどれでも警告は出ない。閾値判定は廃止した。"""
    for name, ratio in MEASURED.items():
        r = _check(_facts(speech_ratio=ratio))
        assert r.ok and not r.warnings, f"{name} ({ratio}) で警告が出た: {r.warnings}"


def test_speech_ratio_is_reported_for_the_marker():
    r = _check(_facts(speech_ratio=45.3))
    assert r.facts.as_dict()["speech_ratio"] == 45.3


def test_the_two_groups_are_too_close_to_threshold():
    """閾値を引けないことをテストで固定する。
    将来また閾値判定を足そうとしたとき、ここで理由に気づけるようにしておく。"""
    text_only = MEASURED["rein"]
    talking = min(v for k, v in MEASURED.items() if k != "rein")
    assert talking - text_only < 5.0, (
        f"テロップのみ {text_only} と会話あり最小 {talking} の差が広がった。"
        "再測定して閾値判定を復活させてよいか検討する"
    )


def test_silence_is_still_detected():
    """無音の検出は別物で、こちらは生きている。"""
    r = _check(_facts(audio_max_dbfs=-59.9, audio_mean_dbfs=-73.3, speech_ratio=5.0))
    assert len(r.warnings) == 1 and "無音" in r.warnings[0], r.warnings


def test_no_audio_track_is_still_detected():
    r = _check(_facts(audio_codec=None, audio_max_dbfs=None,
                      audio_mean_dbfs=None, speech_ratio=None))
    assert any("音声トラックが無い" in w for w in r.warnings), r.warnings


def test_loud_source_with_speech_passes_clean():
    assert not _check(_facts()).warnings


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
