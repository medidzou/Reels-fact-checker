# Transcript

Tu envoies un lien (Reel Instagram, YouTube, TikTok, X, Facebook, Threads, Reddit…) ou une vidéo,
tu récupères **ce qui est dit**, et tu l'ouvres en un geste dans **ChatGPT, Claude ou Gemini**, sans prompt ajouté.

Gratuit : Render (free), Groq (free), Gemini (free). Aucune carte bancaire.

## Comment ça marche

1. **Sous-titres d'abord.** Si la vidéo publie déjà des sous-titres (souvent le cas sur YouTube), ils sont utilisés tels quels : c'est quasi instantané et ça ne consomme aucun quota.
2. **Sinon, l'audio.** Il est téléchargé avec yt-dlp, réduit en MP3 mono par ffmpeg, puis transcrit mot à mot par **Groq Whisper**. **Gemini** prend le relais si Groq est indisponible.
3. **Post sans vidéo** (tweet texte, par exemple) : c'est le texte du post qui est renvoyé.

Ensuite, depuis l'app :

| Bouton | Effet |
| :-- | :-- |
| **Copier** | Copie le transcript. |
| **ChatGPT / Claude** | Ouvre une nouvelle conversation avec le transcript comme premier message. Si le texte est trop long pour un lien, il est copié et tu n'as plus qu'à coller. |
| **Gemini** | Copie le transcript et ouvre Gemini (Gemini ne permet pas de pré-remplir un message via un lien). |
| **Partager…** (mobile) | Ouvre la feuille de partage du téléphone : choisis directement l'app ChatGPT, Gemini ou Claude. |
| **.txt** | Télécharge le transcript. |

Les 20 derniers transcripts restent dans l'historique, sur ton appareil uniquement.

## Sur le téléphone

- **Android** : ouvre l'app dans Chrome, puis menu ⋮ → *Installer l'application*. « Transcript » apparaît ensuite dans le menu **Partager** d'Instagram, YouTube ou TikTok : le transcript se lance tout seul.
- **iPhone** : ajoute l'app à l'écran d'accueil (Safari → Partager → *Sur l'écran d'accueil*), puis colle tes liens avec **Coller et transcrire**. Pour partager directement depuis Instagram, utilise le bot Telegram (plus bas) : iOS ne laisse pas une web app apparaître dans le menu Partager.
- Contenu privé ou bloqué : enregistre la vidéo et utilise **Envoyer un fichier** (25 Mo max).

## Déployer sur Render

1. Récupère tes clés gratuites :
   - Groq : [console.groq.com](https://console.groq.com/) → *API Keys*.
   - Gemini (secours, facultatif) : [aistudio.google.com](https://aistudio.google.com/) → *Get API key*.
2. Sur [render.com](https://render.com) : **New → Blueprint**, puis choisis ce dépôt. Le fichier `render.yaml` crée le service Docker (plan Free).
3. Renseigne `GROQ_API_KEY` (et `GEMINI_API_KEY` si tu l'as). Render génère tout seul `APP_ACCESS_KEY` : copie sa valeur depuis l'onglet *Environment*. L'app te la demande une seule fois par appareil.
4. Vérifie que `https://<ton-service>.onrender.com/health` répond `{"status":"ok"}`.

Sur le plan gratuit, le service s'endort après 15 min sans visite. La première demande suivante prend 30 à 50 s, le temps du réveil.

### Variables d'environnement

| Variable | Rôle |
| :-- | :-- |
| `GROQ_API_KEY` | Transcription principale (Whisper). |
| `GEMINI_API_KEY` | Transcription de secours. Au moins une des deux clés est nécessaire. |
| `APP_ACCESS_KEY` | Protège l'app et tes quotas. Vide = accès libre. |
| `TELEGRAM_BOT_TOKEN` | Active le bot Telegram (facultatif). |
| `TELEGRAM_ALLOWED_USERS` | Identifiants Telegram autorisés, séparés par des virgules. Le bot donne ton identifiant si tu n'es pas dans la liste. |
| `COOKIES_FILE` | Fichier cookies.txt (format Netscape) pour les contenus qui exigent une connexion. Sur Render : *Secret Files*, chemin `/etc/secrets/cookies.txt`. |
| `INSTAGRAM_COOKIES` | Facultatif : la valeur du cookie Instagram `sessionid`. Les reels publics passent sans ; il ne sert que si Instagram refuse un visiteur. |
| `MAX_UPLOAD_MB`, `MAX_DURATION_MIN` | Limites (25 Mo, 60 min par défaut ; une vidéo plus longue passe si elle a des sous-titres). |
| `GROQ_WHISPER_MODELS`, `GEMINI_MODELS` | Modèles essayés dans l'ordre, séparés par des virgules. |

## Bot Telegram (facultatif)

1. Crée un bot avec [@BotFather](https://t.me/BotFather) (`/newbot`) et mets le token dans `TELEGRAM_BOT_TOKEN`.
2. Au démarrage, l'app enregistre son webhook toute seule (`/telegram/webhook`, protégé par un secret ; le token n'apparaît ni dans l'URL ni dans les logs).
3. Envoie au bot un lien, une vidéo, un audio ou un vocal : il répond avec le transcript (en fichier `.txt` s'il est long) et des boutons ChatGPT, Claude, Gemini et « Ouvrir dans l'app ».

Telegram limite les bots à 20 Mo par fichier reçu.

## En local

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env   # puis remplis au moins GROQ_API_KEY
.venv\Scripts\python -m uvicorn app.main:app --reload
```

L'app tourne sur http://localhost:8000. Sans ffmpeg installé, `static-ffmpeg` en télécharge une copie au premier usage.

- Bot Telegram sans URL publique : `.venv\Scripts\python -m app.telegram_bot` (mode polling).
- Tests : `.venv\Scripts\python -m pytest`.

## Transcrire tes enregistrements Instagram

Pour transformer tous les posts que tu as enregistrés sur Instagram en fichiers Markdown, un par post, qu'un agent peut ensuite lire :

1. Demande tes données à Instagram : Espace Comptes → Vos informations et autorisations → Télécharger vos informations → ton compte → Certaines de vos informations → **Enregistrements** → Télécharger sur l'appareil, période « Depuis le début », format **JSON**. Range le .zip reçu dans `exports\`.
2. Dans `.env`, remplis `GROQ_API_KEY` et/ou `GEMINI_API_KEY`. Pas besoin de cookie Instagram pour les reels publics.
3. Lance :

```powershell
.venv\Scripts\python -m app.batch exports\<export>.zip --list      # ce que contient l'export, rien n'est téléchargé
.venv\Scripts\python -m app.batch exports\<export>.zip --limit 3   # un essai sur 3 posts
.venv\Scripts\python -m app.batch exports\<export>.zip             # tout
```

Les fichiers arrivent dans `transcripts\` : `reels\<date>_<code>.md`, `index.md` et `state.json`. Relancer la même commande reprend où elle en était : elle ne traite que les nouveaux posts et réessaie les échecs (3 fois au plus). Après 5 échecs d'affilée (cookie expiré, Instagram qui bloque, quotas du jour épuisés), elle s'arrête : relance-la plus tard. Les dossiers `exports\` et `transcripts\` ne sont jamais commités dans ce repo.

### Trier par thème avant de transcrire

`--themes` compte les posts par thème, deviné d'après leur légende, leurs hashtags et leur auteur (rien n'est téléchargé). `--only ia-code,cybersecurite` ne garde que ces thèmes, pour `--list` comme pour la transcription.

### Ajouter un reel depuis l'iPhone

Un Raccourci iOS ouvre un ticket (issue) dans le repo GitHub privé `reels-transcripts`, avec le lien du reel pour titre. C'est un seul appel à GitHub : environ une seconde, puis tu continues à scroller. Sur le PC, `python -m app.batch --inbox` transcrit les reels des tickets ouverts et ferme ceux qui sont faits (on peut le combiner avec un export).

**1. Le jeton GitHub (une fois).** Sur github.com : photo de profil → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token.
- Nom : `Raccourci iPhone` ; expiration : 1 an.
- Repository access : **Only select repositories** → `reels-transcripts`.
- Permissions → Repository permissions → **Issues : Read and write**. Rien d'autre.
- Copie le jeton (il commence par `github_pat_`) : il ne s'affiche qu'une fois.

**2. Le Raccourci, sur l'iPhone, dans l'app Raccourcis.**
1. **+** pour créer un raccourci, nommé `Transcript`.
2. Touche **ⓘ** en bas, active **Afficher dans la feuille de partage**. Dans « Reçoit », garde seulement **URL** et **Texte**.
3. Ajoute l'action **Obtenir le contenu de l'URL** :
   - URL : `https://api.github.com/repos/medidzou/reels-transcripts/issues`
   - Touche la flèche pour déplier. Méthode : **POST**
   - En-têtes : `Authorization` avec la valeur `Bearer ` suivie du jeton (un espace après Bearer), et `Accept` avec la valeur `application/vnd.github+json`
   - Corps de la requête : **JSON**, ajoute un champ **Texte** nommé `title` avec la valeur **Entrée du raccourci**
4. Ajoute l'action **Afficher la notification**, avec le texte `Ajouté à la liste`.

Ensuite, dans Instagram : **Partager** → **Transcript**. La liste est visible dans l'onglet Issues du repo.

## Structure

```
app/
  main.py          API, web app, webhook Telegram
  pipeline.py      un seul pipeline : lien ou fichier → transcript
  sources.py       lecture et validation du lien, plateforme
  fetch.py         yt-dlp : sous-titres, audio, texte des posts ; secours Instagram
  subtitles.py     choix de la piste et conversion WebVTT/SRT → texte
  audio.py         ffmpeg : conversion, durée, découpage
  transcribe.py    Groq Whisper, puis Gemini
  jobs.py          tâches en mémoire suivies par l'app
  telegram_bot.py  bot Telegram
  batch.py         transcription en lot des enregistrements Instagram (instagram_export.py lit l'export)
web/               app installable (HTML, CSS, JS sans dépendance)
tests/
```

Licence MIT.
