from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.all import *
from astrbot.api.star import Context, Star, register
from astrbot.api import logger

from .lifebuddy.advice import handle_advice
from .lifebuddy.aliases import AliasStore
from .lifebuddy.ask import handle_ask
from .lifebuddy.dib import handle_dib
from .lifebuddy.fight import handle_fight
from .lifebuddy.fudu import handle_fudu, handle_jiju, process_group_chat
from .lifebuddy.help_cmd import handle_help
from .lifebuddy.identity import (
    deny_public_extras,
    handle_nick,
    inject_speaker_prompt,
    inject_vision,
    is_public_group,
    is_self_message,
    observe,
    stop_event,
)
from .lifebuddy.image_cache import ImageCache
from .lifebuddy.lists import NumberedCache
from .lifebuddy.netease import NeteaseCloudMusicAPI
from .lifebuddy.pack import handle_pack
from .lifebuddy.rb_cmd import RbRuntime, handle_rb
from .lifebuddy.rbdx import RbdxAPI
from .lifebuddy.rbdx_cmd import handle_rbdx
from .lifebuddy.recommend import handle_recommend
from .lifebuddy.release_cmd import handle_release
from .lifebuddy.reply_image import pending_qq_images, recover_qq_reply_images
from .lifebuddy.settings import Settings
from .lifebuddy.sleep import handle_sleep, handle_sleep_wake
from .lifebuddy.song import SongRuntime, handle_natural_song
from .lifebuddy.store import BuddyStore
from .lifebuddy.symmetry import handle_symmetry, ingest_event_image
from .lifebuddy.bm_cmd import handle_bm
from .lifebuddy.top_cmd import handle_bottom, handle_top
from .lifebuddy.weather import WeatherClient, handle_city, handle_weather


@register("lifebuddy", "Isaax", "生活好基友", "1.2.13")
class LifeBuddy(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.config = config
        self.settings = Settings.from_config(config)
        self.store = BuddyStore()
        self.aliases = AliasStore.load()
        self.netease = NeteaseCloudMusicAPI()
        self.rbdx = RbdxAPI(self.settings)
        self.advice_cache = NumberedCache()
        self.fight_cache = NumberedCache()
        self.song_runtime = SongRuntime(self.aliases, self.netease, self.rbdx, self.settings)
        self.rb_runtime = RbRuntime(self.aliases, self.rbdx, self.settings, self.store, self.context)
        self.images = ImageCache()
        self.weather = WeatherClient(self.settings.rbdx_http_proxy)
        proxy = self.settings.rbdx_http_proxy or "-"
        if self.settings.rbdx_http_proxy.lower().startswith("socks"):
            logger.warning("rbdx_http_proxy 是 SOCKS，aiohttp 用不了，请改 Clash 的 HTTP/Mixed 端口")
        logger.info(
            "lifebuddy ready, db=%s aliases=%s proxy=%s image_base=%s",
            self.store.path,
            len(self.aliases.entries),
            proxy,
            self.settings.rbdx_image_base,
        )

    @filter.command("help")
    async def help_cmd(self, event: AstrMessageEvent):
        """帮助：/help  /help rbdx"""
        stop_event(event)
        async for result in handle_help(event, self.settings):
            yield result

    def _public_blocked(self, event: AstrMessageEvent) -> bool:
        return deny_public_extras(event, self.settings, self.context)

    @filter.command("ask")
    async def ask(self, event: AstrMessageEvent):
        """ask"""
        observe(event, self.store)
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_ask(event, self.store):
            yield result

    @filter.command("rb")
    async def rb(self, event: AstrMessageEvent):
        """RBDX 查询 / 绑号"""
        stop_event(event)
        async for result in handle_rb(event, self.rb_runtime):
            yield result

    @filter.command("rbdx")
    async def rbdx_random(self, event: AstrMessageEvent):
        """随机曲，可选 arcade/test 和等级"""
        observe(event, self.store)
        stop_event(event)
        try:
            async for result in handle_rbdx(event, self.rbdx, self.settings):
                yield result
        except Exception as exc:
            logger.warning("rbdx failed: %s", exc)
            yield event.plain_result("自制谱列表暂时连不上")

    @filter.command("recommend")
    async def recommend(self, event: AstrMessageEvent):
        """散包：/recommend  /recommend exact  /recommend all"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_recommend(event, self.rbdx, self.settings):
            yield result

    @filter.command("pack")
    async def pack(self, event: AstrMessageEvent):
        """排包：/pack  /pack add  /pack song"""
        stop_event(event)
        parts = event.message_str.split()
        args = parts[1:] if parts else []
        async for result in handle_pack(event, self.rb_runtime, args):
            yield result

    @filter.command("release")
    async def release_cmd(self, event: AstrMessageEvent):
        """已发布谱面：/release [@成员或QQ号或谱师别名] [等级或档位]"""
        stop_event(event)
        if self._public_blocked(event):
            return
        observe(event, self.store)
        async for result in handle_release(event, self.store, self.rbdx):
            yield result

    @filter.command("top")
    async def top_cmd(self, event: AstrMessageEvent):
        """物量榜：/top note 13  /top density 8"""
        stop_event(event)
        if self._public_blocked(event):
            return
        parts = event.message_str.split()
        args = parts[1:] if parts else []
        async for result in handle_top(event, self.store, self.rbdx, args):
            yield result

    @filter.command("bottom")
    async def bottom_cmd(self, event: AstrMessageEvent):
        """物量榜：/bottom note 12  /bottom density 15"""
        stop_event(event)
        if self._public_blocked(event):
            return
        parts = event.message_str.split()
        args = parts[1:] if parts else []
        async for result in handle_bottom(event, self.store, self.rbdx, args):
            yield result

    @filter.command("bm")
    async def bm_cmd(self, event: AstrMessageEvent):
        """定级：/bm b 300 120"""
        stop_event(event)
        if self._public_blocked(event):
            return
        parts = event.message_str.split()
        args = parts[1:] if parts else []
        async for result in handle_bm(event, self.store, self.rbdx, args):
            yield result

    @filter.command("nick")
    async def nick(self, event: AstrMessageEvent):
        """QQ 称呼：/nick 上帝  或  /nick set <QQ> 上帝"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_nick(event, self.store, self.context):
            yield result

    @filter.command("dib")
    async def dib(self, event: AstrMessageEvent):
        """口香：/dib 看自己  /dib <曲名>  /dib list"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_dib(event, self.store, self.rbdx, self.context):
            yield result

    @filter.command("advice")
    async def advice(self, event: AstrMessageEvent):
        """审核：/advice  /advice 未评  /advice <编号> 1 正文"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_advice(
            event, self.store, self.rbdx, self.settings, self.advice_cache
        ):
            yield result

    @filter.command("fight")
    async def fight(self, event: AstrMessageEvent):
        """打架：/fight  /fight 未投  /fight <编号>  /fight <编号> <展示值>"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_fight(event, self.store, self.rbdx, self.fight_cache):
            yield result

    @filter.command("复读", alias={"fudu"})
    async def fudu_cmd(self, event: AstrMessageEvent):
        """复读排行 / 复读链"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_fudu(event, self.store):
            yield result

    @filter.command("金句", alias={"jiju"})
    async def jiju_cmd(self, event: AstrMessageEvent):
        """昨日金句 / 近7天 / 历史最长"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_jiju(event, self.store):
            yield result

    @filter.command("city", alias={"城市"})
    async def city_cmd(self, event: AstrMessageEvent):
        """所在城市：/city 上海"""
        stop_event(event)
        async for result in handle_city(event, self.store):
            yield result

    @filter.command("weather", alias={"天气"})
    async def weather_cmd(self, event: AstrMessageEvent):
        """天气：/weather  或 /weather 上海"""
        stop_event(event)
        async for result in handle_weather(event, self.store, self.weather):
            yield result

    @filter.command("sleep", alias={"睡觉"})
    async def sleep_cmd(self, event: AstrMessageEvent):
        """睡觉：/sleep"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_sleep(event, self.store):
            yield result

    @filter.command("左对称", alias={"对称左", "对称"})
    async def sym_left(self, event: AstrMessageEvent):
        """左对称：[比例0-100，默认50]"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_symmetry(event, self.images, "left"):
            yield result

    @filter.command("右对称", alias={"对称右"})
    async def sym_right(self, event: AstrMessageEvent):
        """右对称：[比例0-100，默认50]"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_symmetry(event, self.images, "right"):
            yield result

    @filter.command("上对称", alias={"对称上"})
    async def sym_top(self, event: AstrMessageEvent):
        """上对称：[比例0-100，默认50]"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_symmetry(event, self.images, "top"):
            yield result

    @filter.command("下对称", alias={"对称下"})
    async def sym_bottom(self, event: AstrMessageEvent):
        """下对称：[比例0-100，默认50]"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_symmetry(event, self.images, "bottom"):
            yield result

    @filter.command("倒放")
    async def gif_reverse(self, event: AstrMessageEvent):
        """动图倒放"""
        stop_event(event)
        if self._public_blocked(event):
            return
        async for result in handle_symmetry(event, self.images, "reverse"):
            yield result

    # 旧版 AstrBot 没有此钩子，仍可加载其他功能。
    if hasattr(filter, "on_waiting_llm_request"):
        @filter.on_waiting_llm_request()
        async def prepare_reply_images(self, event: AstrMessageEvent):
            if event.get_platform_name() != "aiocqhttp" or event.get_extra("provider_request"):
                return
            pending = list(pending_qq_images(event))
            if not pending:
                return
            if self._public_blocked(event):
                stop_event(event)
                return
            await recover_qq_reply_images(event, self.images, pending)

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req):
        if self._public_blocked(event):
            stop_event(event)
            return
        inject_speaker_prompt(event, req, self.store)
        if event.get_extra("lifebuddy_reply_recovered", False):
            # AstrBot 构建请求时已经读取了恢复后的图片。
            return
        try:
            await inject_vision(event, req, self.images)
        except Exception as exc:
            logger.warning("inject vision failed: %s", exc)

    @event_message_type(EventMessageType.ALL)
    async def on_all_message(self, event: AstrMessageEvent):
        """来首 / 是什么歌；顺便存图给对称用"""
        observe(event, self.store)
        if not is_self_message(event):
            try:
                async for result in handle_sleep_wake(event, self.store):
                    yield result
            except Exception as exc:
                logger.warning("sleep wake failed: %s", exc)
        msg = event.message_str or ""
        natural_song = (msg.startswith("来首") and len(msg) >= 2) or (
            msg.endswith("是什么歌") and len(msg) >= 4
        )
        if natural_song:
            stop_event(event)
            if self._public_blocked(event):
                return
        try:
            await ingest_event_image(event, self.images)
        except Exception as exc:
            logger.warning("ingest image failed: %s", exc)
        try:
            async for result in handle_natural_song(event, self.song_runtime):
                yield result
        except Exception as exc:
            logger.warning("on_all_message failed: %s", exc)
        if not is_public_group(event, self.settings):
            try:
                async for result in process_group_chat(event, self.store, self.context):
                    yield result
            except Exception as exc:
                logger.warning("group chat extras failed: %s", exc)

    async def terminate(self):
        await self.netease.close()
        await self.rbdx.close()
        await self.weather.close()
        self.store.close()
