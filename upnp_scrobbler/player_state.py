from enum import Enum

from util import print


class PlayerState(Enum):
    UNKNOWN = "*UNKNOWN*"
    PLAYING = "PLAYING"
    PAUSED_PLAYBACK = "PAUSED_PLAYBACK"
    STOPPED = "STOPPED"
    TRANSITIONING = "TRANSITIONING"
    NO_MEDIA_PRESENT = "NO_MEDIA_PRESENT"


def get_player_state(transport_state: str) -> PlayerState:
    for member in PlayerState.__members__.values():
        if transport_state == member.value:
            # print(f"get_player_state {transport_state} -> {member.value}")
            return member
    print(f"get_player_state state for {transport_state} not found")
    return PlayerState.UNKNOWN
