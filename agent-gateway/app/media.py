"""The media speaker, driven for the brain: one mpv on the Clova Bluetooth speaker.

The ReSpeaker stays the voice (microphone, TTS, chime) and the audio loop is not
touched; music and radio go to a separate Bluetooth speaker through one resident
mpv (다음-개선-후보.md 1-3). The brain reaches this through device_tools.py:
it searches, picks, plays, controls and asks what is playing.

- mpv runs idle with an IPC socket and is started on the first play. It is a
  child of the gateway, so it stops with the stack.
- The output is pinned to the Clova node. Before every play the speaker is
  connected unless it already is (`bluetoothctl connect`, ~2 s; on a connected
  speaker it fails with br-connection-busy): it does not reconnect by itself after
  a power cycle, and with it gone the default output falls back to the ReSpeaker,
  where music would fight the audio loop for the device.
- YouTube goes through yt-dlp (user decision 2026-12-05, aware of the terms).
  A mix is cut at 30 entries - mpv fetches a whole playlist before it plays, and
  652 entries were 36 s of silence. Only YouTube addresses are taken there.
- Radio is a fixed list of stations (user decision 2026-12-06): the brain names a
  station, the code knows its stream - a fixed address, or one asked from the
  broadcaster's player API on every play (a token address: KBS lasts 48 h, SBS
  12 h). These are unofficial endpoints, so a failure says whose server it was.

Failures that the brain should say out loud are media_error, in Korean.
"""

import asyncio
import json
import re
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

socket_path = Path("/tmp/claw-mpv.sock")
initial_volume = 50
search_count = 5
search_timeout_seconds = 30.0
connect_timeout_seconds = 10.0
node_wait_tries = 10
node_wait_seconds = 0.5
# A song took 9 s from command to sound, a live channel 4.5 s (2026-12-05).
load_timeout_seconds = 45.0

# YouTube's results-page filters: playlists, and live now.
search_filters = {"playlist": "EgIQAw%3D%3D", "live": "EgJAAQ%3D%3D"}
search_kinds = ("song", "playlist", "live")
controls = ("pause", "resume", "stop", "next", "previous")
youtube_hosts = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")
radio_resolve_timeout_seconds = 10.0
radio_user_agent = "Mozilla/5.0"


class media_error(Exception):
    """A failure in words the brain can say."""


@dataclass(frozen=True)
class media_item:
    title: str
    url: str
    channel: str | None
    duration_seconds: float | None


@dataclass(frozen=True)
class media_status:
    title: str
    url: str
    position_seconds: float | None
    duration_seconds: float | None
    paused: bool
    volume: float
    playlist_position: int | None
    playlist_count: int | None


class mpv_like(Protocol):
    @property
    def running(self) -> bool: ...

    async def ensure_running(self) -> None: ...

    async def property(self, name: str) -> Any: ...

    async def command(self, *args: Any) -> Any: ...

    async def load(self, url: str, options: str, timeout_seconds: float) -> bool: ...


# (argv, timeout) -> (exit code, stdout, stderr)
command_runner = Callable[[list[str], float], Awaitable[tuple[int, str, str]]]
# url -> response body
url_fetcher = Callable[[str], Awaitable[str]]


@dataclass(frozen=True)
class radio_station:
    # Shown as the media title too (mpv's force-media-title), so no commas.
    label: str
    # fetch -> stream address
    resolve: Callable[[url_fetcher], Awaitable[str]]


def fixed(url: str) -> Callable[[url_fetcher], Awaitable[str]]:
    async def resolve(_: url_fetcher) -> str:
        return url

    return resolve


def mbc(channel: str) -> Callable[[url_fetcher], Awaitable[str]]:
    # The body is the m3u8 address, one line of text/html (not a redirect).
    return lambda fetch: fetch(f"https://sminiplay.imbc.com/aacplay.ashx?channel={channel}&agent=webapp")


def kbs(code: str) -> Callable[[url_fetcher], Awaitable[str]]:
    async def resolve(fetch: url_fetcher) -> str:
        body = await fetch(f"https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/{code}")
        return json.loads(body)["channel_item"][0]["service_url"]

    return resolve


def sbs(path: str) -> Callable[[url_fetcher], Awaitable[str]]:
    # The body is the m3u8 address, as with MBC.
    return lambda fetch: fetch(f"https://apis.sbs.co.kr/play-api/1.0/livestream/{path}?protocol=hls&ssl=Y")


# Measured on the RPi 2026-12-06 (handoff from the media speaker session, 26/26 played).
# Left out: BBS (a TV stream, 2.2 Mbps video), CPBC (resolver unknown), regional stations (untried).
radio_stations = {
    "mbc_standard_fm": radio_station("MBC 표준FM", mbc("sfm")),
    "mbc_fm4u": radio_station("MBC FM4U", mbc("mfm")),
    "mbc_all_that_music": radio_station("MBC 올댓뮤직", mbc("chm")),
    "kbs_1radio": radio_station("KBS 1라디오", kbs("21")),
    "kbs_happy_fm": radio_station("KBS 해피FM(2라디오)", kbs("22")),
    "kbs_3radio": radio_station("KBS 3라디오", kbs("23")),
    "kbs_classic_fm": radio_station("KBS 클래식FM(1FM)", kbs("24")),
    "kbs_cool_fm": radio_station("KBS 쿨FM(2FM)", kbs("25")),
    "kbs_hanminjok": radio_station("KBS 한민족방송", kbs("26")),
    "sbs_power_fm": radio_station("SBS 파워FM", sbs("powerpc/powerfm")),
    "sbs_love_fm": radio_station("SBS 러브FM", sbs("lovepc/lovefm")),
    "sbs_gorealra": radio_station("SBS 고릴라(DMB)", sbs("sbsdmbpc/sbsdmb")),
    "cbs_standard_fm": radio_station(
        "CBS 표준FM", fixed("https://m-aac.cbs.co.kr/mweb_cbs981/_definst_/cbs981.stream/playlist.m3u8")
    ),
    "cbs_music_fm": radio_station(
        "CBS 음악FM", fixed("https://m-aac.cbs.co.kr/mweb_cbs939/_definst_/cbs939.stream/playlist.m3u8")
    ),
    "cbs_joy4u": radio_station(
        "CBS JOY4U", fixed("https://m-aac.cbs.co.kr/mweb_cbscmc/_definst_/cbscmc.stream/playlist.m3u8")
    ),
    # EBS and TBS are "visible radio": video in the HLS (not decoded with --no-video, but downloaded).
    "ebs_fm": radio_station("EBS FM", fixed("https://ebsonair.ebs.co.kr/fmradiofamilypc/familypc1m/playlist.m3u8")),
    "ytn_radio": radio_station(
        "YTN 라디오", fixed("https://radiolive.ytn.co.kr/radio/_definst_/20211118_fmlive/playlist.m3u8")
    ),
    "tbs_fm": radio_station(
        "TBS FM", fixed("https://cdnfm.tbs.seoul.kr/tbs/_definst_/tbs_fm_web_360.smil/playlist.m3u8")
    ),
    "tbs_efm": radio_station(
        "TBS eFM(영어)", fixed("https://cdnefm.tbs.seoul.kr/tbs/_definst_/tbs_efm_web_360.smil/playlist.m3u8")
    ),
    "gugak_fm": radio_station(
        "국악방송", fixed("https://mgugaklive.nowcdn.co.kr/gugakradio/gugakradio.stream/playlist.m3u8")
    ),
    "obs_radio": radio_station(
        "OBS 라디오", fixed("https://vod3.obs.co.kr:444/live/obsstream1/radio.stream/playlist.m3u8")
    ),
    "ifm_gyeongin": radio_station("경인방송 iFM", fixed("https://stream.ifm.kr/live/aod1/playlist.m3u8")),
    "arirang_radio": radio_station(
        "아리랑 라디오(영어)",
        fixed("http://amdlive-ch03-ctnd-com.akamaized.net/arirang_3ch/arirang_3ch_audio/playlist.m3u8"),
    ),
    "kookbang_fm": radio_station("국방FM", fixed("https://mediaworks.dema.mil.kr/live_edge/audio.sdp/playlist.m3u8")),
    "tbn_gyeongin": radio_station(
        "TBN 경인교통방송", fixed("http://radio2.tbn.or.kr:1935/gyeongin/myStream/playlist.m3u8")
    ),
    "febc_seoul": radio_station("극동방송 서울", fixed("http://mlive2.febc.net:1935/live/seoulfm/playlist.m3u8")),
}


async def fetch_url(url: str) -> str:
    async with httpx.AsyncClient(timeout=radio_resolve_timeout_seconds, follow_redirects=True) as client:
        response = await client.get(url, headers={"User-Agent": radio_user_agent})
        response.raise_for_status()
        return response.text.strip()


async def run_command(argv: list[str], timeout_seconds: float) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout_seconds)
    except asyncio.TimeoutError:
        process.kill()
        raise

    return process.returncode, stdout.decode(errors="replace"), stderr.decode(errors="replace")


def sink_for(mac: str) -> str:
    # PipeWire's name for the A2DP output, as `wpctl status` showed it.
    return f"pipewire/bluez_output.{mac.replace(':', '_')}.1"


def search_target(query: str, kind: str) -> str:
    if kind == "song":
        return f"ytsearch{search_count}:{query}"

    return (
        "https://www.youtube.com/results?search_query="
        f"{urllib.parse.quote_plus(query)}&sp={search_filters[kind]}"
    )


def parse_search(text: str) -> list[media_item]:
    """yt-dlp -J --flat-playlist output: the entries, as far as each says."""
    return [
        media_item(
            title=entry.get("title") or "(제목 없음)",
            url=entry.get("url") or f"https://www.youtube.com/watch?v={entry['id']}",
            channel=entry.get("channel") or entry.get("uploader"),
            duration_seconds=entry.get("duration"),
        )
        for entry in json.loads(text)["entries"][:search_count]
    ]


class mpv_process:
    """The resident mpv and its JSON IPC (one short connection per request)."""

    def __init__(self, argv: list[str], socket: Path) -> None:
        self.argv = argv
        self.socket = socket
        self.process: asyncio.subprocess.Process | None = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def ensure_running(self) -> None:
        if self.running:
            return

        self.socket.unlink(missing_ok=True)
        self.process = await asyncio.create_subprocess_exec(
            *self.argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        for _ in range(50):
            if self.socket.exists():
                return

            await asyncio.sleep(0.1)

        raise media_error("재생기(mpv)가 뜨지 않았어요")

    async def exchange(self, request: dict, until: Callable[[dict], bool], timeout_seconds: float) -> dict:
        reader, writer = await asyncio.open_unix_connection(str(self.socket))

        try:
            writer.write((json.dumps(request) + "\n").encode())
            await writer.drain()

            async with asyncio.timeout(timeout_seconds):
                while True:
                    line = await reader.readline()

                    if line == b"":
                        raise media_error("재생기(mpv)가 응답 없이 끊겼어요")

                    message = json.loads(line)

                    if until(message):
                        return message
        finally:
            writer.close()

    async def command(self, *args: Any) -> Any:
        reply = await self.exchange(
            {"command": list(args), "request_id": 1}, lambda message: message.get("request_id") == 1, 5.0
        )

        if reply["error"] != "success":
            raise media_error(f"재생기 명령 실패: {args[0]} ({reply['error']})")

        return reply.get("data")

    async def property(self, name: str) -> Any:
        """None while the property has no value (nothing loaded, a live stream's duration)."""
        reply = await self.exchange(
            {"command": ["get_property", name], "request_id": 1},
            lambda message: message.get("request_id") == 1,
            5.0,
        )

        if reply["error"] == "property unavailable":
            return None

        if reply["error"] != "success":
            raise media_error(f"재생기 상태를 못 읽었어요: {name} ({reply['error']})")

        return reply["data"]

    async def load(self, url: str, options: str, timeout_seconds: float) -> bool:
        """True once it plays, False if still loading at the timeout. A failed load raises.

        options: mpv per-file options, "key=value,..." ("" for none; mpv 0.38+ loadfile).
        """

        def settled(message: dict) -> bool:
            if message.get("request_id") == 1:
                return message["error"] != "success"

            # A playlist ends its own entry with reason "redirect", and a replaced
            # track with "stop"; only "error" is a failure.
            return message.get("event") == "file-loaded" or (
                message.get("event") == "end-file" and message.get("reason") == "error"
            )

        try:
            message = await self.exchange(
                {"command": ["loadfile", url, "replace", -1, options], "request_id": 1}, settled, timeout_seconds
            )
        except TimeoutError:
            return False

        if message.get("event") == "file-loaded":
            return True

        raise media_error(
            "틀지 못했어요. 주소가 틀렸거나, 라이브가 지금 방송 중이 아니거나, 유튜브가 막았을 수 있어요"
            f" ({message.get('file_error') or message.get('error')})"
        )


class media_player:
    def __init__(self, mac: str, yt_dlp: str, mpv: mpv_like, run: command_runner, fetch: url_fetcher) -> None:
        self.mac = mac
        self.yt_dlp = yt_dlp
        self.mpv = mpv
        self.run = run
        self.fetch = fetch

    async def search(self, query: str, kind: str) -> list[media_item]:
        if kind not in search_kinds:
            raise media_error(f"검색 종류는 {', '.join(search_kinds)} 중 하나예요 (받은 것: {kind})")

        code, stdout, stderr = await self.run(
            [self.yt_dlp, "-J", "--flat-playlist", "--playlist-end", str(search_count), search_target(query, kind)],
            search_timeout_seconds,
        )

        if code != 0:
            raise media_error(f"유튜브 검색이 실패했어요 ({stderr.strip()[-200:]})")

        return parse_search(stdout)

    async def connect_speaker(self) -> None:
        # Asked first: `bluetoothctl connect` on a speaker that is already
        # connected fails with br-connection-busy (BlueZ 5.82, RPi 2026-12-05).
        _, info, _ = await self.run(["bluetoothctl", "info", self.mac], connect_timeout_seconds)
        refused = ""

        if "Connected: yes" not in info:
            code, stdout, stderr = await self.run(["bluetoothctl", "connect", self.mac], connect_timeout_seconds)
            # Not final: a connection already on its way is also "busy". The node decides.
            refused = "" if code == 0 else (stdout + stderr).strip()[-200:]

        # The output node appears a moment after the link. Without it, whether a
        # pinned --audio-device falls back to the default (the ReSpeaker) is
        # unverified, so no node means no play.
        node = sink_for(self.mac).removeprefix("pipewire/").removesuffix(".1")

        for _ in range(node_wait_tries):
            code, stdout, _ = await self.run(["pw-cli", "ls", "Node"], connect_timeout_seconds)

            if code == 0 and node in stdout:
                return

            await asyncio.sleep(node_wait_seconds)

        if refused != "":
            raise media_error(f"미디어 스피커(클로바)에 연결하지 못했어요. 켜져 있나요? ({refused})")

        raise media_error("미디어 스피커(클로바)에 연결은 됐는데 소리 출력이 안 보여요")

    async def play_youtube(self, url: str) -> bool:
        """True once it plays, False if it is still loading after load_timeout_seconds."""
        is_search = re.match(r"ytsearch\d*:", url) is not None
        parsed = urllib.parse.urlparse(url)

        if not is_search and not (parsed.scheme in ("https", "http") and parsed.hostname in youtube_hosts):
            raise media_error(f"유튜브 주소나 ytsearch 검색어만 틀 수 있어요. 라디오 방송은 media_radio로 (받은 것: {url})")

        await self.connect_speaker()
        await self.mpv.ensure_running()

        # mpv opens a bare "ytsearch1:..." as a file ("No such file"); the ytdl://
        # prefix hands it to yt-dlp (RPi 2026-12-06).
        return await self.mpv.load(f"ytdl://{url}" if is_search else url, "", load_timeout_seconds)

    async def play_radio(self, station: str) -> bool:
        """True once it plays, False if it is still loading after load_timeout_seconds."""
        if station not in radio_stations:
            raise media_error(f"모르는 방송국이에요 (받은 것: {station})")

        entry = radio_stations[station]

        try:
            url = await entry.resolve(self.fetch)
        except (httpx.HTTPError, ValueError, LookupError) as error:
            raise media_error(f"{entry.label} 서버에서 방송 주소를 받지 못했어요 ({type(error).__name__}: {error})") from error

        if not url.startswith(("https://", "http://")):
            raise media_error(f"{entry.label} 서버가 방송 주소 대신 다른 걸 줬어요 ({url[:80]})")

        await self.connect_speaker()
        await self.mpv.ensure_running()

        return await self.mpv.load(url, f"force-media-title={entry.label}", load_timeout_seconds)

    def require_running(self) -> None:
        if not self.mpv.running:
            raise media_error("지금 재생 중인 게 없어요")

    async def control(self, action: str) -> None:
        self.require_running()
        commands = {
            "pause": ("set_property", "pause", True),
            "resume": ("set_property", "pause", False),
            "stop": ("stop",),
            "next": ("playlist-next",),
            "previous": ("playlist-prev",),
        }

        if action not in commands:
            raise media_error(f"제어는 {', '.join(controls)} 중 하나예요 (받은 것: {action})")

        await self.mpv.command(*commands[action])

    async def set_volume(self, level: int) -> None:
        if not 0 <= level <= 100:
            raise media_error(f"볼륨은 0~100이에요 (받은 것: {level})")

        self.require_running()
        await self.mpv.command("set_property", "volume", level)

    async def status(self) -> media_status | None:
        if not self.mpv.running or await self.mpv.property("idle-active"):
            return None

        return media_status(
            title=await self.mpv.property("media-title"),
            url=await self.mpv.property("path"),
            position_seconds=await self.mpv.property("time-pos"),
            duration_seconds=await self.mpv.property("duration"),
            paused=await self.mpv.property("pause"),
            volume=await self.mpv.property("volume"),
            playlist_position=await self.mpv.property("playlist-pos-1"),
            playlist_count=await self.mpv.property("playlist-count"),
        )


def make_media_player(mac: str, yt_dlp: str) -> media_player:
    mpv = mpv_process(
        [
            "mpv",
            "--idle=yes",
            "--no-video",
            "--no-terminal",
            f"--input-ipc-server={socket_path}",
            f"--audio-device={sink_for(mac)}",
            "--ytdl-format=bestaudio",
            f"--script-opts=ytdl_hook-ytdl_path={yt_dlp}",
            "--ytdl-raw-options=playlist-end=30",
            f"--volume={initial_volume}",
        ],
        socket_path,
    )

    return media_player(mac, yt_dlp, mpv, run_command, fetch_url)
