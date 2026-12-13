# Backend API

Cette API FastAPI alimente l'interface située à la racine du projet. Elle récupère les métadonnées et télécharge des vidéos publiques via `yt-dlp` pour YouTube, TikTok et Facebook.

Utilisez-la uniquement pour les contenus que vous possédez ou que vous êtes autorisé à télécharger. Elle ne gère ni connexion/cookies, ni contenus privés, ni DRM et ne contourne pas les restrictions d'accès des plateformes. La disponibilité dépend de la plateforme, du pays et de la version de `yt-dlp`.

## Prérequis

- Python 3.10 ou plus récent.
- FFmpeg installé et disponible dans `PATH`. Il est nécessaire pour convertir l'audio en MP3 et assembler certaines pistes vidéo/audio.
- Une connexion Internet.

Vérifiez FFmpeg depuis PowerShell :

```powershell
ffmpeg -version
```

## Installation et lancement sous Windows

Depuis le dossier `api-v1` :

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python main.py
```

Ouvrez ensuite <http://127.0.0.1:8000>. Le backend sert également `index.html`, `style.css` et `script.js` ; il faut utiliser cette adresse plutôt qu'ouvrir directement le fichier HTML.

L'API écoute uniquement sur `127.0.0.1` par défaut. Les téléchargements terminés sont enregistrés dans `api-v1/downloads/` et peuvent aussi être récupérés via l'interface. Une tâche peut télécharger un fichier de 2 Go maximum ; deux téléchargements s'exécutent en parallèle.

## API

| Méthode | Route | Fonction |
| --- | --- | --- |
| `GET` | `/api/health` | Vérifie que le frontend atteint l'API |
| `POST` | `/api/video-info` | Métadonnées d'une vidéo |
| `POST` | `/api/download` | Démarre une tâche et retourne son `task_id` |
| `GET` | `/api/progress/{task_id}` | État, progression et erreur éventuelle |
| `POST` | `/api/download/{task_id}/pause` | Met en pause/reprend avec `{"paused": true/false}` |
| `DELETE` | `/api/download/{task_id}` | Annule une tâche active |
| `GET` | `/api/download/{task_id}/file` | Télécharge le fichier terminé |

Exemple de demande de téléchargement :

```json
{
  "url": "https://www.youtube.com/watch?v=...",
  "platform": "youtube",
  "quality": "720p",
  "format": "mp4"
}
```

Les choix de qualité sont validés selon la plateforme, puis rapprochés des formats disponibles. Les libellés « sans filigrane » de l'interface ne garantissent pas qu'une plateforme fournisse une version sans filigrane.

La documentation interactive FastAPI est disponible sur <http://127.0.0.1:8000/docs>.

## Dépannage

- **Erreur FFmpeg** : installez FFmpeg, ajoutez son dossier `bin` au `PATH`, puis relancez le terminal et le backend.
- **Lien refusé** : seuls les liens HTTPS des domaines YouTube, TikTok/Douyin et Facebook pris en charge sont acceptés.
- **Vidéo indisponible** : les vidéos privées, protégées, soumises à une connexion ou non prises en charge par la version installée de `yt-dlp` ne peuvent pas être traitées.
- **Actualiser `yt-dlp`** : `python -m pip install --upgrade yt-dlp`.
