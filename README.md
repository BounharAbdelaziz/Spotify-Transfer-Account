# Spotify Transfer Tool

This project migrates saved tracks, playlists, and followed artists from one Spotify account to another using the Spotify Web API. You can run it either from the command line or via a small web interface.

## Prerequisites
- Python 3.10+
- Spotify developer apps for both the source and destination accounts
- Installed packages:
  ```bash
  pip install -r requirements.txt
  ```

## Configuration
1. Create two Spotify apps (one per account) at <https://developer.spotify.com/dashboard>.  
   Add the new account as a user under **Users and Access** for both apps.
2. Set the redirect URI for both apps to the same value (e.g. `http://127.0.0.1:8080/callback`).
3. Create a `.env` file next to `transfer.py` with the following variables:
   ```env
   SPOTIFY_CLIENT_ID_OLD=...
   SPOTIFY_CLIENT_SECRET_OLD=...
   SPOTIFY_CLIENT_ID_NEW=...
   SPOTIFY_CLIENT_SECRET_NEW=...
   SPOTIFY_REDIRECT_URI=http://127.0.0.1:8080/callback
   ```
4. Optionally set `SPOTIFY_FORCE_REAUTH=true` whenever you want to force fresh logins for both accounts.

## CLI Usage
1. From the `spotify_transfer` directory, run the script:
   ```bash
   SPOTIFY_FORCE_REAUTH=true python transfer.py
   ```
   The first run prompts you to authenticate both accounts and creates `.cache-old` and `.cache-new` tokens.
2. Subsequent runs can omit `SPOTIFY_FORCE_REAUTH`. Cached tokens will be reused until they expire or are deleted.

The script performs three actions in sequence:
- Transfer all saved tracks from the old account to the new one.
- Recreate each playlist (including collaborative/private ones) and copy tracks.
- Follow every artist that the old account follows.

## Web Interface
1. Export your credentials into `.env` (as above) or be ready to paste them into the form.
2. Launch the Flask app from the `spotify_transfer` directory:
   ```bash
   FLASK_SECRET_KEY="replace-me" python app.py
   ```
3. Open <http://127.0.0.1:5000> and fill in the Spotify app credentials for both accounts.
4. Tick **Force re-authentication** if you want to invalidate the cached tokens and ensure fresh logins.
5. Click **Start Transfer** to migrate saved tracks, playlists, and followed artists.
6. After the app fetches your playlists, use **Edit playlist selection** to open the modal, then pick exactly which playlists to migrate (use the inline **Select all / Clear all** controls plus the nearby **Back to form / Transfer Selected Items** buttons to return and continue the transfer).

## Troubleshooting
- A `403` error from `https://api.spotify.com/v1/me/` usually means the authenticating account is not listed under **Users and Access** for the app in the Spotify dashboard.