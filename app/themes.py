"""Sort saved Instagram posts by theme, from their caption, hashtags and author (no download).

Simple keyword rules: each theme lists words; a post goes to the theme with the most hits
(hashtags count double), or to "autre" when nothing matches.
"""

from __future__ import annotations

from collections import Counter
import re
import unicodedata

from app.instagram_export import SavedPost

OTHER = "autre"

# Order matters on ties: the first theme listed wins.
THEMES: dict[str, list[str]] = {
    "ia-code": [
        "claude", "claudecode", "claudeai", "anthropic", "chatgpt", "openai", "gpt", "gemini", "llm", "ia", "ai",
        "agent", "agents", "prompt", "prompts", "cursor", "copilot", "vibecoding", "coding", "coder", "codex",
        "developer", "developpeur", "dev", "programming", "programmer", "programmation", "python", "javascript",
        "react", "github", "api", "saas", "nocode", "automation", "automatisation", "n8n", "tech", "software",
        "frontend", "backend", "webdev", "linux", "terminal", "computerscience", "informatique", "mcp", "startup",
        "chatbot", "machinelearning", "deeplearning", "datascience", "sql", "aitools",
    ],
    "cybersecurite": [
        "cybersecurity", "cybersecurite", "cybersécurité", "hacking", "hacker", "ethicalhacking", "pentest",
        "infosec", "malware", "phishing", "ctf", "osint", "kalilinux", "security", "sécurité", "hack",
    ],
    "anime-manga": [
        "anime", "manga", "manhwa", "manhua", "webtoon", "otaku", "animeedit", "animeedits", "animememes",
        "animegirl", "animelover", "animeart", "waifu", "onepiece", "naruto", "jujutsukaisen", "demonslayer",
        "bleach", "dragonball", "aot", "attackontitan", "chainsawman", "solo leveling", "sololeveling",
        "animereels", "weeb", "cosplay", "isekai", "shonen", "hunterxhunter", "animes",
    ],
    "religion": [
        "islam", "muslim", "muslims", "quran", "coran", "allah", "deen", "sunnah", "hadith", "ramadan", "dua",
        "prophet", "prophete", "prophète", "salah", "islamic", "islamique", "mosque", "mosquée", "hijab",
        "alhamdulillah", "subhanallah", "inshallah", "jannah", "muslimah", "ummah", "christianity", "christian",
        "jesus", "bible", "church", "religion",
    ],
    "gaming": [
        "gaming", "gamer", "games", "videogames", "jeuxvideo", "playstation", "ps5", "xbox", "nintendo",
        "fortnite", "minecraft", "valorant", "leagueoflegends", "lol", "gta", "twitch", "esport", "steam",
        "osu", "fps", "rpg", "speedrun", "pokemon", "rocketleague", "rl", "cs2", "csgo", "overwatch", "roblox",
        "rocketleaguetips", "rocketleagueclips", "callofduty", "warzone", "apexlegends",
    ],
    "argent-business": [
        "business", "entrepreneur", "entrepreneuriat", "money", "argent", "finance", "investissement", "invest",
        "investing", "crypto", "bitcoin", "bourse", "trading", "marketing", "ecommerce", "dropshipping",
        "freelance", "bonplan", "bonplans", "dealabs", "promo", "promos", "reduction", "réduction", "astuce",
        "astuces", "budget", "economie", "économie", "side hustle", "sidehustle", "revenu", "salaire",
    ],
    "sport-sante": [
        "gym", "fitness", "musculation", "workout", "sport", "football", "foot", "basketball", "nba", "boxe",
        "boxing", "mma", "ufc", "running", "course", "nutrition", "protein", "proteine", "diet", "regime",
        "calisthenics", "bodybuilding", "health", "sante", "santé", "sleep", "sommeil",
    ],
    "cuisine": [
        "recette", "recettes", "recipe", "recipes", "food", "cuisine", "cooking", "foodie", "patisserie",
        "dessert", "healthyfood", "mealprep", "restaurant", "gateau", "gâteau", "chef",
    ],
    "etudes-savoir": [
        "study", "studying", "etudiant", "étudiant", "etudes", "études", "university", "universite", "école",
        "ecole", "math", "maths", "mathematics", "physics", "physique", "science", "sciences", "history",
        "histoire", "learn", "learning", "apprendre", "education", "éducation", "english", "anglais", "language",
        "productivity", "productivite", "productivité", "booktok", "livre", "livres", "book", "books",
        "psychology", "psychologie", "philosophie", "philosophy", "geopolitique", "géopolitique",
    ],
    "design-creation": [
        "design", "graphicdesign", "webdesign", "designer", "uiux", "ui", "ux", "figma", "photoshop",
        "illustration", "drawing", "dessin", "art", "artist", "photography", "photographie", "video", "editing",
        "montage", "capcut", "aftereffects", "blender", "3d", "typography", "branding", "logo",
    ],
    "musique": [
        "music", "musique", "rap", "rapfr", "hiphop", "song", "songs", "beat", "beats", "producer", "piano",
        "guitar", "guitare", "singer", "chanson", "spotify", "album",
    ],
    "humour": [
        "memes", "meme", "funny", "humour", "humor", "drole", "drôle", "lol", "mdr", "comedy", "blague",
        "funnyvideos", "memesdaily", "dankmemes", "relatable",
    ],
    "films-series": [
        "movie", "movies", "film", "films", "cinema", "cinéma", "netflix", "series", "série", "séries",
        "kdrama", "kdramas", "koreandrama", "kdramaedit", "drama", "horror", "movieclips", "moviescenes",
        "marvel", "dc", "tvshow", "actor", "actress", "hollywood", "trailer",
    ],
    "mode-beaute": [
        "fashion", "mode", "ootd", "outfit", "style", "streetwear", "perfume", "parfum", "fragrance", "cologne",
        "skincare", "makeup", "maquillage", "hair", "haircut", "coiffure", "beauty", "beauté", "sneakers",
        "runway", "model", "looksmaxxing", "glowup",
    ],
    "actu-politique": [
        "news", "actualité", "actualite", "actu", "politics", "politique", "usa", "israel", "palestine", "gaza",
        "middleeast", "war", "guerre", "trump", "election", "charliekirk", "conspiracy", "geopolitics",
        "maroc", "morocco", "algerie", "algeria", "france",
    ],
}

LABELS = {
    "ia-code": "IA, code et tech",
    "cybersecurite": "Cybersécurité",
    "anime-manga": "Anime, manga, webtoon",
    "religion": "Islam et religion",
    "gaming": "Jeux vidéo",
    "argent-business": "Argent, business, bons plans",
    "sport-sante": "Sport et santé",
    "cuisine": "Cuisine",
    "etudes-savoir": "Études et culture",
    "design-creation": "Design, art, vidéo",
    "musique": "Musique",
    "humour": "Humour et memes",
    "films-series": "Films et séries",
    "mode-beaute": "Mode et beauté",
    "actu-politique": "Actu, politique, pays",
    OTHER: "Autre (rien de reconnu)",
}

WORD_RE = re.compile(r"[a-z0-9àâäçéèêëîïôöùûüÿœ]+")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFC", text.lower())


def _keywords() -> dict[str, set[str]]:
    return {theme: {_plain(word).replace(" ", "") for word in words} for theme, words in THEMES.items()}


_KEYWORDS = _keywords()


def classify(post: SavedPost) -> str:
    tags = [_plain(tag).replace(" ", "") for tag in post.hashtags]
    words = WORD_RE.findall(_plain(post.caption or ""))
    author_words = WORD_RE.findall(_plain(post.author or "").replace("_", " ").replace(".", " "))
    scores: Counter[str] = Counter()
    for theme, keys in _KEYWORDS.items():
        scores[theme] += 2 * sum(1 for tag in tags if tag in keys)
        scores[theme] += sum(1 for word in words if word in keys)
        scores[theme] += sum(1 for word in author_words if word in keys)
    best = max(THEMES, key=lambda theme: scores[theme])  # first theme wins a tie
    return best if scores[best] > 0 else OTHER


def by_theme(posts: list[SavedPost]) -> dict[str, list[SavedPost]]:
    groups: dict[str, list[SavedPost]] = {theme: [] for theme in [*THEMES, OTHER]}
    for post in posts:
        groups[classify(post)].append(post)
    return groups
