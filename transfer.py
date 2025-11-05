import os
from pathlib import Path

import spotipy
from spotipy.oauth2 import SpotifyOAuth

from dotenv import load_dotenv
load_dotenv()

def build_spotify_client(*, client_id_env, client_secret_env, scope, cache_suffix):
    cache_path = Path(__file__).with_name(f".cache-{cache_suffix}")
    force_reauth = os.getenv("SPOTIFY_FORCE_REAUTH", "").lower() in {"1", "true", "yes"}
    show_dialog = force_reauth or not cache_path.exists()

    auth_manager = SpotifyOAuth(
        client_id=os.getenv(client_id_env),
        client_secret=os.getenv(client_secret_env),
        redirect_uri=os.getenv("SPOTIFY_REDIRECT_URI"),
        scope=scope,
        cache_path=str(cache_path),
        show_dialog=show_dialog,
        open_browser=True,
    )
    return spotipy.Spotify(auth_manager=auth_manager)

# --- Setup for Account A (old) ---
sp_old = build_spotify_client(
    client_id_env="SPOTIFY_CLIENT_ID_OLD",
    client_secret_env="SPOTIFY_CLIENT_SECRET_OLD",
    scope="user-library-read playlist-read-private playlist-read-collaborative user-follow-read",
    cache_suffix="old",
)

# --- Setup for Account B (new) ---
sp_new = build_spotify_client(
    client_id_env="SPOTIFY_CLIENT_ID_NEW",
    client_secret_env="SPOTIFY_CLIENT_SECRET_NEW",
    scope="user-library-modify playlist-modify-private playlist-modify-public user-follow-modify",
    cache_suffix="new",
)

def transfer_saved_tracks():
    # 1) Get all saved tracks from old account
    results = sp_old.current_user_saved_tracks(limit=50)
    track_uris = []
    while results:
        for item in results['items']:
            track_uris.append(item['track']['uri'])
        if results['next']:
            results = sp_old.next(results)
        else:
            results = None

    # 2) Add them to new account’s saved tracks (in batches of 50)
    for i in range(0, len(track_uris), 50):
        batch = track_uris[i:i+50]
        sp_new.current_user_saved_tracks_add(tracks=batch)
    print(f"Transferred {len(track_uris)} saved tracks")

def transfer_playlists():
    # 1) Get playlists from old account
    playlists = sp_old.current_user_playlists(limit=50)
    while playlists:
        for pl in playlists['items']:
            # create in new account
            new_pl = sp_new.user_playlist_create(
                user=sp_new.current_user()['id'],
                name=pl['name'],
                public=pl['public'],
                description=pl.get('description','')
            )
            print(f"Created playlist {pl['name']} -> {new_pl['id']}")

            # get old playlist’s tracks
            tracks = sp_old.playlist_tracks(pl['id'])
            track_uris = []
            while tracks:
                for item in tracks['items']:
                    if item['track'] and item['track']['uri']:
                        track_uris.append(item['track']['uri'])
                if tracks['next']:
                    tracks = sp_old.next(tracks)
                else:
                    tracks = None

            # add tracks to new playlist (in batches of 100)
            for i in range(0, len(track_uris), 100):
                sp_new.playlist_add_items(new_pl['id'], track_uris[i:i+100])
            print(f"  — Added {len(track_uris)} tracks to {new_pl['name']}")
        if playlists['next']:
            playlists = sp_old.next(playlists)
        else:
            playlists = None

def transfer_followed_artists():
    # Get followed artists from old account
    results = sp_old.current_user_followed_artists(limit=50)
    artist_ids = []
    while results:
        for artist in results['artists']['items']:
            artist_ids.append(artist['id'])
        if results['artists']['next']:
            results = sp_old.next(results['artists'])
        else:
            results = None

    # Follow artists in new account (in batches of up to 50)
    for i in range(0, len(artist_ids), 50):
        sp_new.user_follow_artists(artist_ids[i:i+50])
    print(f"Followed {len(artist_ids)} artists in new account")

if __name__ == "__main__":
    
    print(sp_old.current_user()['display_name'])
    print(sp_new.current_user()['display_name'])
    transfer_saved_tracks()
    transfer_playlists()
    transfer_followed_artists()
    print("Done!")
