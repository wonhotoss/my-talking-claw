import asyncio
import json
from typing import Any

import pytest

from app import media
from app.device_tools import describe_items, describe_status, media_tools
from app.media import media_error, media_item, media_player, media_status, parse_search, search_target, sink_for

mac = "58:65:E6:CC:CC:C8"
node_listing = 'id 77, type PipeWire:Interface:Node/3\n node.name = "bluez_output.58_65_E6_CC_CC_C8.1"\n'


class fake_mpv:
    def __init__(self, properties: dict[str, Any], loads: bool) -> None:
        self.running = False
        self.properties = properties
        self.loads = loads
        self.commands: list[tuple] = []
        self.loaded: list[str] = []

    async def ensure_running(self) -> None:
        self.running = True

    async def property(self, name: str) -> Any:
        return self.properties.get(name)

    async def command(self, *args: Any) -> Any:
        self.commands.append(args)

    async def load(self, url: str, timeout_seconds: float) -> bool:
        self.loaded.append(url)

        if not self.loads:
            raise media_error("틀지 못했어요 (loading failed)")

        return True


playing = {
    "idle-active": False,
    "media-title": "Good Goodbye",
    "path": "https://www.youtube.com/watch?v=abc",
    "time-pos": 73.4,
    "duration": 215.0,
    "pause": False,
    "volume": 50.0,
    "playlist-pos-1": 1,
    "playlist-count": 1,
}


# Replies keyed by the first two words: "bluetoothctl info", "bluetoothctl connect", "pw-cli ls".
def make_player(mpv: fake_mpv, replies: dict[str, tuple[int, str, str]], calls: list[list[str]]) -> media_player:
    async def run(argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
        calls.append(argv)
        return replies[" ".join(argv[:2])]

    return media_player(mac, "/home/u/.local/bin/yt-dlp", mpv, run)


@pytest.fixture(autouse=True)
def no_node_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "node_wait_seconds", 0.0)


def test_the_sink_is_the_clova_node() -> None:
    assert sink_for(mac) == "pipewire/bluez_output.58_65_E6_CC_CC_C8.1"


def test_search_targets() -> None:
    assert search_target("화사 굿굿바이", "song") == "ytsearch5:화사 굿굿바이"
    assert search_target("kbs 라디오", "live").endswith("search_query=kbs+%EB%9D%BC%EB%94%94%EC%98%A4&sp=EgJAAQ%3D%3D")
    assert search_target("재즈", "playlist").endswith("&sp=EgIQAw%3D%3D")


def test_parse_search_takes_five_entries_and_fills_missing_urls() -> None:
    entries = [{"id": f"v{n}", "title": f"곡 {n}", "channel": "채널", "duration": 200} for n in range(7)]
    entries[1] = {"url": "https://www.youtube.com/playlist?list=PL1", "title": "목록", "uploader": "누구"}

    items = parse_search(json.dumps({"entries": entries}))

    assert len(items) == 5
    assert items[0] == media_item("곡 0", "https://www.youtube.com/watch?v=v0", "채널", 200)
    assert items[1] == media_item("목록", "https://www.youtube.com/playlist?list=PL1", "누구", None)


def test_play_connects_the_speaker_and_waits_for_its_node_first() -> None:
    mpv = fake_mpv(playing, loads=True)
    calls: list[list[str]] = []
    replies = {
        "bluetoothctl info": (0, "Connected: no", ""),
        "bluetoothctl connect": (0, "Connection successful", ""),
        "pw-cli ls": (0, node_listing, ""),
    }
    player = make_player(mpv, replies, calls)

    assert asyncio.run(player.play("https://www.youtube.com/watch?v=abc")) is True
    assert calls == [["bluetoothctl", "info", mac], ["bluetoothctl", "connect", mac], ["pw-cli", "ls", "Node"]]
    assert mpv.loaded == ["https://www.youtube.com/watch?v=abc"]


def test_an_already_connected_speaker_is_not_connected_again() -> None:
    # `bluetoothctl connect` on it fails with br-connection-busy (RPi 2026-12-05).
    mpv = fake_mpv(playing, loads=True)
    calls: list[list[str]] = []
    replies = {"bluetoothctl info": (0, "Connected: yes", ""), "pw-cli ls": (0, node_listing, "")}
    player = make_player(mpv, replies, calls)

    assert asyncio.run(player.play("ytsearch1:화사")) is True
    assert calls == [["bluetoothctl", "info", mac], ["pw-cli", "ls", "Node"]]
    # A bare ytsearch is opened as a file by mpv; ytdl:// hands it to yt-dlp.
    assert mpv.loaded == ["ytdl://ytsearch1:화사"]


def test_busy_while_connecting_still_plays_once_the_node_is_there() -> None:
    mpv = fake_mpv(playing, loads=True)
    replies = {
        "bluetoothctl info": (0, "Connected: no", ""),
        "bluetoothctl connect": (1, "Failed to connect: org.bluez.Error.Failed br-connection-busy", ""),
        "pw-cli ls": (0, node_listing, ""),
    }
    player = make_player(mpv, replies, [])

    assert asyncio.run(player.play("ytsearch1:화사")) is True


def test_no_clova_node_means_no_play() -> None:
    # Pinned output with the node gone may fall back to the ReSpeaker (unverified):
    # never start mpv then.
    mpv = fake_mpv(playing, loads=True)
    replies = {"bluetoothctl info": (0, "Connected: yes", ""), "pw-cli ls": (0, "only alsa_output", "")}
    player = make_player(mpv, replies, [])

    with pytest.raises(media_error, match="소리 출력이 안 보여요"):
        asyncio.run(player.play("https://www.youtube.com/watch?v=abc"))

    assert mpv.loaded == []


def test_a_speaker_that_is_off_is_said_so() -> None:
    replies = {
        "bluetoothctl info": (0, "Connected: no", ""),
        "bluetoothctl connect": (1, "Failed to connect: org.bluez.Error.Failed br-connection-create-socket", ""),
        "pw-cli ls": (0, "only alsa_output", ""),
    }
    player = make_player(fake_mpv(playing, loads=True), replies, [])

    with pytest.raises(media_error, match="연결하지 못했어요.*create-socket"):
        asyncio.run(player.play("ytsearch1:화사"))


def test_only_web_urls_and_searches_are_played() -> None:
    player = make_player(fake_mpv(playing, loads=True), {}, [])

    with pytest.raises(media_error):
        asyncio.run(player.play("/etc/passwd"))


def test_controls_and_volume_need_something_playing() -> None:
    mpv = fake_mpv(playing, loads=True)
    player = make_player(mpv, {}, [])

    with pytest.raises(media_error, match="재생 중인 게 없어요"):
        asyncio.run(player.control("pause"))

    mpv.running = True
    asyncio.run(player.control("pause"))
    asyncio.run(player.control("next"))
    asyncio.run(player.set_volume(30))

    assert mpv.commands == [("set_property", "pause", True), ("playlist-next",), ("set_property", "volume", 30)]

    with pytest.raises(media_error):
        asyncio.run(player.set_volume(150))


def test_status_is_none_when_idle_or_not_started() -> None:
    mpv = fake_mpv({**playing, "idle-active": True}, loads=True)
    player = make_player(mpv, {}, [])

    assert asyncio.run(player.status()) is None

    mpv.running = True
    assert asyncio.run(player.status()) is None


def test_descriptions_for_the_brain() -> None:
    status = media_status("KBS 1라디오", "https://www.youtube.com/channel/x/live", 61.0, None, True, 40.0, None, None)

    assert describe_status(status) == "일시정지: KBS 1라디오\n위치 1:01 / 라이브, 볼륨 40\nhttps://www.youtube.com/channel/x/live"
    assert describe_status(None) == "재생 중인 것 없음."
    assert describe_items([media_item("곡", "https://y/1", "채널", 215)]) == "1. 곡 — 채널 (3:35)\n   https://y/1"
    assert describe_items([]) == "검색 결과가 없어요."


def test_a_failing_tool_answers_in_words_with_is_error() -> None:
    mpv = fake_mpv(playing, loads=False)
    replies = {"bluetoothctl info": (0, "Connected: yes", ""), "pw-cli ls": (0, node_listing, "")}
    player = make_player(mpv, replies, [])
    tools = {tool.name: tool for tool in media_tools(player)}

    result = asyncio.run(tools["media_play"].handler({"url": "https://www.youtube.com/channel/x/live"}))

    assert result["is_error"] is True
    assert "틀지 못했어요" in result["content"][0]["text"]

    mpv.loads = True
    mpv.running = True
    ok = asyncio.run(tools["media_play"].handler({"url": "https://www.youtube.com/watch?v=abc"}))

    assert "is_error" not in ok
    assert ok["content"][0]["text"].startswith("재생 중: Good Goodbye")
    assert set(tools) == {"media_search", "media_play", "media_control", "media_volume", "media_status"}
