import asyncio
import json
from typing import Any

import httpx
import pytest

from app import media
from app.device_tools import control_done, describe_items, describe_status, media_tools
from app.media import (
    controls,
    media_error,
    media_item,
    media_player,
    media_status,
    parse_search,
    radio_stations,
    search_target,
    sink_for,
)

mac = "58:65:E6:CC:CC:C8"
node_listing = 'id 77, type PipeWire:Interface:Node/3\n node.name = "bluez_output.58_65_E6_CC_CC_C8.1"\n'


class fake_mpv:
    def __init__(self, properties: dict[str, Any], loads: bool) -> None:
        self.running = False
        self.properties = properties
        self.loads = loads
        self.commands: list[tuple] = []
        self.loaded: list[str] = []
        self.load_options: list[str] = []

    async def ensure_running(self) -> None:
        self.running = True

    async def property(self, name: str) -> Any:
        return self.properties.get(name)

    async def command(self, *args: Any) -> Any:
        self.commands.append(args)

    async def load(self, url: str, options: str, timeout_seconds: float) -> bool:
        self.loaded.append(url)
        self.load_options.append(options)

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


connected = {"bluetoothctl info": (0, "Connected: yes", ""), "pw-cli ls": (0, node_listing, "")}


async def no_fetch(url: str) -> str:
    raise AssertionError(f"unexpected fetch: {url}")


# Replies keyed by the first two words: "bluetoothctl info", "bluetoothctl connect", "pw-cli ls".
def make_player(mpv: fake_mpv, replies: dict[str, tuple[int, str, str]], calls: list[list[str]]) -> media_player:
    return make_radio_player(mpv, replies, calls, no_fetch)


def make_radio_player(
    mpv: fake_mpv, replies: dict[str, tuple[int, str, str]], calls: list[list[str]], fetch: media.url_fetcher
) -> media_player:
    async def run(argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
        calls.append(argv)
        return replies[" ".join(argv[:2])]

    return media_player(mac, "/home/u/.local/bin/yt-dlp", mpv, run, fetch)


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

    assert asyncio.run(player.play_youtube("https://www.youtube.com/watch?v=abc")) is True
    assert calls == [["bluetoothctl", "info", mac], ["bluetoothctl", "connect", mac], ["pw-cli", "ls", "Node"]]
    assert mpv.loaded == ["https://www.youtube.com/watch?v=abc"]


def test_an_already_connected_speaker_is_not_connected_again() -> None:
    # `bluetoothctl connect` on it fails with br-connection-busy (RPi 2026-12-05).
    mpv = fake_mpv(playing, loads=True)
    calls: list[list[str]] = []
    replies = {"bluetoothctl info": (0, "Connected: yes", ""), "pw-cli ls": (0, node_listing, "")}
    player = make_player(mpv, replies, calls)

    assert asyncio.run(player.play_youtube("ytsearch1:화사")) is True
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

    assert asyncio.run(player.play_youtube("ytsearch1:화사")) is True


def test_no_clova_node_means_no_play() -> None:
    # Pinned output with the node gone may fall back to the ReSpeaker (unverified):
    # never start mpv then.
    mpv = fake_mpv(playing, loads=True)
    replies = {"bluetoothctl info": (0, "Connected: yes", ""), "pw-cli ls": (0, "only alsa_output", "")}
    player = make_player(mpv, replies, [])

    with pytest.raises(media_error, match="소리 출력이 안 보여요"):
        asyncio.run(player.play_youtube("https://www.youtube.com/watch?v=abc"))

    assert mpv.loaded == []


def test_a_speaker_that_is_off_is_said_so() -> None:
    replies = {
        "bluetoothctl info": (0, "Connected: no", ""),
        "bluetoothctl connect": (1, "Failed to connect: org.bluez.Error.Failed br-connection-create-socket", ""),
        "pw-cli ls": (0, "only alsa_output", ""),
    }
    player = make_player(fake_mpv(playing, loads=True), replies, [])

    with pytest.raises(media_error, match="연결하지 못했어요.*create-socket"):
        asyncio.run(player.play_youtube("ytsearch1:화사"))


def test_only_youtube_addresses_and_searches_are_played_as_youtube() -> None:
    mpv = fake_mpv(playing, loads=True)
    player = make_player(mpv, connected, [])

    # The 12-06 failure: a radio address given to the YouTube tool.
    for url in ("/etc/passwd", "https://sminiplay.imbc.com/aacplay.ashx?channel=sfm", "https://youtube.com.evil.example/x"):
        with pytest.raises(media_error, match="media_radio"):
            asyncio.run(player.play_youtube(url))

    for url in ("https://youtu.be/abc", "https://music.youtube.com/watch?v=abc", "ytsearch5:재즈"):
        asyncio.run(player.play_youtube(url))

    assert mpv.loaded == ["https://youtu.be/abc", "https://music.youtube.com/watch?v=abc", "ytdl://ytsearch5:재즈"]
    assert mpv.load_options == ["", "", ""]


def test_a_fixed_station_plays_its_address_under_its_name() -> None:
    mpv = fake_mpv(playing, loads=True)
    player = make_radio_player(mpv, connected, [], no_fetch)

    assert asyncio.run(player.play_radio("cbs_music_fm")) is True
    assert mpv.loaded == ["https://m-aac.cbs.co.kr/mweb_cbs939/_definst_/cbs939.stream/playlist.m3u8"]
    assert mpv.load_options == ["force-media-title=CBS 음악FM"]


def test_token_stations_ask_their_broadcaster_on_every_play() -> None:
    pages = {
        "https://sminiplay.imbc.com/aacplay.ashx?channel=sfm&agent=webapp": "https://mbc.example/sfm.m3u8?_lsu_sa_=1",
        "https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/21": json.dumps(
            {"channel_item": [{"service_url": "https://kbs.example/21.m3u8?Policy=x"}]}
        ),
        "https://apis.sbs.co.kr/play-api/1.0/livestream/powerpc/powerfm?protocol=hls&ssl=Y": "https://sbs.example/p.m3u8?token=y",
    }
    asked: list[str] = []

    async def fetch(url: str) -> str:
        asked.append(url)
        return pages[url]

    mpv = fake_mpv(playing, loads=True)
    player = make_radio_player(mpv, connected, [], fetch)

    for station in ("mbc_standard_fm", "kbs_1radio", "sbs_power_fm", "kbs_1radio"):
        asyncio.run(player.play_radio(station))

    assert asked == list(pages) + ["https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/21"]
    assert mpv.loaded == [
        "https://mbc.example/sfm.m3u8?_lsu_sa_=1",
        "https://kbs.example/21.m3u8?Policy=x",
        "https://sbs.example/p.m3u8?token=y",
        "https://kbs.example/21.m3u8?Policy=x",
    ]


def test_a_broadcaster_that_does_not_give_an_address_is_named() -> None:
    async def down(url: str) -> str:
        raise httpx.ConnectError("connection refused")

    async def changed(url: str) -> str:
        return json.dumps({"channel_item": []})

    async def html(url: str) -> str:
        return "<html>점검 중</html>"

    mpv = fake_mpv(playing, loads=True)

    with pytest.raises(media_error, match="MBC FM4U 서버에서 방송 주소를 받지 못했어요.*ConnectError"):
        asyncio.run(make_radio_player(mpv, connected, [], down).play_radio("mbc_fm4u"))

    with pytest.raises(media_error, match="KBS 쿨FM\\(2FM\\) 서버에서 방송 주소를 받지 못했어요.*IndexError"):
        asyncio.run(make_radio_player(mpv, connected, [], changed).play_radio("kbs_cool_fm"))

    with pytest.raises(media_error, match="SBS 러브FM 서버가 방송 주소 대신 다른 걸 줬어요"):
        asyncio.run(make_radio_player(mpv, connected, [], html).play_radio("sbs_love_fm"))

    with pytest.raises(media_error, match="모르는 방송국"):
        asyncio.run(make_radio_player(mpv, connected, [], html).play_radio("bbs_fm"))

    assert mpv.loaded == []


def test_station_names_can_be_media_titles() -> None:
    # mpv per-file options are comma-separated.
    assert all("," not in entry.label for entry in radio_stations.values())
    assert len(radio_stations) == 26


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


class stopping_mpv(fake_mpv):
    async def command(self, *args: Any) -> Any:
        await super().command(*args)

        if args == ("stop",):
            self.properties = {**self.properties, "idle-active": True}


def test_control_says_what_it_did_before_the_status() -> None:
    mpv = stopping_mpv(playing, loads=True)
    mpv.running = True
    tools = {tool.name: tool for tool in media_tools(make_player(mpv, {}, []))}

    def control(action: str) -> str:
        return asyncio.run(tools["media_control"].handler({"action": action}))["content"][0]["text"]

    # 12-06: after a stop the status alone was read as "it was already off".
    assert control("pause") == "일시정지했어요.\n" + describe_status(asyncio.run(make_player(mpv, {}, []).status()))
    assert control("stop") == "정지했어요.\n재생 중인 것 없음."
    assert control("stop") == "원래 재생 중인 것이 없었어요.\n재생 중인 것 없음."
    assert set(control_done) == set(controls)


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

    result = asyncio.run(tools["media_youtube"].handler({"url": "https://www.youtube.com/channel/x/live"}))

    assert result["is_error"] is True
    assert "틀지 못했어요" in result["content"][0]["text"]

    mpv.loads = True
    mpv.running = True
    ok = asyncio.run(tools["media_youtube"].handler({"url": "https://www.youtube.com/watch?v=abc"}))

    assert "is_error" not in ok
    assert ok["content"][0]["text"].startswith("재생 중: Good Goodbye")
    assert set(tools) == {"media_search", "media_youtube", "media_radio", "media_control", "media_volume", "media_status"}

    radio = asyncio.run(tools["media_radio"].handler({"station": "cbs_music_fm"}))

    assert "is_error" not in radio
