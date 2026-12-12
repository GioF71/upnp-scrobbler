#!/usr/bin/python3
# pylint: disable=invalid-name

import asyncio
import datetime
import json
import os
import random
import string
import time
import webbrowser
from collections.abc import Callable, Sequence

import config
import constants
import listenbrainz
import pylast
import scanner
import xmltodict
from async_upnp_client.aiohttp import AiohttpNotifyServer, AiohttpRequester
from async_upnp_client.client import (
    UpnpDevice,
    UpnpRequester,
    UpnpService,
    UpnpStateVariable,
)
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.const import DeviceInfo
from async_upnp_client.exceptions import UpnpConnectionError, UpnpResponseError
from async_upnp_client.profiles.dlna import dlna_handle_notify_last_change
from async_upnp_client.utils import get_local_ip
from event_name import EventName
from player_state import PlayerState, get_player_state
from song import Song, copy_song, same_song
from subsonic import (
    ScrobblerSubsonicConfiguration,
    get_single_subsonic_config,
    get_subsonic_config_keys,
)
from subsonic import find_song as find_subsonic_song
from subsonic import get_song_by_id as get_subsonic_song_by_id
from subsonic import get_song_id as get_subsonic_song_id
from subsonic import scrobble_song as scrobble_subsonic_song
from subsonic_connector.song import Song as SubsonicSong
from util import duration_str_to_sec, get_ip, print

key_title: str = "dc:title"
key_subtitle: str = "dc:subtitle"
key_artist: str = "upnp:artist"
key_album: str = "upnp:album"
key_duration: tuple[str, str] = ["res", "@duration"]

g_previous_song: Song = None
g_current_song: Song = None
g_last_scrobbled: Song = None

g_items: dict = {}

g_event_handler = None
g_player_state: PlayerState = PlayerState.UNKNOWN


async def create_device(description_url: str) -> UpnpDevice:
    """Create UpnpDevice."""
    timeout: int = 60
    non_strict: bool = True
    requester: UpnpRequester = AiohttpRequester(timeout)
    factory: UpnpFactory = UpnpFactory(requester, non_strict=non_strict)
    return await factory.async_create_device(description_url)


def service_from_device(
        device: UpnpDevice,
        service_name: str) -> UpnpService | None:
    """Get UpnpService from UpnpDevice by name or part or abbreviation."""
    for service in device.all_services:
        part = service.service_id.split(":")[-1]
        abbr = "".join([c for c in part if c.isupper()])
        if service_name in (service.service_type, part, abbr):
            return service
    return None


def song_to_short_string(song: Song) -> str:
    if song:
        return (f"Song [{song.title}] from [{song.album}] by [{song.artist}] "
                f"TrackUri avail [{song.track_uri is not None}] "
                f"AvTransportUri avail [{song.av_transport_uri is not None}]")
    else:
        return "<NO_DATA>"


def song_to_string(song: Song) -> str:
    if song:
        return (f"Song [{song.title}] from [{song.album}] by [{song.artist}] "
                f"Duration [{song.duration}] "
                f"PlaybackStart [{song.playback_start}] "
                f"Subtitle [{song.subtitle}] "
                f"TrackUri [{song.track_uri}] "
                f"AvTransportUri [{song.av_transport_uri}]")
    else:
        return "<NO_DATA>"


def maybe_scrobble(current_song: Song) -> bool:
    global g_last_scrobbled
    if g_last_scrobbled and same_song(current_song, g_last_scrobbled):
        # too close in time?
        delta: float = current_song.playback_start - g_last_scrobbled.playback_start
        if delta < config.get_minimum_delta():
            print("Requesting a new scrobble for the same song again too early, not scrobbling")
            return False
    if execute_scrobble(current_song):
        g_last_scrobbled = copy_song(current_song)
        return True
    return False


def execute_scrobble(current_song: Song) -> bool:
    now: float = time.time()
    # if we have no duration, we assume 4 m, so we scrobble at 2 minutes
    song_duration: float = current_song.duration if current_song.duration else float(120)
    duration_estimated: bool = current_song.duration is None
    elapsed: float = now - current_song.playback_start
    over_threshold: bool = elapsed >= config.get_duration_threshold()
    over_half: bool = elapsed >= (song_duration / 2.0)
    print(f"execute_scrobble for "
          f"[{song_to_short_string(current_song)}] "
          f"duration [{song_duration}] "
          # f"now [{now}] "
          # f"playback_start [{current_song.playback_start}] -> "
          f"elapsed [{elapsed}] "
          f"over_threshold [{over_threshold}] over_half [{over_half}]")
    if over_threshold or over_half:
        print(f"execute_scrobble we can scrobble [{song_to_short_string(current_song)}] "
              f"elapsed [{elapsed:.2f}] "
              f"duration [{song_duration:.2f}] "
              f"threshold [{config.get_duration_threshold()}] "
              f"over_threshold [{over_threshold}] "
              f"over_half [{over_half}]")
        scrobble_provider_count: int = 0
        if config.is_last_fm_configured():
            if last_fm_scrobble(current_song=current_song):
                scrobble_provider_count += 1
        else:
            print("execute_scrobble not scrobbling to LAST.fm because it is not configured")
        if config.is_listenbrainz_configured():
            if listenbrainz_scrobble(current_song=current_song):
                scrobble_provider_count += 1
        else:
            print("execute_scrobble not scrobbling to ListenBrainz because it is not configured")
        ss_cnt: int = subsonic_scrobble(
            current_song=current_song,
            submission=True)
        scrobble_provider_count += ss_cnt
        if scrobble_provider_count > 0:
            print(f"Scrobble success (provider count=[{scrobble_provider_count}]) "
                  f"for [{song_to_short_string(current_song)}]")
            return True
        print(f"Scrobble failed (no provider accepted the scrobble) "
              f"for [{song_to_short_string(current_song)}]")
        return False
    else:
        print(f"execute_scrobble cannot scrobble [{current_song.title}] "
              f"from [{current_song.album}] "
              f"by [{current_song.artist}], "
              f"elapsed: [{elapsed:.2f}] "
              f"duration: [{song_duration:.2f}] "
              f"estimated [{duration_estimated}] "
              f"over_threshold [{over_threshold}] "
              f"over_half [{over_half}]")
        return False


def create_last_fm_network() -> pylast.LastFMNetwork:
    if not config.is_last_fm_configured():
        print("create_last_fm_network LAST.fm is not configured")
        return None
    last_fm_key: str = os.getenv("LAST_FM_API_KEY")
    last_fm_secret: str = os.getenv("LAST_FM_SHARED_SECRET")
    last_fm_username: str = os.getenv("LAST_FM_USERNAME")
    last_fm_password_hash: str = os.getenv("LAST_FM_PASSWORD_HASH")
    last_fm_password: str = os.getenv("LAST_FM_PASSWORD")
    if last_fm_key and last_fm_secret and last_fm_username and (last_fm_password_hash or last_fm_password):
        return create_last_fm_network_legacy(
            last_fm_key=last_fm_key,
            last_fm_secret=last_fm_secret,
            last_fm_username=last_fm_username,
            last_fm_password_hash=last_fm_password_hash,
            last_fm_password=last_fm_password)
    elif last_fm_key and last_fm_secret:
        # create a new or use existing session key.
        return create_last_fm_network_session_key(
            last_fm_key=last_fm_key,
            last_fm_secret=last_fm_secret)
    else:
        # cannot enable last.fm
        # should be allowed only if last.fm is disabled
        return None


def get_last_fm_session_key_file_name() -> str:
    return os.path.join(
        config.get_app_config_dir(),
        constants.Constants.LAST_FM_CONFIG_DIR_NAME.value,
        constants.Constants.LAST_FM_SESSION_KEY.value)


def create_last_fm_network_session_key(
        last_fm_key: str,
        last_fm_secret: str) -> pylast.LastFMNetwork:
    session_key_dir = os.path.join(
        config.get_app_config_dir(),
        constants.Constants.LAST_FM_CONFIG_DIR_NAME.value)
    os.makedirs(name=session_key_dir, exist_ok=True)
    session_key_file_name = get_last_fm_session_key_file_name()
    network: pylast.LastFMNetwork = pylast.LastFMNetwork(last_fm_key, last_fm_secret)
    # TODO can we allow to dump key and secret?
    # print(f"Last.FM key [{last_fm_key}] secret [{last_fm_secret}]")
    session_key_file_exists: bool = os.path.exists(session_key_file_name)
    # can we validate the LAST.fm connection?
    if not session_key_file_exists:
        print(f"LAST.fm session file does not exist at path [{session_key_file_name}]")
        skg: pylast.SessionKeyGenerator = pylast.SessionKeyGenerator(network)
        url = skg.get_web_auth_url()
        print(f"Please authorize this script to access your account: {url}\n")
        webbrowser.open(url)
        while True:
            try:
                session_key = skg.get_web_auth_session_key(url)
                with open(session_key_file_name, "w") as f:
                    print(f"Saving LAST.fm session file at path [{session_key_file_name}]")
                    f.write(session_key)
                break
            except pylast.WSError as ex:
                if int(ex.get_id()) == 14:
                    # dump the unexpected error
                    # print(f"LAST.fm authorization failed [{type(ex)}] [{ex.get_id()}] [{ex}]")
                    # keep going!
                    pass
                else:
                    print(f"LAST.fm authorization failed [{type(ex)}] id [{ex.get_id()}] [{ex}]")
                time.sleep(1)
            except Exception as genericEx:  # noqa: BLE001
                print(f"LAST.fm authorization failed (generic exception) [{type(genericEx)}] [{genericEx}]")
                time.sleep(1)
    else:
        with open(session_key_file_name) as session_key_file:
            session_key = session_key_file.read()
    network.session_key = session_key
    return network


def create_last_fm_network_legacy(
        last_fm_key: str,
        last_fm_secret: str,
        last_fm_username: str,
        last_fm_password_hash: str | None = None,
        last_fm_password: str | None = None) -> pylast.LastFMNetwork:
    if not last_fm_password_hash and not last_fm_password:
        raise ValueError("One between last_fm_password_hash and last_fm_password must be provided")
    if not last_fm_password_hash:
        # try cleartext, not recommended
        last_fm_password_hash = pylast.md5(last_fm_password)
    network: pylast.LastFMNetwork = pylast.LastFMNetwork(
        api_key=last_fm_key,
        api_secret=last_fm_secret,
        username=last_fm_username,
        password_hash=last_fm_password_hash)
    return network


def do_update_now_playing(current_song: Song):
    if config.is_last_fm_configured():
        last_fm_now_playing(current_song)
    else:
        print("do_update_now_playing not updating now playing on LAST.fm because it not configured")
    if config.is_listenbrainz_configured():
        listenbrainz_now_playing(current_song)
    else:
        print("do_update_now_playing not updating now playing on ListenBrainz because it is not configured")
    subsonic_scrobble(
        current_song=current_song,
        submission=False)


def last_fm_now_playing(current_song: Song):
    if not config.is_last_fm_configured():
        print("last_fm_now_playing cannot update now playing on LAST.fm because it is not configured")
        return
    try:
        network: pylast.LastFMNetwork = create_last_fm_network()
        artist: str = get_first_artist(current_song.artist)
        duration: int = int(current_song.duration) if current_song.duration else None
        print(f"last_fm_now_playing for [{current_song.title}] "
              f"from [{current_song.album}] "
              f"by [{artist}] "
              f"[{duration}] sec ...")
        network.update_now_playing(
            artist=artist,
            title=current_song.title,
            album=current_song.album,
            duration=duration)
    except Exception as ex:  # noqa: BLE001
        print(f"last_fm_now_playing failed due to [{type(ex)}] [{ex}]")


def listenbrainz_now_playing(current_song: Song) -> bool:
    if not config.is_listenbrainz_configured():
        print("listenbrainz_now_playing cannot update now playing because ListenBrainz is not configured")
        return False
    duration: int = int(current_song.duration) if current_song.duration else None
    print(f"listenbrainz_now_playing for [{current_song.title}] "
          f"from [{current_song.album}] "
          f"by [{current_song.artist}] "
          f"[{duration}] sec ...")
    return listenbrainz.submit_now_playing(
        artist=current_song.artist,
        title=current_song.title,
        album=current_song.album,
        duration=duration)


def last_fm_scrobble(current_song: Song) -> bool:
    if not config.is_last_fm_configured():
        print("last_fm_scrobble: cannot scrobble because LAST.fm is not configured")
        return False
    try:
        network: pylast.LastFMNetwork = create_last_fm_network()
        unix_timestamp: int = int(time.mktime(datetime.datetime.now().timetuple()))
        artist: str = get_first_artist(current_song.artist)
        duration: int = int(current_song.duration) if current_song.duration else None
        print(f"last_fm_scrobble for [{current_song.title}] "
              f"from [{current_song.album}] "
              f"by [{artist}] "
              f"[{duration}] sec ...")
        network.scrobble(
            artist=artist,
            title=current_song.title,
            album=current_song.album,
            duration=duration,
            timestamp=unix_timestamp)
        return True
    except Exception as ex:  # noqa: BLE001
        print(f"last_fm_scrobble failed due to [{type(ex)}] [{ex}]")
        return False


def listenbrainz_scrobble(current_song: Song) -> bool:
    if not config.is_listenbrainz_configured():
        print("listenbrainz_scrobble: cannot scrobble because ListenBrainz is not configured")
        return False
    # ListenBrainz expects listened_at to be the playback start time
    unix_timestamp: int = (int(current_song.playback_start)
                           if current_song.playback_start
                           else int(time.time()))
    duration: int = int(current_song.duration) if current_song.duration else None
    print(f"listenbrainz_scrobble for [{current_song.title}] "
          f"from [{current_song.album}] "
          f"by [{current_song.artist}] "
          f"[{duration}] sec, listened_at [{unix_timestamp}] ...")
    return listenbrainz.submit_scrobble(
        artist=current_song.artist,
        title=current_song.title,
        album=current_song.album,
        duration=duration,
        timestamp=unix_timestamp)


def subsonic_scrobble(current_song: Song, submission: bool = True) -> int:
    if (current_song.av_transport_uri is None and
            current_song.track_uri is None):
        print("subsonic_scrobble no uri is available for song.")
    scrobble_type: str = "submission" if submission else "now playing"
    ss_cnt: int = 0
    uri: str = current_song.av_transport_uri if current_song.av_transport_uri else current_song.track_uri
    subsonic_key: str
    for subsonic_key in get_subsonic_config_keys():
        config: ScrobblerSubsonicConfiguration = get_single_subsonic_config(subsonic_key=subsonic_key)
        # is it a now playing (submission=False)?
        # if so, now playing must be enabled on the current subsonic server in order to go on
        if not submission and not config.enable_now_playing:
            # print(f"subsonic_scrobble subsonic_key [{subsonic_key}] "
            #       f"now playing not enabled, skipping")
            continue
        subsonic_song_id: str = get_subsonic_song_id(uri=uri, config=config) if uri else None
        if not subsonic_song_id:
            print(f"subsonic_scrobble subsonic_key [{subsonic_key}] "
                  f"cannot get a song_id for uri [{uri}]")
            # continue
        # if we have a subsonic song id we try to load that long.
        subsonic_song: SubsonicSong = (get_subsonic_song_by_id(
                                       song_id=subsonic_song_id,
                                       config=config)
                                       if subsonic_song_id else None)
        # report if we did not find the song
        if subsonic_song_id and not subsonic_song:
            print(f"subsonic_scrobble subsonic_key [{subsonic_key}] "
                  f"cannot get a song for song_id [{subsonic_song_id}] -> "
                  f"might belong to a different server")
        # if we have loaded the song we need the title to match, otherwise we reset subsonic_song
        if subsonic_song and subsonic_song.getTitle().lower() != current_song.title.lower():
            print(f"subsonic_scrobble found song [{subsonic_song.getId()}] on [{subsonic_key}] but "
                  f"song title [{subsonic_song.getTitle()}] "
                  f"does not match [{current_song.title}] "
                  "the song might belong to a different server")
            subsonic_song = None
        # if we didn't find the song yet and this is a submission,
        # we can try and see if the song is available on the server
        if not subsonic_song and (submission and config.allow_match):
            # find_subsonic_song executes all matching
            print(f"subsonic_scrobble [{scrobble_type}] on [{subsonic_key}] -> no song_id, trying to match song ...")
            subsonic_song = find_subsonic_song(
                config=config,
                song_title=current_song.title,
                song_artist=current_song.artist,
                song_album=current_song.album)
            print(f"subsonic_scrobble [{scrobble_type}] on [{subsonic_key}] -> matched [{subsonic_song is not None}]")
        if subsonic_song:
            # we have a match somehow, so let's go for the scrobble.
            print(f"subsonic_scrobble found match for [{current_song.title}] "
                  f"from [{current_song.album}] "
                  f"by [{current_song.artist}] "
                  f"on [{subsonic_key}] -> "
                  f"song_id [{subsonic_song.getId()}]")
            scrobble_subsonic_song(
                song=subsonic_song,
                config=config,
                submission=submission)
            ss_cnt += 1
            print(f"subsonic_scrobble subsonic_key [{subsonic_key}] "
                  f"scrobbled song_id [{subsonic_song_id}] "
                  f"mode [{'Scrobble' if submission else 'Now Playing'}]")
        # else:
        #     print(f"subsonic_scrobble subsonic_key [{subsonic_key}] "
        #           f"found wrong song for [{subsonic_song_id}]: "
        #           f"title is [{subsonic_song.getTitle()}], should be [{current_song.title}]")
    return ss_cnt


def get_first_artist(artist: str) -> str:
    if not artist: return None
    artist_list: list[str] = artist.split(",")
    return artist_list[0] if artist_list and len(artist_list) > 0 else None


def metadata_to_new_current_song(items: dict[str, any], track_uri: str | None = None) -> Song:
    current_song: Song = Song()
    current_song.title = items.get(key_title)
    current_song.subtitle = items.get(key_subtitle)
    current_song.album = items.get(key_album)
    current_song.artist = items.get(key_artist)
    duration_str: str = (items[key_duration[0]][key_duration[1]]
                         if key_duration[0] in items and key_duration[1] in items[key_duration[0]]
                         else None)
    if duration_str: current_song.duration = duration_str_to_sec(duration_str)
    current_song.track_uri = track_uri
    return current_song


def on_playing(song: Song):
    update_now_playing: bool = config.get_enable_now_playing()
    # if song:
    #     song_info: str = (f"[{song.title}] from [{song.album}] "
    #                       f"by [{get_first_artist(song.artist)}]")
    #     print(f"Updating [now playing] [{'enabled' if update_now_playing else 'disabled'}] for song {song_info}")
    if update_now_playing and song:
        do_update_now_playing(song)


def get_in_dict(from_dict: dict[str, any], path: list[str]) -> any:
    curr_obj: dict[str, any] = from_dict
    curr_path: str
    for curr_path in path:
        if isinstance(curr_obj, dict) and curr_path in curr_obj:
            curr_obj = curr_obj[curr_path]
        else:
            return None
    return curr_obj


def get_player_state_from_last_change(last_change_data: str) -> str:
    lcd_dict: dict = xmltodict.parse(last_change_data)
    transport_state: str = (lcd_dict["Event"]["InstanceID"]["TransportState"]["@val"]
                            if "Event" in lcd_dict
                            and "InstanceID" in lcd_dict["Event"]
                            and "TransportState" in lcd_dict["Event"]["InstanceID"]
                            and "@val" in lcd_dict["Event"]["InstanceID"]["TransportState"]
                            else None)
    return transport_state


def get_items(event_name: str, event_value: any) -> any:
    item_path: list[str] = ["DIDL-Lite", "item"]
    parsed: dict[str, any]
    try:
        parsed = xmltodict.parse(event_value)
    except Exception as ex:  # noqa: BLE001
        print(f"get_items parse failed due to [{type(ex)}] [{ex}]")
        return None
    didl_lite = parsed.get(item_path[0]) or {}
    p_items = didl_lite.get(item_path[1])
    if p_items is None:
        msg: str = f"get_items event [{event_name}] -> no data."
        print(msg)
        raise ValueError(msg)
    if config.get_dump_upnp_data():
        # Print the entire mess
        print(f"get_items event_name [{event_name}] data:[{json.dumps(p_items, indent=4)}]")
    return p_items


def get_player_state_from_transport_state(sv_dict: dict[str, any]) -> PlayerState:
    if EventName.TRANSPORT_STATE.value in sv_dict:
        return get_player_state(sv_dict[EventName.TRANSPORT_STATE.value])
    else:
        return None


def service_variables_by_name(service_variables: Sequence[UpnpStateVariable]) -> dict[str, UpnpStateVariable]:
    result: dict[str, UpnpStateVariable] = {}
    for sv in service_variables:
        result[sv.name] = sv.value
    return result


def get_new_metadata(sv_dict: dict[str, any]) -> Song:
    has_current_track_meta_data: bool = EventName.CURRENT_TRACK_META_DATA.value in sv_dict
    has_av_transport_uri_meta_data: bool = EventName.AV_TRANSPORT_URI_META_DATA.value in sv_dict
    # get metadata
    metadata_key: str = None
    if has_current_track_meta_data:
        metadata_key = EventName.CURRENT_TRACK_META_DATA.value
    elif has_av_transport_uri_meta_data:
        metadata_key = EventName.AV_TRANSPORT_URI_META_DATA.value
    print(f"get_new_metadata metadata available: [{metadata_key is not None}]")
    incoming_metadata: Song = None
    if metadata_key:
        g_items = get_items(metadata_key, sv_dict[metadata_key])
        incoming_metadata = metadata_to_new_current_song(g_items) if g_items else None
        if incoming_metadata is None or incoming_metadata.is_empty():
            print("get_new_metadata incoming_metadata is missing or empty!")
            incoming_metadata = None
        return incoming_metadata if incoming_metadata else None


def display_player_state(state: PlayerState) -> str:
    return state.value if state else ''


class Subscription:

    def __init__(
            self,
            service_name: str,
            handler: Callable[[UpnpService, Sequence[UpnpStateVariable]], None],
            enabled: bool = False):
        self.__service_name: str = service_name
        self.__handler: Callable[[UpnpService, Sequence[UpnpStateVariable]], None] = handler
        self.__enabled: bool = enabled

    @property
    def enabled(self) -> bool:
        return self.__enabled

    @property
    def service_name(self) -> str:
        return self.__service_name

    @property
    def handler(self) -> Callable[[UpnpService, Sequence[UpnpStateVariable]], None]:
        return self.__handler


def on_valid_rendering_control_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_valid_rendering_control_event: Keys in event [{sv_dict.keys()}]")


def on_valid_qplay_control_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_valid_qplay_control_event: Keys in event [{sv_dict.keys()}]")


def on_valid_connection_manager_control_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_valid_connection_manager_control_event: Keys in event [{sv_dict.keys()}]")


def get_current_player_state(sv_dict: dict[str, any]) -> PlayerState:
    # first, we try TRANSPORT_STATE
    result: PlayerState = PlayerState.UNKNOWN
    if EventName.TRANSPORT_STATE.value in sv_dict:
        print(f"get_current_player_state trying to get PlayerState from [{EventName.TRANSPORT_STATE.value}] ...")
        result = get_player_state_from_transport_state(sv_dict)
    elif EventName.LAST_CHANGE.value in sv_dict:
        print(f"get_current_player_state trying to get PlayerState from [{EventName.LAST_CHANGE.value}] ...")
        transport_state: str = get_player_state_from_last_change(sv_dict[EventName.LAST_CHANGE.value])
        if transport_state:
            result = get_player_state(transport_state)
    return result


def on_valid_avtransport_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    global g_player_state
    global g_current_song
    global g_previous_song
    event_id_length: int = 8
    event_id = ''.join(random.choices(string.ascii_letters + string.digits, k=event_id_length))
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_valid_avtransport_event [{event_id}] keys [{sv_dict.keys()}]")
    # ignore some events ...
    if (EventName.NEXT_AV_TRANSPORT_URI.value in sv_dict and
        EventName.NEXT_AV_TRANSPORT_URI_META_DATA.value in sv_dict and
            len(sv_dict) == 2):
        # print(f"on_valid_avtransport_event keys [{sv_dict.keys()}]")
        return
    if (EventName.LAST_CHANGE.value in sv_dict and len(sv_dict) == 1):
        # print(f"on_valid_avtransport_event keys [{sv_dict.keys()}]")
        return
    if (EventName.CURRENT_TRACK_DURATION.value in sv_dict and len(sv_dict) == 1):
        # print(f"on_valid_avtransport_event keys [{sv_dict.keys()}] -> "
        #       f"[{sv_dict[EventName.CURRENT_TRACK_DURATION.value]}] -> "
        #       f"[{duration_str_to_sec(sv_dict[EventName.CURRENT_TRACK_DURATION.value])}]")
        # shall we do something with this?
        return
    # preserve previous player state
    previous_player_state: PlayerState = g_player_state
    # see if we have a new player state
    curr_player_state: PlayerState = get_current_player_state(sv_dict)
    # player_state_changed: bool = curr_player_state != previous_player_state
    g_player_state = (curr_player_state
                      if curr_player_state and curr_player_state != PlayerState.UNKNOWN
                      else g_player_state)
    was_playing: bool = previous_player_state == PlayerState.PLAYING
    playback_just_stated: bool = (curr_player_state == PlayerState.PLAYING and
                                  previous_player_state != PlayerState.PLAYING)
    print(f"on_valid_avtransport_event [{event_id}] Player state [{display_player_state(previous_player_state)}] -> "
          f"[{display_player_state(g_player_state)}] "
          f"-> playback just started [{playback_just_stated}], "
          f"was playing [{was_playing}]")
    # get current track uri
    track_uri: str = sv_dict.get(EventName.CURRENT_TRACK_URI.value)
    # get av transport uri
    av_transport_uri: str = sv_dict.get(EventName.AV_TRANSPORT_URI.value)
    print(f"on_valid_avtransport_event [{event_id}] track_uri [{track_uri}] "
          f"av_transport_uri [{av_transport_uri}]")
    # get metadata
    incoming_metadata: Song = get_new_metadata(sv_dict)
    metadata_is_new: bool = False
    todo_update_now_playing: bool = False
    todo_scrobble: bool = False
    song_to_be_notified: Song = None
    song_to_be_scrobbled: Song = None
    if incoming_metadata and track_uri:
        incoming_metadata.track_uri = track_uri
    if incoming_metadata and av_transport_uri:
        incoming_metadata.av_transport_uri = av_transport_uri
    metadata_is_new = ((incoming_metadata is not None) and
                       (g_current_song is None or not same_song(g_current_song, incoming_metadata)))
    if incoming_metadata:
        print(f"on_valid_avtransport_event [{event_id}] incoming_metadata: "
              f"empty g_current_song: [{g_current_song is None}] "
              f"track_uri: [{track_uri}] "
              f"av_transport_uri: [{av_transport_uri}] "
              f"metadata_is_new: [{metadata_is_new}] -> "
              f"[{song_to_string(incoming_metadata)}]")
    is_playing: bool = g_player_state == PlayerState.PLAYING
    if is_playing:
        print(f"on_valid_avtransport_event [{event_id}] arming Now Playing "
              f"because metadata_is_new [{metadata_is_new}] ...")
        todo_update_now_playing = True
        song_to_be_notified = (incoming_metadata if incoming_metadata
                               else g_current_song if g_current_song
                               else g_previous_song)
        if song_to_be_notified is None:
            print(f"on_valid_avtransport_event [{event_id}] WARN we lost track of what is playing...")
    else:
        print(f"on_valid_avtransport_event [{event_id}] not arming Now Playing because "
              f"player state is [{g_player_state.value}] (so not playing) ...")
    # consider arming scrobbling
    if g_current_song is not None:
        # we can scrobble the g_current_song
        print(f"on_valid_avtransport_event [{event_id}] arming Scrobble "
              f"because g_current_song is not empty [{song_to_string(g_current_song)}] ...")
        todo_scrobble = True
        song_to_be_scrobbled = copy_song(g_current_song)
    else:
        print(f"on_valid_avtransport_event [{event_id}] not arming scrobble because g_current_song is empty")
    # store g_current_song if not the same ...
    if g_current_song is None or not same_song(g_current_song, incoming_metadata):
        previous_song: Song = None
        if incoming_metadata:
            print(f"on_valid_avtransport_event [{event_id}] updating "
                  f"g_previous_song to [{song_to_short_string(incoming_metadata)}] ...")
            previous_song = copy_song(g_current_song) if g_current_song else None
            g_current_song = copy_song(incoming_metadata) if incoming_metadata else None
        if previous_song:
            print(f"on_valid_avtransport_event [{event_id}] setting "
                  f"g_previous_song to [{song_to_short_string(previous_song)}] ...")
            # update g_previous_song and g_current_song
            g_previous_song = copy_song(previous_song)
    # examing states
    if PlayerState.PLAYING.value == g_player_state.value:
        if (not todo_scrobble) and (metadata_is_new and incoming_metadata and g_previous_song):
            print(f"on_valid_avtransport_event [{event_id}] arming scrobble of previous_song "
                  f"[{song_to_string(g_previous_song)}] "
                  f"while handling [{PlayerState.PLAYING.value}] ...")
            todo_scrobble = True
            song_to_be_scrobbled = copy_song(g_previous_song)
    elif (PlayerState.STOPPED.value == g_player_state.value
          and not todo_scrobble
          and g_current_song is not None
          and was_playing):
        # as it is now stopped, we can scrobble only if it "was playing"
        print(f"on_valid_avtransport_event [{event_id}] "
              f"arming scrobble of current song [{song_to_string(g_current_song)}] "
              f"because of the {PlayerState.STOPPED.value} state ...")
        todo_scrobble = True
        song_to_be_scrobbled = copy_song(g_current_song)
    # Execute armed actions
    if todo_update_now_playing:
        if song_to_be_notified:
            on_playing(song=song_to_be_notified)
        else:
            print(f"on_valid_avtransport_event [{event_id}] "
                  "now playing was armed but song_to_be_notified is not set")
    if todo_scrobble:
        maybe_scrobble(current_song=song_to_be_scrobbled)


def on_rendering_control_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    """Handle a UPnP RenderingControl event."""
    print(f"on_rendering_control_event [{service.service_type}]")
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_rendering_control_event: Keys in event [{sv_dict.keys()}]")
    if config.get_dump_upnp_data():
        print(f"on_rendering_control_event: service_variables=[{service_variables}]")
    if (len(service_variables) == 1 and
            service_variables[0].name == EventName.LAST_CHANGE.value):
        last_change = service_variables[0]
        dlna_handle_notify_last_change(last_change)
    on_valid_rendering_control_event(service, service_variables)


def on_qplay_control_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    """Handle a UPnP QPlay event."""
    print(f"on_qplay_control_event [{service.service_type}]")
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_qplay_control_event: Keys in event [{sv_dict.keys()}]")
    if config.get_dump_upnp_data():
        print(f"on_qplay_control_event: service_variables=[{service_variables}]")
    if (len(service_variables) == 1 and
            service_variables[0].name == EventName.LAST_CHANGE.value):
        last_change = service_variables[0]
        dlna_handle_notify_last_change(last_change)
    on_valid_qplay_control_event(service, service_variables)


def on_connection_manager_control_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    """Handle a UPnP QPlay event."""
    print(f"on_connection_manager_control_event [{service.service_type}]")
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    print(f"on_connection_manager_control_event: Keys in event [{sv_dict.keys()}]")
    if config.get_dump_upnp_data():
        print(f"on_connection_manager_control_event: service_variables=[{service_variables}]")
    if (len(service_variables) == 1 and
            service_variables[0].name == EventName.LAST_CHANGE.value):
        last_change = service_variables[0]
        dlna_handle_notify_last_change(last_change)
    on_valid_connection_manager_control_event(service, service_variables)


def on_avtransport_event(
        service: UpnpService,
        service_variables: Sequence[UpnpStateVariable]) -> None:
    """Handle a UPnP AVTransport event."""
    print(f"on_avtransport_event [{service.service_type}] len(service_variables)=[{len(service_variables)}]")
    sv_dict: dict[str, any] = service_variables_by_name(service_variables)
    if config.get_dump_event_keys():
        print(f"on_avtransport_event Keys in event [{sv_dict.keys()}]")
    if config.get_dump_event_key_values():
        event_key: str
        event_value: any
        for event_key, event_value in sv_dict.items():
            print(f"Event Key [{event_key}] -> [{event_value}]")
    if config.get_dump_upnp_data():
        print(f"on_avtransport_event service_variables [{service_variables}]")
    # special handling for DLNA LastChange state variable
    if (len(service_variables) == 1 and
            service_variables[0].name == EventName.LAST_CHANGE.value):
        last_change = service_variables[0]
        dlna_handle_notify_last_change(last_change)
    on_valid_avtransport_event(service, service_variables)


subscription_list: list[Subscription] = [
    Subscription("AVTransport", on_avtransport_event, True),
    Subscription("RenderingControl", on_rendering_control_event),
    Subscription("QPlay", on_qplay_control_event),
    Subscription("ConnectionManager", on_connection_manager_control_event)]


async def subscribe(description_url: str, subscription_list: list[Subscription]) -> None:
    """Subscribe to service(s) and output updates."""
    global g_event_handler  # pylint: disable=global-statement
    device = None
    firstException: UpnpConnectionError = None
    while device is None:
        try:
            device = await create_device(description_url)
            if firstException:
                print("subscribe successful.")
        except UpnpConnectionError as ex:
            # TODO some logging?
            if firstException is None:
                print(f"subscribe exception [{type(ex)}] [{ex}]")
                firstException = ex
            await asyncio.sleep(5)
    # start notify server/event handler
    print(f"Device url [{device.device_url}]")
    print(f"Device type [{device.device_type}]")
    device_info: DeviceInfo = device.device_info
    print(f"Device info [{device.device_info}]")
    print(f"Device Type: {device_info.device_type}")
    print(f"Device Friendly name: {device_info.friendly_name}")
    print(f"Device Model Name: {device_info.model_name}")
    print(f"Device Model Description: {device_info.model_description}")
    print(f"Available services for device: [{device.services.keys()}]")
    source = (get_local_ip(device.device_url), 0)
    print(f"subscribe: source=[{source}]")
    server = AiohttpNotifyServer(device.requester, source=source)
    await server.async_start_server()
    # gather all wanted services
    services = []
    # for service_name in service_names:
    subscription: Subscription
    for subscription in subscription_list:
        if not subscription.enabled:
            print(f"Skipping disabled subscription [{subscription.service_name}]")
            continue
        print(f"Processing enabled subscription [{subscription.service_name}]")
        print(f"subscribe: Getting service [{subscription.service_name}] from device ...")
        service = service_from_device(device, subscription.service_name)
        if not service:
            print(f"Unknown service: {subscription.service_name}, this might be fatal.")
            # sys.exit(1)
            continue
        print(f"subscribe: Got service [{subscription.service_name}] from device.")
        service.on_event = subscription.handler
        services.append(service)
    # subscribe to services
    g_event_handler = server.event_handler
    for service in services:
        print(f"subscribe: Subscribing to service [{service}] ...")
        try:
            await g_event_handler.async_subscribe(service)
            print(f"subscribe: Subscribed to service [{service}].")
        except UpnpResponseError as ex:
            print(f"Unable to subscribe to {service}: {ex}")
    s = 0
    # keep the webservice running
    while True:
        await asyncio.sleep(10)
        s = s + 1
        if s >= 12:
            await g_event_handler.async_resubscribe_all()
            s = 0


async def async_main() -> None:
    """Async main."""
    device_timeout_sec_initial: int = int(os.getenv("DEVICE_TIMEOUT_SEC_INITIAL", "5"))
    device_timeout_sec_delta: int = int(os.getenv("DEVICE_TIMEOUT_SEC_DELTA", "5"))
    device_timeout_sec_max: int = int(os.getenv("DEVICE_TIMEOUT_SEC_DELTA", "120"))
    device_timeout_sec: int = device_timeout_sec_initial
    cfg_device_url: str = os.getenv("DEVICE_URL")
    cfg_device_udn: str = os.getenv("DEVICE_UDN")
    cfg_device_name: str = os.getenv("DEVICE_NAME")
    if not (cfg_device_url or cfg_device_udn or cfg_device_name):
        # misconfiguration
        print("Please specify one among DEVICE_URL, DEVICE_UDN or DEVICE_NAME!")
        return
    while True:
        print(f"Current timeout is [{device_timeout_sec}] second(s)")
        device_url: str = None
        if cfg_device_url:
            print(f"Using specified device url [{cfg_device_url}]")
            device_url = cfg_device_url
        if not device_url and cfg_device_udn:
            print(f"Trying to find device by udn [{cfg_device_udn}]")
            device_url_list: list[str] = await scanner.get_device_url_by_udn(
                device_udn=cfg_device_udn,
                timeout=device_timeout_sec)
            print(f"Devices for [{cfg_device_udn}] -> [{device_url_list}]")
            url_list_len: str = len(device_url_list if device_url_list else [])
            if url_list_len == 1:
                # one match
                device_url = device_url_list[0]
            else:
                # missing, or more than one
                print(f"There are [{url_list_len}] devices matching udn [{cfg_device_udn}], expecting 1")
        elif not device_url and cfg_device_name:
            print(f"Trying to find device by friendly name [{cfg_device_name}]")
            device_url_list: list[str] = await scanner.get_device_url_by_name(
                device_name=cfg_device_name,
                timeout=device_timeout_sec)
            print(f"Devices for [{cfg_device_name}] -> [{device_url_list}]")
            url_list_len: str = len(device_url_list if device_url_list else [])
            if url_list_len == 1:
                # one match
                device_url = device_url_list[0]
            else:
                # missing, or more than one
                print(f"There are [{url_list_len}] devices matching [{cfg_device_name}], expecting 1")
        # did we get the device_url?
        if not device_url:
            # raise Exception("We need a DEVICE_URL!")
            if device_timeout_sec < device_timeout_sec_max:
                device_timeout_sec += device_timeout_sec_delta
            print("Device not found, retrying ...")
        if device_url:
            device_timeout_sec = device_timeout_sec_initial
            print(f"Selected device with URL [{device_url}] ...")
            try:
                await subscribe(
                    description_url=device_url,
                    subscription_list=subscription_list)
            except Exception as ex:  # noqa: BLE001
                print(f"An error occurred [{type(ex)}] [{ex}], retrying ...")


def main() -> None:
    last_fm_config_dir: str = config.get_lastfm_config_dir()
    if os.path.exists(os.path.join(last_fm_config_dir, constants.Constants.LAST_FM_CONFIG.value)):
        config.load_env_file(os.path.join(last_fm_config_dir, constants.Constants.LAST_FM_CONFIG.value))
    listenbrainz_config_dir: str = config.get_listenbrainz_config_dir()
    if os.path.exists(os.path.join(listenbrainz_config_dir, constants.Constants.LISTENBRAINZ_CONFIG.value)):
        config.load_env_file(os.path.join(listenbrainz_config_dir, constants.Constants.LISTENBRAINZ_CONFIG.value))
    subsonic_config_files: dict[str, list[str]] = config.find_subsonic_env_files()
    print(f"subsonic config files: {subsonic_config_files}")
    subsonic_config_dir: str = config.get_subsonic_config_dir()
    if os.path.exists(os.path.join(subsonic_config_dir, constants.Constants.SUBSONIC_SERVER.value)):
        config.load_env_file(os.path.join(subsonic_config_dir, constants.Constants.SUBSONIC_SERVER.value))
    if os.path.exists(os.path.join(subsonic_config_dir, constants.Constants.SUBSONIC_CREDENTIALS.value)):
        config.load_env_file(os.path.join(subsonic_config_dir, constants.Constants.SUBSONIC_CREDENTIALS.value))
    # subsonic_configuration: ScrobblerSubsonicConfiguration = get_subsonic_config()
    print(f"Subsonic is configured: [{config.is_subsonic_configured()}]")
    # early initialization of last.fm network
    if config.is_last_fm_configured():
        create_last_fm_network()
    else:
        print("LAST.fm is not configured.")
    if config.is_listenbrainz_configured():
        print(f"ListenBrainz API URL: [{listenbrainz.get_api_url()}]")
        listenbrainz.validate_token()
    else:
        print("ListenBrainz is not configured.")
    host_ip: str = get_ip()
    print(f"Running on [{host_ip}]")
    print(f"Now Playing enabled: [{config.get_enable_now_playing()}]")
    print(f"Dump UPnP Data: [{config.get_dump_upnp_data()}]")
    print(f"Dump UPnP Event Key/Values: [{config.get_dump_event_key_values()}]")
    """Set up async loop and run the main program."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(async_main())
    except KeyboardInterrupt:
        if g_event_handler:
            loop.run_until_complete(g_event_handler.async_unsubscribe_all())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
