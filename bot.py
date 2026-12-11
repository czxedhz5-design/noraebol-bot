#!/usr/bin/env python3
"""
노래볼 - 가벼운 디스코드 음악 봇 (FadeHost 무료 플랜용)
- 명령어를 몰라도 됩니다. 봇이 서버마다 "노래볼-음악" 텍스트 채널을
  자동으로 만들고, 거기에 노래 제목만 plain text로 치면 바로 재생합니다.
  예) 미우의 사랑이지 말입니다
- 채널 아래쪽 버튼으로도 건너뛰기 / 일시정지 / 이어하기 / 정지를 할 수 있습니다.
- 슬래시 명령어도 그대로 됩니다.
  /재생 : 노래 제목 또는 유튜브 / 유튜브 뮤직 / 사운드클라우드 링크 재생
  /건너뛰기 : 지금 재생 중인 곡을 건너뜁니다
  /정지 : 재생을 멈추고 음성 채널에서 나갑니다
- 토큰은 환경 변수 DISCORD_TOKEN에서만 읽습니다. 코드에 토큰을 적지 마세요.
- 데이터베이스가 없습니다. 대기열은 메모리(딕셔너리)에만 있습니다.
"""
import asyncio
import json
import logging
import os
import shutil
import sys
import urllib.parse
import urllib.request

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("noraebol")

TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()

# 명령어 없이 쓰는 음악 채널 이름 (서버마다 봇이 자동으로 만듭니다)
MUSIC_CHANNEL_NAME = "노래볼-음악"

# yt-dlp: 다운로드하지 않고 스트리밍만 합니다.
YTDL_OPTIONS = {
    "format": "bestaudio/best",
    "quiet": True,
    "noplaylist": True,
    "default_search": "ytsearch",
    "extract_flat": False,
    "no_warnings": True,
    "source_address": "0.0.0.0",
    # 유튜브가 가끔 봇 차단을 걸 수 있습니다. 쿠키는 사용하지 않습니다.
    "retries": 2,
}

FFMPEG_BEFORE_OPTIONS = (
    "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
)
FFMPEG_OPTIONS = {"before_options": FFMPEG_BEFORE_OPTIONS, "options": "-vn"}

intents = discord.Intents.default()
# 음성 채널 참가 여부를 확인하는 데 필요합니다.
intents.voice_states = True
# 음악 채널에 친 plain text 노래 제목을 읽으려면 필요합니다.
# 개발자 포털에서도 Message Content Intent가 이미 켜져 있습니다.
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

# 길드 ID -> 대기 중인 곡 목록 (메모리 전용, 재시작하면 사라집니다)
queues: dict[int, list[dict]] = {}
# 길드 ID -> 지금 재생 중인 곡
now_playing: dict[int, dict] = {}
# 길드 ID -> 알림을 보낼 텍스트 채널 ID
text_channels: dict[int, int] = {}


def _is_url(text: str) -> bool:
    return text.startswith("http://") or text.startswith("https://")


def _extract_with(opts: dict, search: str):
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(search, download=False)


def _pick_entry(info):
    if not info:
        raise ValueError("검색 결과가 없습니다.")
    if "entries" in info:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise ValueError("검색 결과가 없습니다.")
        info = entries[0]
    audio_url = info.get("url")
    if not audio_url:
        raise ValueError("오디오 주소를 가져오지 못했습니다.")
    return info


async def fetch_song(query: str) -> dict:
    """제목/링크를 받아 오디오 정보를 가져옵니다. (블로킹 작업이라 스레드에서 실행)

    유튜브가 이 서버를 봇으로 의심해 막을 때가 있어서(2026-12-11 FadeHost
    로그: "Sign in to confirm you're not a bot"), 순서대로 우회합니다.
    1) 유튜브 플레이어 클라이언트를 바꿔가며 시도
    2) SoundCloud 검색
    3) Piped API로 오디오 주소 직접 가져오기
    """
    query = query.strip()
    is_url = _is_url(query)
    search = query if is_url else f"ytsearch1:{query}"
    last_err = "유튜브 검색 실패"

    # 1) 유튜브: 플레이어 클라이언트 순회
    for pc in ("android", "web", "ios", "tv", "web_safari", "mweb", "tv_embedded"):
        opts = dict(YTDL_OPTIONS)
        opts["extractor_args"] = {"youtube": {"player_client": [pc]}}
        try:
            info = await asyncio.to_thread(_extract_with, opts, search)
            info = _pick_entry(info)
            log.info("유튜브 재생 (%s): %s", pc, info.get("title"))
            return {
                "title": info.get("title") or query,
                "url": info["url"],
                "webpage_url": info.get("webpage_url") or query,
                "duration": info.get("duration"),
            }
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            log.warning("유튜브 검색 실패 (%s): %s", pc, last_err)

    # 2) SoundCloud 검색 (제목 검색일 때만)
    if not is_url:
        try:
            info = await asyncio.to_thread(
                _extract_with, YTDL_OPTIONS, f"scsearch1:{query}"
            )
            info = _pick_entry(info)
            log.info("SoundCloud 우회 성공: %s", info.get("title"))
            return {
                "title": info.get("title") or query,
                "url": info["url"],
                "webpage_url": info.get("webpage_url") or query,
                "duration": info.get("duration"),
            }
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            log.warning("SoundCloud 우회 실패: %s", last_err)

    # 3) Piped API (제목 검색일 때만)
    if not is_url:
        for base in ("https://piped.video", "https://piped.adminforge.de"):
            try:
                def _piped():
                    qs = urllib.parse.urlencode({"q": query, "filter": "videos"})
                    with urllib.request.urlopen(
                        base + "/api/v1/search?" + qs, timeout=15
                    ) as r:
                        items = json.load(r)
                    vid = None
                    for it in items:
                        if it.get("type") == "stream" and str(
                            it.get("url", "")
                        ).startswith("/watch?v="):
                            vid = it["url"].split("v=")[1].split("&")[0]
                            break
                    if not vid:
                        raise ValueError("Piped 검색 결과 없음")
                    with urllib.request.urlopen(
                        base + "/api/v1/streams/" + vid, timeout=15
                    ) as r:
                        return json.load(r)

                st = await asyncio.to_thread(_piped)
                aud = (st.get("audioStreams") or [None])[0]
                if aud and aud.get("url"):
                    log.info("Piped 우회 성공: %s", st.get("title", query))
                    return {
                        "title": st.get("title", query),
                        "url": aud["url"],
                        "webpage_url": "https://www.youtube.com/watch?v=" + st.get("id", ""),
                        "duration": st.get("duration"),
                    }
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                log.warning("Piped 우회 실패(%s): %s", base, last_err)

    raise ValueError(f"노래를 가져오지 못했어요. (유튜브 차단: {last_err[:100]})")


def format_duration(seconds) -> str:
    if not seconds:
        return ""
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def play_next(guild_id: int, voice_client: discord.VoiceClient) -> None:
    """대기열의 다음 곡을 재생합니다. after 콜백에서 호출되므로 별도 태스크로 띄웁니다."""
    if not voice_client or not voice_client.is_connected():
        queues.pop(guild_id, None)
        now_playing.pop(guild_id, None)
        return
    queue = queues.get(guild_id, [])
    if not queue:
        now_playing.pop(guild_id, None)
        return
    song = queue.pop(0)
    now_playing[guild_id] = song
    try:
        source = discord.FFmpegPCMAudio(song["url"], **FFMPEG_OPTIONS)
    except Exception:  # ffmpeg가 없거나 오디오 주소를 열 수 없는 경우
        log.exception("FFmpeg 오디오를 만들지 못했습니다.")
        bot.loop.create_task(_announce(guild_id, "오디오를 시작하지 못했습니다. ffmpeg가 설치되어 있는지 확인해 주세요."))
        return

    def _after(error):
        if error:
            log.warning("재생 중 오류: %s", error)
        # 다음 곡은 이벤트 루프에서 재생합니다.
        bot.loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(_play_next_async(guild_id))
        )

    voice_client.play(source, after=_after)
    duration = format_duration(song.get("duration"))
    suffix = f" ({duration})" if duration else ""
    bot.loop.create_task(
        _announce(guild_id, f"지금 재생 중: **{song['title']}**{suffix}")
    )


async def _play_next_async(guild_id: int) -> None:
    guild = bot.get_guild(guild_id)
    if not guild:
        return
    voice_client = guild.voice_client
    if voice_client:
        play_next(guild_id, voice_client)


async def _announce(guild_id: int, message: str) -> None:
    channel_id = text_channels.get(guild_id)
    if not channel_id:
        return
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception:
            return
    try:
        await channel.send(message)
    except Exception:
        log.warning("알림을 보내지 못했습니다. (길드 %s)", guild_id)


async def play_song_query(
    guild: discord.Guild | None,
    member: discord.Member | None,
    query: str,
    announce_channel_id: int,
) -> str:
    """슬래시 /재생과 음악 채널 plain text가 공유하는 재생 로직.

    노래를 검색하고, 작성자가 있는 음성 채널에 들어가서 바로 재생하거나
    대기열에 넣습니다. 결과를 한국어로 한 문장(들)으로 돌려줍니다.
    """
    if guild is None or member is None:
        return "이 기능은 서버 안에서만 쓸 수 있어요."
    voice_state = getattr(member, "voice", None)
    if not voice_state or not voice_state.channel:
        return "먼저 음성 채널에 들어가 주세요. 그 다음에 노래 제목을 치면 제가 그 채널로 들어갈게요."
    channel = voice_state.channel
    guild_id = guild.id
    text_channels[guild_id] = announce_channel_id

    try:
        song = await fetch_song(query.strip())
    except Exception as exc:
        log.warning("곡 검색 실패 (%s): %s", query, exc)
        return (
            "그 노래를 찾지 못했어요. 제목을 다시 입력하거나, 유튜브 / 사운드클라우드 링크를 그대로 붙여넣어 보세요.\n"
            "유튜브가 가끔 봇 접속을 막을 때가 있는데, 그럴 때는 사운드클라우드나 직접 오디오 링크가 더 잘 될 수 있어요."
        )

    voice_client = guild.voice_client
    if voice_client is None:
        # 디스코드 음성 서버 연결이 가끔 한 번에 안 될 때가 있어서 3번까지 다시 시도합니다.
        # (2026-12-11 로그: WSServerHandshakeError 404 - 음성 게이트웨이 연결 실패)
        last_exc = None
        for attempt in range(3):
            try:
                voice_client = await channel.connect()
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                log.warning("음성 채널 접속 실패 (%d/3): %s", attempt + 1, exc)
                await asyncio.sleep(3)
        if voice_client is None:
            log.exception("음성 채널 접속 실패", exc_info=last_exc)
            return (
                "음성 채널에 들어가지 못했어요. 디스코드 음성 서버 연결이 안 된 거예요. "
                "잠깐 기다렸다 다시 해보거나, 다른 음성 채널에서 해보세요. "
                "그래도 안 되면 그 음성 채널에서 노래볼에게 '연결하기'와 '말하기' 권한이 있는지 확인해 주세요."
            )
    elif voice_client.channel != channel:
        try:
            await voice_client.move_to(channel)
        except Exception:
            log.exception("음성 채널 이동 실패")
            return "음성 채널로 이동하지 못했어요."

    queue = queues.setdefault(guild_id, [])
    if voice_client.is_playing() or voice_client.is_paused() or queue:
        queue.append(song)
        return f"대기열에 추가했어요: **{song['title']}** (대기 {len(queue)}곡)"

    # 바로 재생합니다.
    queue.append(song)
    play_next(guild_id, voice_client)
    duration = format_duration(song.get("duration"))
    suffix = f" ({duration})" if duration else ""
    return f"재생합니다: **{song['title']}**{suffix}"


# ---------------------------------------------------------------------------
# 음악 채널 + 버튼 컨트롤 패널 (persistent view, 재시작 후에도 동작)
# ---------------------------------------------------------------------------

def make_control_embed() -> discord.Embed:
    return discord.Embed(
        title="🎵 노래볼 음악 채널",
        description=(
            "여기에 노래 제목만 치면 바로 재생돼요. 먼저 음성 채널에 들어가 주세요.\n\n"
            "예) 미우의 사랑이지 말입니다\n\n"
            "아래 버튼으로도 건너뛰기 / 일시정지 / 이어하기 / 정지를 할 수 있어요.\n"
            "슬래시 명령어 /재생, /건너뛰기, /정지도 그대로 됩니다."
        ),
        colour=discord.Colour.blurple(),
    )


class MusicControlView(discord.ui.View):
    """재시작 후에도 살아 있는 버튼 패널. timeout=None + 고정 custom_id."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="⏭ 건너뛰기", style=discord.ButtonStyle.primary,
        custom_id="noraebol_skip",
    )
    async def skip_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        voice_client = interaction.guild.voice_client if interaction.guild else None
        if not voice_client or not (voice_client.is_playing() or voice_client.is_paused()):
            await interaction.response.send_message("지금 재생 중인 곡이 없어요.", ephemeral=True)
            return
        voice_client.stop()  # after 콜백이 다음 곡을 재생합니다.
        await interaction.response.send_message("다음 곡으로 건너뜁니다.", ephemeral=True)

    @discord.ui.button(
        label="⏸ 일시정지", style=discord.ButtonStyle.secondary,
        custom_id="noraebol_pause",
    )
    async def pause_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        voice_client = interaction.guild.voice_client if interaction.guild else None
        if not voice_client or not voice_client.is_playing():
            await interaction.response.send_message("지금 재생 중인 곡이 없어요.", ephemeral=True)
            return
        if voice_client.is_paused():
            await interaction.response.send_message("이미 일시정지 중이에요.", ephemeral=True)
            return
        voice_client.pause()
        await interaction.response.send_message("일시정지했어요. 이어하기 버튼을 누르면 다시 재생돼요.", ephemeral=True)

    @discord.ui.button(
        label="▶ 이어하기", style=discord.ButtonStyle.success,
        custom_id="noraebol_resume",
    )
    async def resume_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        voice_client = interaction.guild.voice_client if interaction.guild else None
        if not voice_client or not voice_client.is_paused():
            await interaction.response.send_message("일시정지 중인 곡이 없어요.", ephemeral=True)
            return
        voice_client.resume()
        await interaction.response.send_message("다시 재생합니다.", ephemeral=True)

    @discord.ui.button(
        label="⏹ 정지", style=discord.ButtonStyle.danger,
        custom_id="noraebol_stop",
    )
    async def stop_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        guild = interaction.guild
        if guild is not None:
            queues.pop(guild.id, None)
            now_playing.pop(guild.id, None)
        voice_client = guild.voice_client if guild else None
        if voice_client and voice_client.is_connected():
            await voice_client.disconnect()
        await interaction.response.send_message("재생을 멈추고 나갑니다.", ephemeral=True)


async def ensure_music_channel(guild: discord.Guild) -> discord.TextChannel | None:
    """서버에 노래볼-음악 채널이 없으면 만들고, 컨트롤 패널을 보냅니다."""
    channel = discord.utils.get(guild.text_channels, name=MUSIC_CHANNEL_NAME)
    if channel is None:
        try:
            channel = await guild.create_text_channel(
                MUSIC_CHANNEL_NAME,
                topic="노래 제목만 치면 바로 재생돼요. 먼저 음성 채널에 들어가 주세요.",
                reason="노래볼 음악 채널 자동 생성",
            )
            log.info("음악 채널을 만들었습니다. (길드 %s)", guild.id)
        except discord.Forbidden:
            log.warning(
                "음악 채널을 만들 권한이 없습니다. (길드 %s) "
                "봇에게 채널 관리 권한을 주세요.",
                guild.id,
            )
            return None
        except discord.HTTPException:
            log.exception("음악 채널을 만들지 못했습니다. (길드 %s)", guild.id)
            return None
    text_channels[guild.id] = channel.id
    # 재시작할 때마다 패널이 중복으로 쌓이지 않게, 이미 있는 패널은 다시 보내지 않습니다.
    try:
        async for message in channel.history(limit=20):
            if message.author == bot.user and any(
                embed.title == "🎵 노래볼 음악 채널" for embed in message.embeds
            ):
                return channel
    except discord.Forbidden:
        log.warning("음악 채널 메시지를 확인할 권한이 없습니다. (길드 %s)", guild.id)
    except discord.HTTPException:
        log.exception("음악 채널 메시지를 확인하지 못했습니다. (길드 %s)", guild.id)
    try:
        await channel.send(embed=make_control_embed(), view=MusicControlView())
    except discord.Forbidden:
        log.warning("음악 채널에 메시지를 보낼 권한이 없습니다. (길드 %s)", guild.id)
    except discord.HTTPException:
        log.exception("음악 채널에 컨트롤 패널을 보내지 못했습니다. (길드 %s)", guild.id)
    return channel


async def _setup_hook() -> None:
    # 재시작 후에도 버튼이 동작하도록 persistent view를 등록합니다.
    bot.add_view(MusicControlView())


bot.setup_hook = _setup_hook


@bot.event
async def on_ready():
    try:
        synced = await bot.tree.sync()
        log.info("슬래시 명령어 %d개를 동기화했습니다.", len(synced))
    except Exception:
        log.exception("슬래시 명령어 동기화에 실패했습니다.")
    log.info("%s 로 로그인했습니다. (ID: %s)", bot.user, bot.user.id if bot.user else "?")
    if not shutil.which("ffmpeg"):
        log.warning("ffmpeg를 찾지 못했습니다. 음악 재생이 안 될 수 있습니다.")
    else:
        log.info("ffmpeg를 찾았습니다: %s", shutil.which("ffmpeg"))
    for guild in list(bot.guilds):
        await ensure_music_channel(guild)


@bot.event
async def on_guild_join(guild: discord.Guild):
    await ensure_music_channel(guild)


@bot.event
async def on_message(message: discord.Message):
    # 봇 메시지와 DM은 무시합니다.
    if message.author.bot or message.guild is None:
        return
    # 음악 채널이 아니면 아무것도 하지 않습니다.
    if message.channel.name != MUSIC_CHANNEL_NAME:
        return
    content = message.content.strip()
    # / 나 ! 로 시작하는 메시지는 명령어로 보고 무시합니다.
    if not content or content.startswith("/") or content.startswith("!"):
        return
    # 너무 긴 입력은 무시합니다.
    if len(content) > 200:
        return
    # plain text 노래 제목으로 재생합니다. (예: 미우의 사랑이지 말입니다)
    reply = await play_song_query(
        message.guild, message.author, content, message.channel.id
    )
    await message.channel.send(reply)


@bot.tree.command(name="재생", description="노래 제목 또는 유튜브 / 사운드클라우드 링크를 재생합니다")
@app_commands.describe(query="노래 제목, 또는 유튜브 / 유튜브 뮤직 / 사운드클라우드 링크")
async def play_command(interaction: discord.Interaction, query: str):
    # yt-dlp 검색에 시간이 걸릴 수 있어 먼저 응답을 미룹니다.
    await interaction.response.defer()
    if interaction.guild_id is None:
        await interaction.followup.send("이 명령어는 서버 안에서만 쓸 수 있어요.")
        return
    text_channels[interaction.guild_id] = interaction.channel_id
    reply = await play_song_query(
        interaction.guild, interaction.user, query.strip(), interaction.channel_id
    )
    await interaction.followup.send(reply)


@bot.tree.command(name="건너뛰기", description="지금 재생 중인 곡을 건너뜁니다")
async def skip_command(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client if interaction.guild else None
    if not voice_client or not voice_client.is_playing():
        await interaction.response.send_message("지금 재생 중인 곡이 없어요.")
        return
    # stop()을 부르면 after 콜백이 다음 곡을 재생합니다.
    voice_client.stop()
    await interaction.response.send_message("다음 곡으로 건너뜁니다.")


@bot.tree.command(name="정지", description="재생을 멈추고 음성 채널에서 나갑니다")
async def stop_command(interaction: discord.Interaction):
    guild_id = interaction.guild_id
    if guild_id is not None:
        queues.pop(guild_id, None)
        now_playing.pop(guild_id, None)
    voice_client = interaction.guild.voice_client if interaction.guild else None
    if voice_client and voice_client.is_connected():
        await voice_client.disconnect()
    await interaction.response.send_message("재생을 멈추고 나갑니다.")


def main() -> int:
    if not TOKEN:
        print(
            "DISCORD_TOKEN 환경 변수가 없습니다.\n"
            "FadeHost 대시보드에서 환경 변수 DISCORD_TOKEN에 봇 토큰을 설정한 뒤 다시 실행해 주세요.\n"
            "토큰을 코드에 직접 적으면 안 됩니다.",
            file=sys.stderr,
        )
        return 2
    if not shutil.which("ffmpeg"):
        print(
            "경고: ffmpeg를 찾지 못했습니다. 음악 재생이 안 될 수 있습니다.",
            file=sys.stderr,
        )
    bot.run(TOKEN)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
