import json
import zipfile

import pytest

from app.instagram_export import ExportError, canonical_url, fix_text, read_export

# Layout of the 2023-2025 exports: one record per saved post.
SAVED_POSTS = {
    "saved_saved_media": [
        {
            "title": "jawed",
            "string_map_data": {"Saved on": {"href": "https://www.instagram.com/reel/CodeOld1/", "timestamp": 1700000000}},
        },
        {
            "title": "cafÃ©_paris",  # "café_paris" as Instagram writes it
            "string_map_data": {"Saved on": {"href": "https://www.instagram.com/p/CodeNew2/", "timestamp": 1760000000}},
        },
        {  # saved twice: kept once
            "title": "jawed",
            "string_map_data": {"Saved on": {"href": "https://www.instagram.com/reel/CodeOld1/", "timestamp": 1700000000}},
        },
    ]
}

# Flat layout: a collection header, then the posts filed in it.
SAVED_COLLECTIONS = {
    "saved_saved_collections": [
        {"title": "Collection", "string_map_data": {"Name": {"value": "Recettes"}, "Creation Time": {"timestamp": 1690000000}}},
        {"title": "jawed", "string_map_data": {
            "Name": {"value": "jawed", "href": "https://www.instagram.com/reel/CodeOld1/"},
            "Added Time": {"timestamp": 1700000100}}},
        {"title": "Collection", "string_map_data": {"Name": {"value": "Sport"}}},
        {"title": "coach", "string_map_data": {
            "Name": {"value": "coach", "href": "https://www.instagram.com/coach/reel/OnlyInCollection/"},
            "Added Time": {"timestamp": 1650000000}}},
    ]
}


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_reads_saved_posts_newest_first(tmp_path):
    posts = read_export(write_json(tmp_path / "saved_posts.json", SAVED_POSTS))
    assert [p.shortcode for p in posts] == ["CodeNew2", "CodeOld1"]
    newest, oldest = posts
    assert newest.url == "https://www.instagram.com/p/CodeNew2/"
    assert newest.author == "café_paris"
    assert newest.saved_date == "2025-10-09"
    assert oldest.url == "https://www.instagram.com/reel/CodeOld1/"
    assert oldest.collections == []


def test_collections_are_attached_and_added(tmp_path):
    write_json(tmp_path / "saved_collections.json", SAVED_COLLECTIONS)
    posts = {p.shortcode: p for p in read_export(write_json(tmp_path / "saved_posts.json", SAVED_POSTS))}
    assert posts["CodeOld1"].collections == ["Recettes"]
    assert posts["CodeNew2"].collections == []
    extra = posts["OnlyInCollection"]
    assert (extra.author, extra.collections, extra.saved_at) == ("coach", ["Sport"], 1650000000)
    assert extra.url == "https://www.instagram.com/reel/OnlyInCollection/"


def test_label_values_layout(tmp_path):
    data = [
        {"timestamp": 1710000000, "label_values": [
            {"label": "URL", "value": "https://www.instagram.com/reels/Labelled9/"},
            {"label": "Username", "value": "someone"},
        ]},
    ]
    [post] = read_export(write_json(tmp_path / "saved_posts.json", data))
    assert (post.shortcode, post.author, post.saved_at) == ("Labelled9", "someone", 1710000000)
    assert post.url == "https://www.instagram.com/reel/Labelled9/"


def test_reads_the_zip(tmp_path):
    archive = tmp_path / "instagram-export.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("your_instagram_activity/saved/saved_posts.json", json.dumps(SAVED_POSTS))
        zf.writestr("your_instagram_activity/saved/saved_collections.json", json.dumps(SAVED_COLLECTIONS))
        zf.writestr("personal_information/personal_information.json", "{}")
    posts = read_export(archive)
    assert {p.shortcode for p in posts} == {"CodeNew2", "CodeOld1", "OnlyInCollection"}


def test_reads_the_unzipped_folder(tmp_path):
    folder = tmp_path / "export" / "your_instagram_activity" / "saved"
    folder.mkdir(parents=True)
    write_json(folder / "saved_posts.json", SAVED_POSTS)
    assert len(read_export(tmp_path / "export")) == 2


def test_html_export_is_refused(tmp_path):
    archive = tmp_path / "export.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("your_instagram_activity/saved/saved_posts.html", "<html></html>")
    with pytest.raises(ExportError, match="format JSON"):
        read_export(archive)


def test_missing_and_empty_exports(tmp_path):
    with pytest.raises(ExportError, match="Introuvable"):
        read_export(tmp_path / "nope.zip")
    with pytest.raises(ExportError, match="Aucun post"):
        read_export(write_json(tmp_path / "saved_posts.json", {"saved_saved_media": []}))


def test_fix_text_and_canonical_url():
    assert fix_text("Ã©tÃ©") == "été"
    assert fix_text("déjà") == "déjà"  # already right: left alone
    assert fix_text("emoji 🎬") == "emoji 🎬"
    assert canonical_url("TV", "abc12") == "https://www.instagram.com/tv/abc12/"
    assert canonical_url("reels", "abc12") == "https://www.instagram.com/reel/abc12/"


def test_2025_layout_reads_caption_author_and_hashtags():
    data = [{
        "timestamp": 1796885883,
        "media": [],
        "label_values": [
            {"label": "URL", "value": "https://www.instagram.com/reel/DgwJk9zvRnI/"},
            {"label": "LÃ©gende", "value": "I tested prompts on Claude Code #claudecode"},
            {"label": "Titre", "value": ""},
            {"dict": [{"dict": [{"label": "Nom", "value": "claudecode"}], "title": ""},
                      {"dict": [{"label": "Nom", "value": "AI"}], "title": ""}], "title": "Hashtags"},
            {"dict": [{"dict": [{"label": "URL", "value": ""}, {"label": "Nom", "value": "Hassan"},
                                {"label": "Nom de profil", "value": "hassan.builds_"}], "title": ""}],
             "title": "PropriÃ©taire"},
            {"dict": [], "title": "Partenaire de marque"},
        ],
    }]
    from app.instagram_export import parse_saved_posts

    [post] = parse_saved_posts(data)
    assert post.shortcode == "DgwJk9zvRnI"
    assert post.author == "hassan.builds_"
    assert post.caption.startswith("I tested prompts")
    assert post.hashtags == ["claudecode", "ai"]
