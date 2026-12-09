from app.subtitles import choose_track, subtitles_to_text

# Real YouTube auto captions: a line holding a single space follows each timing line
YOUTUBE_AUTO_VTT = "\n".join([
    "WEBVTT",
    "Kind: captions",
    "Language: fr",
    "",
    "00:00:00.160 --> 00:00:02.869 align:start position:0%",
    " ",
    "salut<00:00:00.480><c> à</c><00:00:00.800><c> tous</c>",
    "",
    "00:00:02.869 --> 00:00:02.879 align:start position:0%",
    "salut à tous",
    " ",
    "",
    "00:00:02.879 --> 00:00:05.000 align:start position:0%",
    "salut à tous",
    "aujourd'hui<00:00:03.200><c> on</c><00:00:03.400><c> parle</c><00:00:03.600><c> d'IA</c>",
    "",
    "00:00:05.000 --> 00:00:05.010 align:start position:0%",
    "aujourd'hui on parle d'IA",
    " ",
    "",
    "00:00:09.000 --> 00:00:11.000 align:start position:0%",
    " ",
    "deuxième<00:00:09.500><c> partie</c>",
    "",
])

SRT = """1
00:00:00,000 --> 00:00:01,500
Bonjour &amp; bienvenue.

2
00:00:01,600 --> 00:00:03,000
<i>Voici la suite</i>

3
00:00:03,100 --> 00:00:04,000
2023 a été une année record.
"""


def test_youtube_rolling_captions_are_deduplicated():
    text = subtitles_to_text(YOUTUBE_AUTO_VTT)
    assert text == "salut à tous aujourd'hui on parle d'IA\n\ndeuxième partie"


def test_srt_numbers_tags_and_entities():
    assert subtitles_to_text(SRT) == "Bonjour & bienvenue. Voici la suite 2023 a été une année record."


def test_vtt_note_and_style_blocks_are_skipped():
    vtt = "WEBVTT\n\nNOTE written by hand\nignored\n\nSTYLE\n::cue { color: red }\n\n00:01.000 --> 00:02.000\nHello\n"
    assert subtitles_to_text(vtt) == "Hello"


def _track(ext="vtt"):
    return [{"ext": "json3", "url": "https://s/json3"}, {"ext": ext, "url": f"https://s/{ext}"}]


def test_manual_subtitles_in_spoken_language_win():
    info = {
        "language": "fr",
        "subtitles": {"en": _track(), "fr": _track()},
        "automatic_captions": {"fr-orig": _track()},
    }
    lang, track, auto = choose_track(info)
    assert (lang, track["url"], auto) == ("fr", "https://s/vtt", False)


def test_automatic_captions_only_in_original_language():
    info = {"automatic_captions": {"de": _track(), "fr-orig": _track(), "fr": _track()}}
    lang, _track_, auto = choose_track(info)
    assert (lang, auto) == ("fr", True)


def test_auto_dubbed_video_uses_the_spoken_language_track():
    # Auto-dubbed YouTube videos list one "-orig" caption track per audio language (real case: w4Gg6yh8lHo)
    dubbed = {lang: _track() for lang in ("bn-orig", "nl-orig", "en-orig", "fr-orig", "bn", "en", "fr")}
    lang, _t, auto = choose_track({"language": "en-US", "automatic_captions": dubbed})
    assert (lang, auto) == ("en", True)


def test_auto_dubbed_video_without_known_language_is_skipped():
    dubbed = {lang: _track() for lang in ("bn-orig", "en-orig", "fr-orig")}
    assert choose_track({"automatic_captions": dubbed}) is None


def test_translated_automatic_captions_are_ignored():
    assert choose_track({"automatic_captions": {"de": _track(), "es": _track()}}) is None


def test_live_chat_and_unknown_formats_are_ignored():
    info = {"subtitles": {"live_chat": _track(), "fr": [{"ext": "json3", "url": "x"}]}}
    assert choose_track(info) is None


def test_single_manual_track_used_when_language_unknown():
    lang, _t, auto = choose_track({"subtitles": {"en": _track("srt")}})
    assert (lang, auto) == ("en", False)
