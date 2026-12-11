from app.batch import main
from app.instagram_export import SavedPost
from app.themes import OTHER, by_theme, classify


def post(caption="", hashtags=(), author=None):
    return SavedPost("ABCDE1", "https://www.instagram.com/reel/ABCDE1/", author=author,
                     caption=caption, hashtags=list(hashtags))


def test_hashtags_pick_the_theme():
    assert classify(post(hashtags=["claudecode", "ai"])) == "ia-code"
    assert classify(post(hashtags=["anime", "manga", "fyp"])) == "anime-manga"


def test_caption_words_count_too():
    assert classify(post(caption="Les meilleures formations en cybersécurité, hacking éthique")) == "cybersecurite"


def test_nothing_recognised_is_other():
    assert classify(post(caption="Hey 😊")) == OTHER
    assert classify(post()) == OTHER


def test_promo_code_is_not_tech():
    assert classify(post(caption="sale is live code: sabrina 30% off")) != "ia-code"


def test_by_theme_keeps_every_post():
    posts = [post(hashtags=["gaming"]), post(caption="rien"), post(hashtags=["islam"])]
    groups = by_theme(posts)
    assert sum(len(items) for items in groups.values()) == 3
    assert len(groups["gaming"]) == 1 and len(groups[OTHER]) == 1


def test_unknown_theme_is_refused(tmp_path, capsys):
    try:
        main([str(tmp_path / "x.zip"), "--only", "nimporte"])
    except SystemExit as exc:
        assert exc.code == 2
    assert "thème inconnu" in capsys.readouterr().err
