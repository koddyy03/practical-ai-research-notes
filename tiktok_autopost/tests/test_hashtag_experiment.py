"""ハッシュタグ差し替えの検証(2026-12-07開始)。pytest / ffprobe 不要。

航大「タグかえていいよ」(2026-12-07)。
フォーマットは街頭シリーズのまま、タグだけを英語の発見用タグに差し替えて
US比率が動くかを単独で見る。

事前に引いた線: 新タグで投稿した3本の US% の中央値が 12% を超えたらタグが効いたと判定。
6%前後のままなら効いていないので次はフォーマット側を試す。**この線は後から動かさない。**
"""

from __future__ import annotations

from tiktok_autopost import caption

RULES = caption.load_config()

OLD = ["#cansilkyourhair", "#hairoil", "#hairtransformation", "#silktherich"]
NEW = ["#cansilkyourhair", "#silktherich", "#japanese", "#hairtok", "#losangeles"]


def test_the_new_set_is_live():
    assert RULES["fixed_hashtags"] == NEW


def test_kodais_own_tags_are_kept():
    """シリーズ名とブランドタグは落とさない。"""
    for tag in ("#cansilkyourhair", "#silktherich"):
        assert tag in RULES["fixed_hashtags"], f"{tag} が落ちている"


def test_the_evidenced_tag_is_carried_over():
    """villain投稿で唯一効いた形跡のあるタグ。"""
    assert "#japanese" in RULES["fixed_hashtags"]


def test_no_banned_tag_slipped_in():
    banned = {t.lower() for t in RULES["banned_hashtags"]}
    for tag in RULES["fixed_hashtags"]:
        assert tag.lower() not in banned, f"{tag} は禁止タグ"


def test_within_the_cap():
    assert len(RULES["fixed_hashtags"]) <= RULES["max_total_hashtags"]


def test_the_prewritten_line_is_recorded():
    """判定基準を設定ファイルに残しておく。後から都合よく解釈しないため。"""
    exp = RULES["_hashtag_experiment"]
    assert "12%" in exp["事前に引いた線(後から動かさない)"]
    assert exp["旧タグ"] == OLD


def test_a_caption_validates_with_the_new_set():
    post = caption.build_post(caption.VideoInput(
        location="the grove", subject_note="pink hair", outcome="she said yes"))
    assert post.hashtags == NEW
    for tag in NEW:
        assert tag in post.full_caption


def test_the_old_set_is_now_rejected():
    """差し替え前のタグが残っていたら検証で落ちること。"""
    try:
        caption.validate_caption("she said yes at the grove", OLD, RULES)
    except caption.CaptionValidationError:
        return
    raise AssertionError("旧タグが通ってしまった")


def test_generated_captions_never_embed_tags_in_the_body():
    """本文にタグを書くと二重になる。build_post が分けて持つことを固定する。"""
    post = caption.build_post(caption.VideoInput(
        location="venice", subject_note="curly hair", outcome="she said yes"))
    assert "#" not in post.caption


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
