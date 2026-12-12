import os
import time

from upnp_scrobbler.listenbrainz import (
    build_listen,
    build_track_metadata,
    submit_now_playing,
    submit_scrobble,
    validate_token,
)


def test_payloads():
    metadata: dict = build_track_metadata(
        artist="Artist",
        title="Title",
        album="Album",
        duration=123.456)
    assert metadata["artist_name"] == "Artist"
    assert metadata["track_name"] == "Title"
    assert metadata["release_name"] == "Album"
    assert metadata["additional_info"]["duration_ms"] == 123456
    assert metadata["additional_info"]["submission_client"] == "upnp-scrobbler"

    listen: dict = build_listen(
        artist="Artist",
        title="Title",
        timestamp=1700000000)
    assert listen["listened_at"] == 1700000000
    assert "track_metadata" in listen

    # a playing_now listen must not have listened_at
    playing_now: dict = build_listen(artist="Artist", title="Title")
    assert "listened_at" not in playing_now

    # album, duration and timestamp are optional
    minimal: dict = build_listen(artist="Artist", title="Title")
    assert "release_name" not in minimal["track_metadata"]
    assert "duration_ms" not in minimal["track_metadata"]["additional_info"]


def test_live():
    """Submit a now playing and a listen. Requires LISTENBRAINZ_USER_TOKEN and LISTENBRAINZ_TEST_LIVE set."""
    artist: str = os.getenv("LISTENBRAINZ_TEST_ARTIST", "upnp-scrobbler")
    title: str = os.getenv("LISTENBRAINZ_TEST_TITLE", "ListenBrainz test")
    print(f"Token valid: [{validate_token()}]")
    print(f"Now playing: [{submit_now_playing(artist=artist, title=title, album='test album', duration=120)}]")
    time.sleep(1)
    print(f"Scrobble: [{submit_scrobble(artist=artist, title=title, album='test album', duration=120, timestamp=int(time.time()))}]")


if __name__ == "__main__":
    test_payloads()
    if os.getenv("LISTENBRAINZ_TEST_LIVE"):
        test_live()
    print("Everything passed")
