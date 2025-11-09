import os
import json
import queue
import threading
from typing import Dict, Tuple, List
from uuid import uuid4

from flask import Flask, render_template, request, session, Response, stream_with_context, jsonify
from dotenv import load_dotenv

from transfer import (
    SpotifyAccountConfig,
    TransferConfig,
    init_clients,
    run_transfer,
    TransferSummary,
    fetch_user_playlists,
    PlaylistTransferSummary,
    DictCacheHandler,
)
import sys

sys.path.insert(0, os.path.dirname(__file__))

def create_app() -> Flask:
    load_dotenv()

    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "dev-secret-key")
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    token_cache_store: Dict[str, Dict[str, Dict]] = {}

    def default_form_values() -> Dict[str, str]:
        return {
            "client_id_old": os.getenv("SPOTIFY_CLIENT_ID_OLD", ""),
            "client_secret_old": os.getenv("SPOTIFY_CLIENT_SECRET_OLD", ""),
            "client_id_new": os.getenv("SPOTIFY_CLIENT_ID_NEW", ""),
            "client_secret_new": os.getenv("SPOTIFY_CLIENT_SECRET_NEW", ""),
            "redirect_uri": os.getenv("SPOTIFY_REDIRECT_URI", ""),
            "force_reauth": "on",
            "transfer_playlists": "on",
            "follow_artists": "on",
        }

    def extract_form_values() -> Tuple[Dict[str, str], Dict[str, bool]]:
        form = {**default_form_values()}
        form.update({key: request.form.get(key, "").strip() for key in form})
        toggles = {
            "force_reauth": request.form.get("force_reauth") == "on",
            "transfer_playlists": request.form.get("transfer_playlists") == "on",
            "follow_artists": request.form.get("follow_artists") == "on",
        }
        for key, enabled in toggles.items():
            form[key] = "on" if enabled else ""
        return form, toggles

    def ensure_token_session_id() -> str:
        token_session_id = session.get("token_session_id")
        if not token_session_id:
            token_session_id = uuid4().hex
            session["token_session_id"] = token_session_id
            session.modified = True
        return token_session_id

    def build_session_cache_factory():
        token_session_id = ensure_token_session_id()

        def factory(cache_suffix: str):
            store = token_cache_store.setdefault(token_session_id, {})
            account_store = store.setdefault(cache_suffix, {})
            return DictCacheHandler(account_store)

        return factory

    def serialize_summary(summary: TransferSummary) -> Dict:
        return {
            "saved_tracks": summary.saved_tracks,
            "artists_followed": summary.artists_followed,
            "playlists": [
                {
                    "name": pl.name,
                    "track_count": pl.track_count,
                    "new_playlist_id": pl.new_playlist_id,
                }
                for pl in summary.playlists
            ],
            "logs": summary.logs,
        }

    def hydrate_summary(data: Dict | None) -> TransferSummary | None:
        if not data:
            return None
        playlists = [
            PlaylistTransferSummary(
                name=pl.get("name", ""),
                track_count=pl.get("track_count", 0),
                new_playlist_id=pl.get("new_playlist_id", ""),
            )
            for pl in data.get("playlists", [])
        ]
        return TransferSummary(
            saved_tracks=data.get("saved_tracks", 0),
            playlists=playlists,
            artists_followed=data.get("artists_followed", 0),
            logs=data.get("logs", []),
        )

    @app.route("/", methods=["GET", "POST"])
    def index():
        message = None
        message_type = "info"
        form_values = default_form_values()
        summary_data = session.pop("last_summary", None)
        summary = hydrate_summary(summary_data)
        playlist_choices: list[dict] | None = None
        selected_playlist_ids: list[str] = session.pop("last_selected_playlists", [])
        pending_selection = False
        form_stage = "credentials"
        force_reauth_applied = False

        if request.method == "POST":
            form_stage = request.form.get("form_stage", "credentials")
            selected_playlist_ids = request.form.getlist("playlist_ids")
            force_reauth_applied = request.form.get("force_reauth_applied") == "1"
            form_values, toggles = extract_form_values()
            optional_fields = {"force_reauth", "transfer_playlists", "follow_artists"}
            missing = [
                label for label, value in form_values.items()
                if label not in optional_fields and not value
            ]
            if missing:
                message = f"Missing required fields: {', '.join(missing)}"
                message_type = "error"
            else:
                cache_factory = build_session_cache_factory()
                effective_force_reauth = toggles["force_reauth"] and not force_reauth_applied
                config = TransferConfig(
                    old_account=SpotifyAccountConfig(
                        client_id=form_values["client_id_old"],
                        client_secret=form_values["client_secret_old"],
                        cache_suffix="old",
                    ),
                    new_account=SpotifyAccountConfig(
                        client_id=form_values["client_id_new"],
                        client_secret=form_values["client_secret_new"],
                        cache_suffix="new",
                    ),
                    redirect_uri=form_values["redirect_uri"],
                    force_reauth=effective_force_reauth,
                    transfer_playlists=toggles["transfer_playlists"],
                    follow_artists=toggles["follow_artists"],
                )
                try:
                    sp_old, sp_new = init_clients(config, cache_factory=cache_factory)
                    force_reauth_applied = force_reauth_applied or toggles["force_reauth"]
                    old_user = sp_old.current_user()
                    new_user = sp_new.current_user()

                    def progress(section: str, detail: str):
                        # Hook for future real-time updates (no-op placeholder).
                        return

                    if config.transfer_playlists and form_stage == "credentials":
                        playlist_choices = fetch_user_playlists(sp_old)
                        if playlist_choices:
                            pending_selection = True
                            form_stage = "select_playlists"
                            selected_playlist_ids = [item["id"] for item in playlist_choices]
                            message = (
                                "Select the playlists you want to transfer, then confirm to start the migration."
                            )
                            message_type = "info"
                            return render_template(
                                "index.html",
                                form=form_values,
                                message=message,
                                message_type=message_type,
                                summary=None,
                                playlist_choices=playlist_choices,
                                selected_playlists=selected_playlist_ids,
                                pending_selection=pending_selection,
                                form_stage=form_stage,
                                force_reauth_applied=force_reauth_applied,
                            )

                    playlist_allowlist = (
                        selected_playlist_ids if (config.transfer_playlists and selected_playlist_ids) else None
                    )
                    summary = run_transfer(
                        sp_old,
                        sp_new,
                        include_playlists=config.transfer_playlists,
                        include_artists=config.follow_artists,
                        playlist_allowlist=playlist_allowlist,
                        progress=progress,
                    )
                    message = (
                        "Transfer complete: "
                        f"{old_user.get('display_name', 'Old Account')} → "
                        f"{new_user.get('display_name', 'New Account')}."
                    )
                    message_type = "success"
                    form_stage = "credentials"
                except Exception as exc:  # pragma: no cover - surface for user feedback
                    message = f"Transfer failed: {exc}"
                    message_type = "error"

        if not pending_selection:
            form_stage = "credentials"
            force_reauth_applied = False

        return render_template(
            "index.html",
            form=form_values,
            message=message,
            message_type=message_type,
            summary=summary,
            playlist_choices=playlist_choices,
            selected_playlists=selected_playlist_ids,
            pending_selection=pending_selection,
            form_stage=form_stage,
            force_reauth_applied=force_reauth_applied,
        )

    @app.post("/run-transfer")
    def run_transfer_stream():
        form_values, toggles = extract_form_values()
        optional_fields = {"force_reauth", "transfer_playlists", "follow_artists"}
        missing = [
            label for label, value in form_values.items()
            if label not in optional_fields and not value
        ]
        if missing:
            return jsonify({"error": f"Missing required fields: {', '.join(missing)}"}), 400

        selected_playlist_ids = request.form.getlist("playlist_ids")
        if toggles["transfer_playlists"] and not selected_playlist_ids:
            return jsonify({"error": "Select at least one playlist to transfer."}), 400

        force_reauth_applied = request.form.get("force_reauth_applied") == "1"
        effective_force_reauth = toggles["force_reauth"] and not force_reauth_applied
        cache_factory = build_session_cache_factory()

        config = TransferConfig(
            old_account=SpotifyAccountConfig(
                client_id=form_values["client_id_old"],
                client_secret=form_values["client_secret_old"],
                cache_suffix="old",
            ),
            new_account=SpotifyAccountConfig(
                client_id=form_values["client_id_new"],
                client_secret=form_values["client_secret_new"],
                cache_suffix="new",
            ),
            redirect_uri=form_values["redirect_uri"],
            force_reauth=effective_force_reauth,
            transfer_playlists=toggles["transfer_playlists"],
            follow_artists=toggles["follow_artists"],
        )

        playlist_allowlist = selected_playlist_ids if toggles["transfer_playlists"] else None

        def event_stream():
            evt_queue: queue.Queue[Tuple[str, Dict]] = queue.Queue()

            def progress(section: str, detail: str):
                evt_queue.put(("progress", {"section": section, "detail": detail}))

            def worker():
                try:
                    sp_old, sp_new = init_clients(config, cache_factory=cache_factory)
                    old_user = sp_old.current_user()
                    new_user = sp_new.current_user()
                    evt_queue.put(("info", {
                        "old_user": old_user.get("display_name", "Old Account"),
                        "new_user": new_user.get("display_name", "New Account"),
                    }))
                    summary = run_transfer(
                        sp_old,
                        sp_new,
                        include_playlists=config.transfer_playlists,
                        include_artists=config.follow_artists,
                        playlist_allowlist=playlist_allowlist,
                        progress=progress,
                    )
                    evt_queue.put(("summary", serialize_summary(summary)))
                except Exception as exc:  # pragma: no cover
                    evt_queue.put(("error", {"message": str(exc)}))
                finally:
                    evt_queue.put(("done", {}))

            threading.Thread(target=worker, daemon=True).start()

            def format_event(payload: Dict) -> str:
                return f"data: {json.dumps(payload)}\n\n"

            progress_value = 5
            yield format_event({
                "type": "status",
                "message": "Initializing transfer...",
                "progress": progress_value,
            })

            while True:
                event_type, payload = evt_queue.get()
                if event_type == "progress":
                    progress_value = min(97, progress_value + 2)
                    yield format_event({
                        "type": "progress",
                        "section": payload["section"],
                        "message": payload["detail"],
                        "progress": progress_value,
                    })
                elif event_type == "info":
                    yield format_event({
                        "type": "info",
                        **payload,
                    })
                elif event_type == "summary":
                    session["last_summary"] = payload
                    if playlist_allowlist:
                        session["last_selected_playlists"] = list(playlist_allowlist)
                    else:
                        session.pop("last_selected_playlists", None)
                    session.modified = True
                    progress_value = 100
                    yield format_event({
                        "type": "complete",
                        "progress": progress_value,
                        "message": "Transfer complete.",
                    })
                elif event_type == "error":
                    yield format_event({
                        "type": "error",
                        "message": payload.get("message", "Transfer failed."),
                    })
                elif event_type == "done":
                    break

        return Response(
            stream_with_context(event_stream()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=True, port=int(os.getenv("PORT", 5050)))
