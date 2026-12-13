@echo off
rem Run every 4 hours by the Windows task "Transcript - envois iPhone":
rem transcribe the reels sent from the iPhone, then push the transcripts to the private repo.
cd /d "%~dp0.."
if not "%~1"=="logged" (call "%~f0" logged >> transcripts\run-inbox.log 2>&1 & exit /b)
set PYTHONIOENCODING=utf-8
set GIT_TERMINAL_PROMPT=0
set GCM_INTERACTIVE=never
echo === %date% %time%
.venv\Scripts\python.exe -m app.batch --inbox
set RESULT=%errorlevel%

cd transcripts
git add -- reels index.md state.json README.md 2>nul
git diff --cached --quiet || git -c user.name=medidzou -c user.email=medidzou@users.noreply.github.com commit -q -m "Add new transcripts"
rem Always push: it also sends what an earlier run could not (no network)
git -c user.name=medidzou -c user.email=medidzou@users.noreply.github.com pull -q --rebase origin main && git push -q origin main && echo Transcripts a jour sur GitHub. || (echo Envoi vers GitHub impossible, nouvel essai au prochain lancement. & set RESULT=3)
exit /b %RESULT%
