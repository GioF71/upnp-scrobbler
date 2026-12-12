import config
import constants
import requests
from util import print

SUBMISSION_CLIENT: str = constants.Constants.APP_NAME.value
SUBMISSION_CLIENT_VERSION: str = "0.1.0"
SUBMIT_LISTENS_PATH: str = "/1/submit-listens"
VALIDATE_TOKEN_PATH: str = "/1/validate-token"
REQUEST_TIMEOUT_SEC: int = 15


def get_api_url() -> str:
    api_url: str = config.get_listenbrainz_api_url()
    if not api_url:
        api_url = constants.DEFAULT_LISTENBRAINZ_API_URL
    return api_url.rstrip("/")


def get_token() -> str:
    return config.get_listenbrainz_token()


def build_track_metadata(
        artist: str,
        title: str,
        album: str | None = None,
        duration: float | None = None) -> dict:
    track_metadata: dict = {
        "artist_name": artist,
        "track_name": title}
    if album:
        track_metadata["release_name"] = album
    additional_info: dict = {
        "submission_client": SUBMISSION_CLIENT,
        "submission_client_version": SUBMISSION_CLIENT_VERSION}
    if duration:
        # ListenBrainz expects the duration in milliseconds
        additional_info["duration_ms"] = int(float(duration) * 1000.0)
    track_metadata["additional_info"] = additional_info
    return track_metadata


def build_listen(
        artist: str,
        title: str,
        album: str | None = None,
        duration: float | None = None,
        timestamp: float | None = None) -> dict:
    listen: dict = {
        "track_metadata": build_track_metadata(
            artist=artist,
            title=title,
            album=album,
            duration=duration)}
    # a listen in "playing_now" mode must not have a timestamp:
    # only set it when one is provided.
    if timestamp is not None:
        listen["listened_at"] = int(timestamp)
    return listen


def submit_scrobble(
        artist: str,
        title: str,
        album: str | None = None,
        duration: float | None = None,
        timestamp: float | None = None) -> bool:
    listen: dict = build_listen(
        artist=artist,
        title=title,
        album=album,
        duration=duration,
        timestamp=timestamp)
    return submit_listens(listen_type="single", listens=[listen])


def submit_now_playing(
        artist: str,
        title: str,
        album: str | None = None,
        duration: float | None = None) -> bool:
    listen: dict = build_listen(
        artist=artist,
        title=title,
        album=album,
        duration=duration,
        timestamp=None)
    return submit_listens(listen_type="playing_now", listens=[listen])


def submit_listens(
        listen_type: str,
        listens: list[dict],
        token: str | None = None) -> bool:
    if not listens:
        print(f"listenbrainz submit [{listen_type}] no listens to submit")
        return False
    listen: dict
    for listen in listens:
        track_metadata: dict = listen.get("track_metadata", {})
        if not track_metadata.get("artist_name") or not track_metadata.get("track_name"):
            print(f"listenbrainz submit [{listen_type}] missing artist or title, cannot submit")
            return False
    token = token if token else get_token()
    if not token:
        print(f"listenbrainz submit [{listen_type}] cannot submit because ListenBrainz is not configured")
        return False
    url: str = f"{get_api_url()}{SUBMIT_LISTENS_PATH}"
    body: dict = {
        "listen_type": listen_type,
        "payload": listens}
    try:
        response: requests.Response = requests.post(
            url=url,
            headers=__headers(token=token),
            json=body,
            timeout=REQUEST_TIMEOUT_SEC)
    except requests.RequestException as ex:
        print(f"listenbrainz submit [{listen_type}] failed due to [{type(ex)}] [{ex}]")
        return False
    if response.status_code == 200:
        print(f"listenbrainz submit [{listen_type}] accepted for [{len(listens)}] listen(s)")
        return True
    print(f"listenbrainz submit [{listen_type}] failed with "
          f"status [{response.status_code}] and body [{response.text}]")
    return False


def validate_token(token: str | None = None) -> bool | None:
    """Check the user token against ListenBrainz. Returns None if the check could not be performed."""
    token = token if token else get_token()
    if not token:
        print("listenbrainz validate_token no token available")
        return None
    url: str = f"{get_api_url()}{VALIDATE_TOKEN_PATH}"
    try:
        response: requests.Response = requests.get(
            url=url,
            headers=__headers(token=token),
            timeout=REQUEST_TIMEOUT_SEC)
    except requests.RequestException as ex:
        print(f"listenbrainz validate_token failed due to [{type(ex)}] [{ex}]")
        return None
    if response.status_code != 200:
        print(f"listenbrainz validate_token failed with "
              f"status [{response.status_code}] and body [{response.text}]")
        return None
    try:
        result: dict = response.json()
    except ValueError as ex:
        print(f"listenbrainz validate_token cannot parse response due to [{type(ex)}] [{ex}]")
        return None
    valid: bool = result.get("valid", False)
    if valid:
        print(f"listenbrainz token is valid for user [{result.get('user_name')}]")
    else:
        print(f"listenbrainz token is invalid: [{result.get('message')}]")
    return valid


def __headers(token: str) -> dict:
    return {
        "Authorization": f"Token {token}",
        "Content-Type": "application/json"}
