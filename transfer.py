import os
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Dict, Any

import spotipy
from spotipy.oauth2 import SpotifyOAuth
from spotipy.cache_handler import CacheHandler

from dotenv import load_dotenv

TRUTHY = {"1", "true", "yes", "on"}
ProgressCallback = Callable[[str, str], None]
CacheFactory = Callable[[str], CacheHandler]


def _as_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in TRUTHY


@dataclass
class SpotifyAccountConfig:
    client_id: str
    client_secret: str
    cache_suffix: str


@dataclass
class TransferConfig:
    old_account: SpotifyAccountConfig
    new_account: SpotifyAccountConfig
    redirect_uri: str
    force_reauth: bool = False
    transfer_playlists: bool = True
    follow_artists: bool = True


@dataclass
class PlaylistTransferSummary:
    name: str
    track_count: int
    new_playlist_id: str


@dataclass
class TransferSummary:
    saved_tracks: int
    playlists: List[PlaylistTransferSummary] = field(default_factory=list)
    artists_followed: int = 0
    logs: List[dict] = field(default_factory=list)

    @property
    def total_playlists(self) -> int:
        return len(self.playlists)

    @property
    def total_playlist_tracks(self) -> int:
        return sum(p.track_count for p in self.playlists)


def build_spotify_client(
    *,
    account: SpotifyAccountConfig,
    redirect_uri: str,
    scope: str,
    force_reauth: bool,
    cache_factory: Optional[CacheFactory] = None,
):
    if cache_factory:
        cache_handler = cache_factory(account.cache_suffix)
    else:
        store = _GLOBAL_TOKEN_CACHE.setdefault(account.cache_suffix, {})
        cache_handler = DictCacheHandler(store)
    if force_reauth and hasattr(cache_handler, "clear"):
        cache_handler.clear()
    show_dialog = force_reauth or not cache_handler.get_cached_token()

    auth_manager = SpotifyOAuth(
        client_id=account.client_id,
        client_secret=account.client_secret,
        redirect_uri=redirect_uri,
        scope=scope,
        cache_handler=cache_handler,
        show_dialog=show_dialog,
        open_browser=True,
    )
    return spotipy.Spotify(auth_manager=auth_manager)


def load_config_from_env() -> TransferConfig:
    load_dotenv()
    return TransferConfig(
        old_account=SpotifyAccountConfig(
            client_id=os.getenv("SPOTIFY_CLIENT_ID_OLD", ""),
            client_secret=os.getenv("SPOTIFY_CLIENT_SECRET_OLD", ""),
            cache_suffix="old",
        ),
        new_account=SpotifyAccountConfig(
            client_id=os.getenv("SPOTIFY_CLIENT_ID_NEW", ""),
            client_secret=os.getenv("SPOTIFY_CLIENT_SECRET_NEW", ""),
            cache_suffix="new",
        ),
        redirect_uri=os.getenv("SPOTIFY_REDIRECT_URI", ""),
        force_reauth=_as_bool(os.getenv("SPOTIFY_FORCE_REAUTH"), False),
        transfer_playlists=_as_bool(os.getenv("SPOTIFY_TRANSFER_PLAYLISTS"), True),
        follow_artists=_as_bool(os.getenv("SPOTIFY_TRANSFER_FOLLOW_ARTISTS"), True),
    )


def init_clients(config: TransferConfig, cache_factory: Optional[CacheFactory] = None):
    scopes = {
        "old": "user-library-read playlist-read-private playlist-read-collaborative user-follow-read",
        "new": "user-library-modify playlist-modify-private playlist-modify-public user-follow-modify",
    }
    sp_old = build_spotify_client(
        account=config.old_account,
        redirect_uri=config.redirect_uri,
        scope=scopes["old"],
        force_reauth=config.force_reauth,
        cache_factory=cache_factory,
    )
    sp_new = build_spotify_client(
        account=config.new_account,
        redirect_uri=config.redirect_uri,
        scope=scopes["new"],
        force_reauth=config.force_reauth,
        cache_factory=cache_factory,
    )
    return sp_old, sp_new


class DictCacheHandler(CacheHandler):
    def __init__(self, store: Dict[str, Any]):
        self.store = store

    def get_cached_token(self):
        return self.store.get("token_info")

    def save_token_to_cache(self, token_info):
        self.store["token_info"] = token_info

    def clear(self):
        self.store.clear()


_GLOBAL_TOKEN_CACHE: Dict[str, Dict[str, Any]] = {}


def transfer_saved_tracks(sp_old, sp_new, progress: Optional[ProgressCallback] = None) -> int:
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
        if progress:
            progress("saved_tracks", f"Fetched {len(track_uris)} saved tracks so far")

    # 2) Add them to new account’s saved tracks (in batches of 50)
    for i in range(0, len(track_uris), 50):
        batch = track_uris[i:i+50]
        sp_new.current_user_saved_tracks_add(tracks=batch)
        if progress:
            progress(
                "saved_tracks",
                f"Added {min(i+50, len(track_uris))}/{len(track_uris)} saved tracks to the new account"
            )
    print(f"Transferred {len(track_uris)} saved tracks")
    return len(track_uris)

def fetch_user_playlists(sp_old) -> List[dict]:
    playlists: List[dict] = []
    results = sp_old.current_user_playlists(limit=50)
    while results:
        for pl in results["items"]:
            playlists.append(
                {
                    "id": pl["id"],
                    "name": pl["name"],
                    "track_total": pl["tracks"]["total"],
                    "is_public": bool(pl.get("public", True)),
                    "description": pl.get("description") or "",
                }
            )
        if results["next"]:
            results = sp_old.next(results)
        else:
            results = None
    return playlists

def transfer_playlists(
    sp_old,
    sp_new,
    progress: Optional[ProgressCallback] = None,
    allowed_ids: Optional[set[str]] = None,
) -> List[PlaylistTransferSummary]:
    # 1) Get playlists from old account
    playlists = sp_old.current_user_playlists(limit=50)
    summaries: List[PlaylistTransferSummary] = []
    new_user_id = sp_new.current_user()['id']
    while playlists:
        for pl in playlists['items']:
            if allowed_ids is not None and pl['id'] not in allowed_ids:
                continue
            # create in new account
            new_pl = sp_new.user_playlist_create(
                user=new_user_id,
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
                if progress:
                    progress(
                        "playlists",
                        f"Added {min(i+100, len(track_uris))}/{len(track_uris)} tracks to playlist '{pl['name']}'"
                    )
            print(f"  — Added {len(track_uris)} tracks to {new_pl['name']}")
            summaries.append(PlaylistTransferSummary(
                name=pl['name'],
                track_count=len(track_uris),
                new_playlist_id=new_pl['id'],
            ))
            if progress:
                progress("playlists", f"Finished playlist '{pl['name']}' with {len(track_uris)} tracks")
        if playlists['next']:
            playlists = sp_old.next(playlists)
        else:
            playlists = None
    return summaries

def transfer_followed_artists(sp_old, sp_new, progress: Optional[ProgressCallback] = None) -> int:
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
        if progress:
            progress("artists", f"Collected {len(artist_ids)} followed artists so far")

    # Follow artists in new account (in batches of up to 50)
    for i in range(0, len(artist_ids), 50):
        sp_new.user_follow_artists(artist_ids[i:i+50])
        if progress:
            progress(
                "artists",
                f"Followed {min(i+50, len(artist_ids))}/{len(artist_ids)} artists in the new account"
            )
    print(f"Followed {len(artist_ids)} artists in new account")
    return len(artist_ids)

def run_transfer(
    sp_old,
    sp_new,
    *,
    include_playlists: bool = True,
    include_artists: bool = True,
    playlist_allowlist: Optional[Sequence[str]] = None,
    progress: Optional[ProgressCallback] = None,
) -> TransferSummary:
    summary = TransferSummary(saved_tracks=0)

    def emit(section: str, message: str):
        entry = {"section": section, "message": message}
        summary.logs.append(entry)
        if progress:
            progress(section, message)

    summary.saved_tracks = transfer_saved_tracks(sp_old, sp_new, emit)
    allowed_ids: Optional[set[str]] = None
    if playlist_allowlist is not None:
        allowed_ids = set(playlist_allowlist)

    if include_playlists:
        if allowed_ids is not None and not allowed_ids:
            emit("playlists", "Playlist transfer skipped — no playlists were selected")
        else:
            summary.playlists = transfer_playlists(sp_old, sp_new, emit, allowed_ids=allowed_ids)
    else:
        emit("playlists", "Playlist transfer skipped (not selected)")
    if include_artists:
        summary.artists_followed = transfer_followed_artists(sp_old, sp_new, emit)
    else:
        emit("artists", "Artist follow step skipped (not selected)")
    return summary


def run_transfer_from_env():
    config = load_config_from_env()
    sp_old, sp_new = init_clients(config)
    print(sp_old.current_user()['display_name'])
    print(sp_new.current_user()['display_name'])
    summary = run_transfer(
        sp_old,
        sp_new,
        include_playlists=config.transfer_playlists,
        include_artists=config.follow_artists,
        playlist_allowlist=None,
        progress=lambda section, message: print(f"[{section}] {message}"),
    )
    print(
        f"Done! Saved tracks: {summary.saved_tracks}, "
        f"Playlists: {summary.total_playlists} ({summary.total_playlist_tracks} tracks), "
        f"Artists followed: {summary.artists_followed}"
    )


if __name__ == "__main__":
    run_transfer_from_env()
