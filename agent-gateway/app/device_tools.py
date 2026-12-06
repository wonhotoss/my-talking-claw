"""The brain's device tools - D-0 (뇌-상호작용-로드맵 P-2): an in-process MCP
server attached to the SDK session, so a tool call is a Python function here.

Definition is code (this file), permission is the home's settings.json allow
(`mcp__device__<tool>`), when to use is the home's rules (CLAUDE.md, media.md).
A failure comes back as a sentence with is_error, never as an exception: the
brain must be able to tell the user what went wrong.

The first tools are media (user decision 2026-12-05): the brain searches, picks,
plays, controls and asks what is playing on the separate media speaker. YouTube
and radio are separate tools (2026-12-06): media_youtube takes only YouTube
addresses, media_radio only a station name from a fixed list.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool
from claude_agent_sdk.types import McpSdkServerConfig

from app.media import controls, media_error, media_item, media_player, media_status, radio_stations, search_kinds

server_name = "device"
control_done = {
    "pause": "일시정지했어요.",
    "resume": "다시 재생해요.",
    "stop": "정지했어요.",
    "next": "다음으로 넘겼어요.",
    "previous": "이전으로 돌아갔어요.",
}


def clock(seconds: float | None) -> str:
    if seconds is None:
        return "?"

    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def describe_items(items: list[media_item]) -> str:
    if items == []:
        return "검색 결과가 없어요."

    return "\n".join(
        f"{number}. {item.title}"
        + (f" — {item.channel}" if item.channel is not None else "")
        + (f" ({clock(item.duration_seconds)})" if item.duration_seconds is not None else "")
        + f"\n   {item.url}"
        for number, item in enumerate(items, start=1)
    )


def describe_status(status: media_status | None) -> str:
    if status is None:
        return "재생 중인 것 없음."

    position = clock(status.position_seconds)
    length = "라이브" if status.duration_seconds is None else clock(status.duration_seconds)
    playlist = (
        f", 목록 {status.playlist_position}/{status.playlist_count}"
        if status.playlist_count is not None and status.playlist_count > 1
        else ""
    )

    return (
        f"{'일시정지' if status.paused else '재생 중'}: {status.title}\n"
        f"위치 {position} / {length}, 볼륨 {status.volume:.0f}{playlist}\n"
        f"{status.url}"
    )


def text(body: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": body}]}


def guarded(handler: Callable[[dict], Awaitable[str]]) -> Callable[[dict], Awaitable[dict[str, Any]]]:
    async def call(args: dict) -> dict[str, Any]:
        try:
            return text(await handler(args))
        except media_error as error:
            return {**text(str(error)), "is_error": True}
        except Exception as error:  # noqa: BLE001 - the brain says it; the turn goes on
            return {**text(f"기기 오류: {type(error).__name__}: {error}"), "is_error": True}

    return call


def media_tools(player: media_player) -> list:
    async def search(args: dict) -> str:
        return describe_items(await player.search(args["query"], args["kind"]))

    async def played(started: bool) -> str:
        if started:
            return describe_status(await player.status())

        return "불러오는 중이에요(아직 소리가 나기 전). 조금 뒤 media_status로 확인할 수 있어요."

    async def youtube(args: dict) -> str:
        return await played(await player.play_youtube(args["url"]))

    async def radio(args: dict) -> str:
        return await played(await player.play_radio(args["station"]))

    # The status alone after a stop is "재생 중인 것 없음.", which the brain read
    # as "it was already off" (12-06 19:28 and 20:46). Say what was done first.
    async def control(args: dict) -> str:
        before = await player.status()
        await player.control(args["action"])
        done = "원래 재생 중인 것이 없었어요." if before is None else control_done[args["action"]]
        return f"{done}\n{describe_status(await player.status())}"

    async def volume(args: dict) -> str:
        await player.set_volume(args["level"])
        return describe_status(await player.status())

    async def status(_: dict) -> str:
        return describe_status(await player.status())

    return [
        tool(
            "media_search",
            "유튜브에서 미디어를 찾는다. 결과(제목·채널·길이·주소) 중 하나를 골라 media_youtube에 준다. "
            f"kind: {' | '.join(search_kinds)} (곡 | 플레이리스트 | 지금 하는 라이브). 몇 초~십몇 초 걸린다.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "kind": {"type": "string", "enum": list(search_kinds)},
                },
                "required": ["query", "kind"],
            },
        )(guarded(search)),
        tool(
            "media_youtube",
            "유튜브를 미디어 스피커(클로바)로 튼다. url: 유튜브 주소(곡·믹스·플레이리스트·채널 /live) 또는 "
            "'ytsearch1:<검색어>'. 유튜브가 아닌 주소는 받지 않는다. 지금 것을 바꾼다. "
            "소리가 날 때까지 기다려서 상태를 돌려준다(곡 10초 안팎).",
            {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        )(guarded(youtube)),
        tool(
            "media_radio",
            "라디오 방송을 미디어 스피커(클로바)로 바로 튼다(방송사 인터넷 스트림, 유튜브 아님). station: "
            + ", ".join(f"{key}={entry.label}" for key, entry in radio_stations.items())
            + ". 지금 것을 바꾼다. 소리가 날 때까지 기다려서 상태를 돌려준다(몇 초).",
            {
                "type": "object",
                "properties": {"station": {"type": "string", "enum": list(radio_stations)}},
                "required": ["station"],
            },
        )(guarded(radio)),
        tool(
            "media_control",
            f"재생 제어. action: {' | '.join(controls)}. 상태를 돌려준다.",
            {
                "type": "object",
                "properties": {"action": {"type": "string", "enum": list(controls)}},
                "required": ["action"],
            },
        )(guarded(control)),
        tool(
            "media_volume",
            "미디어 볼륨 0~100(재생기 볼륨, 스피커 본체 볼륨과 곱해진다). 상태를 돌려준다.",
            {
                "type": "object",
                "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}},
                "required": ["level"],
            },
        )(guarded(volume)),
        tool(
            "media_status",
            "지금 무엇이 재생 중인지: 제목·위치·길이·볼륨·일시정지·목록 위치.",
            {"type": "object", "properties": {}},
        )(guarded(status)),
    ]


def device_server(player: media_player) -> McpSdkServerConfig:
    return create_sdk_mcp_server(server_name, tools=media_tools(player))
