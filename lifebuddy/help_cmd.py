from __future__ import annotations

from astrbot.api.event import AstrMessageEvent

from .identity import group_key, is_private_chat, is_public_group
from .settings import Settings

OVERVIEW = (
    "生活好基友\n"
    "/help <指令>  看某一条的用法\n"
    "\n"
    "/ask  /rbdx  /recommend  /pack  /release  /top  /bottom  /bm  /rb  /nick  /dib  /advice  /fight  /复读  /金句  /city  /weather  /sleep\n"
    "来首XXX  XXX是什么歌"
)

OVERVIEW_PUBLIC = (
    "生活好基友\n"
    "/help <指令>  看某一条的用法\n"
    "\n"
    "/rbdx  /rb bind  /rb user  /rb song  /rb chart"
)

TOPICS: dict[str, str] = {
    "help": (
        "/help  总表\n"
        "/help <指令>  某一条的用法\n"
        "例如 /help rbdx  /help 来首"
    ),
    "help_public": (
        "/help  总表\n"
        "/help <指令>  某一条的用法\n"
        "例如 /help rbdx  /help rb"
    ),
    "ask": (
        "/ask <问题> <选项A> <选项B> …\n"
        "至少两个选项。重复的只算一个。至于怎么算的，不问为好。\n"
        "每天结果会变；问「宇宙洪荒」有惊喜"
    ),
    "rbdx": (
        "/rbdx  随机一首自制谱\n"
        "/rbdx 12  指定等级\n"
        "关键词可用 * ? 通配，或 /正则/"
    ),
    "rbdx_admin": (
        "/rbdx  随机一首自制谱\n"
        "/rbdx 12  指定等级\n"
        "/rbdx arcade  /rbdx test  /rbdx test_all  /rbdx 英国人\n"
        "/rbdx arcade ryu  随机带 ryu 的街机谱，可再加等级\n"
        "关键词可用 * ? 通配，或 /正则/\n"
        "test / test_all / 英国人 要在管理页填 wip_group_ids"
    ),
    "recommend": (
        "/recommend  从内测谱 Hard 里随机 4 首凑一个散包\n"
        "只要 14 级及以下，4 个做谱人不能重复，不看 Basic / Medium\n"
        "不含英国人（MENDES）和韩国人（Ixz&）\n"
        "/recommend exact  一首 11、一首 12，再加两首 13 或 14\n"
        "/recommend all  算上英国人和韩国人\n"
        "/recommend all exact\n"
        "要在管理页填 wip_group_ids，且本群要能看内测谱"
    ),
    "pack": (
        "/pack  接下来 4 个包\n"
        "/pack <序号>  看曲目\n"
        "/pack add <包名>  管理员，加在队尾\n"
        "/pack song <序号> <等级> <做谱人> <曲名>\n"
        "/pack done <序号>  管理员，这个包发出去了\n"
        "/pack help  排包的全部用法\n"
        "只在组内群看；录入只有管理员能做"
    ),
    "release": (
        "/release  只列我署名的已发布难度，SP 按独立谱包查作者\n"
        "多人署名须标明负责的难度，例如 甲(B/M) 乙(H)。未标明的联名谱暂不计入\n"
        "/release 12  我的全部 12 级谱，先按档位升序，同档按单边 note 数升序\n"
        "/release 12.10  只查 12 级第 10 档，附 note 数、密度和平均值\n"
        "/release @成员 [等级或档位]  也可以写 QQ 号或已登记的谱师别名\n"
        "谱师名用 /nick alias add 对齐。最多返回 30 条"
    ),
    "top": (
        "/top note [等级]  已发布谱物量最多的 10 首；不写等级=全曲\n"
        "/top density [等级]  物量密度（note/秒）最高的 10 首；不写等级=全曲\n"
        "/top length [等级]  谱面时长最长的 20 首（按歌去重）\n"
        "/top cache  看物量缓存进度\n"
        "重复查走缓存；缺缓存时自动拉 note JSON\n"
        "等级按 B/M/H 整数级，物量按单边 note；note 为 1 的空谱不列入"
    ),
    "bottom": (
        "/bottom note [等级]  已发布谱物量最少的 10 首；不写等级=全曲\n"
        "/bottom density [等级]  物量密度最低的 10 首；不写等级=全曲\n"
        "/bottom length [等级]  谱面时长最短的 20 首（按歌去重）\n"
        "缓存与 /top cache /bm 共用\n"
        "等级按 B/M/H 整数级，物量按单边 note；note 为 1 的空谱不列入"
    ),
    "bm": (
        "/bm <b|m|h|s> <note数> <时长秒>  做完谱后推荐定级\n"
        "b/m/h/s = 绿/黄/红/蓝（SP）\n"
        "在同色已发布谱里找 note、时长相近的 15 张，按档位平均成小数\n"
        "12+ 的 .x 是档位（12有10档，13有8，14有7，15有8，16有3）；没定档按1档\n"
        "推荐显示为 新（新）旧（旧）；12.N↔10.N，仅 13/14 合为旧11（13.8≡14.0→11.8）\n"
        "note 数按单边，与 /top 一致\n"
        "例如：/bm b 300 120"
    ),
    "rb": (
        "/rb bind  群里不能绑，请私聊机器人\n"
        "/rb who  看自己绑的号\n"
        "/rb who <昵称/QQ/@>  查别人绑的号\n"
        "/rb user <用户名或四位ID>  查 SKP / 总 PC\n"
        "/rb recent  最近一局，带到分钟（也可 /rb r）\n"
        "/rb unbind [QQ或用户名]  仅管理员\n"
        "/rb chart <曲名或SongID> [B/M/H/SP]  谱面图片（默认 H）\n"
        "/rb song <关键词>  只搜自制谱\n"
        "  只中一首时带夹克；超过 20 首不列\n"
        "  关键词可用 * ? 通配，或 /正则/\n"
        "/rb alias list\n"
        "/rb alias add <别名> <SongID或图片URL>\n"
        "/rb alias del <别名>  仅管理员"
    ),
    "rb_admin": (
        "/rb bind <用户ID或用户名>  管理群可直接绑，一对一不能自己换\n"
        "/rb who  看自己绑的号\n"
        "/rb who <昵称/QQ/@>  查别人绑的号\n"
        "/rb user <用户名或四位ID>  查 SKP / 总 PC\n"
        "/rb recent  最近一局，带到分钟（也可 /rb r）\n"
        "/rb unbind [QQ或用户名]  仅管理员\n"
        "/rb chart [custom|arcade|test|test_all|英国人] <曲名或SongID> [B/M/H/SP]\n"
        "/rb song [custom|arcade|test|test_all] <关键词>\n"
        "  默认搜自制+街机；开了内测群再加内测和英国人谱面\n"
        "  只中一首时带夹克；超过 20 首不列\n"
        "  关键词可用 * ? 通配，或 /正则/\n"
        "/rb alias list\n"
        "/rb alias add <别名> <SongID或图片URL>\n"
        "/rb alias del <别名>  仅管理员"
    ),
    "rb_private": (
        "/rb bind <用户ID或用户名> <密码>  一对一，绑过不能自己换\n"
        "/rb who  看自己绑的号\n"
        "/rb user <用户名或四位ID>  查 SKP / 总 PC\n"
        "/rb recent  最近一局，带到分钟（也可 /rb r）\n"
        "/rb chart <曲名或SongID> [B/M/H/SP]  谱面图片（默认 H）\n"
        "/rb song <关键词>  只搜自制谱\n"
        "  关键词可用 * ? 通配，或 /正则/"
    ),
    "rb_public": (
        "/rb bind  群里不能绑，请私聊机器人\n"
        "/rb user <用户名或四位ID>  查 SKP / 总 PC\n"
        "/rb chart <曲名或SongID> [B/M/H/SP]  谱面图片（默认 H）\n"
        "/rb song <关键词>  只搜自制谱\n"
        "  只中一首时带夹克；超过 20 首不列\n"
        "  关键词可用 * ? 通配，或 /正则/"
    ),
    "nick": (
        "/nick 上帝  给自己设称呼\n"
        "/nick list  看本群称呼\n"
        "/nick set <QQ> 上帝  管理员改别人\n"
        "/nick alias add <称呼或QQ> <做谱人> [做谱人…]  管理员对齐，可多条\n"
        "/nick alias list [称呼或QQ]  看对照\n"
        "/nick alias clear <称呼或QQ>  清掉某人全部对照"
    ),
    "dib": (
        "/dib  看自己口香了几天\n"
        "/dib <曲名或SongID>  口香（占了不能吐，别人不能抢）\n"
        "/dib list  本群口香列表\n"
        "/dib del <QQ或曲名>  管理员删除"
    ),
    "advice": (
        "/advice  审核列表\n"
        "/advice 未评  只看自己还没评的（编号跟完整列表一样）\n"
        "/advice <编号或SongID>  看评\n"
        "/advice <编号或SongID> <0|1> [正文]  写评\n"
        "1/ok 可空评；0/ng 必须写评\n"
        "要在管理页把群号填进 advice_group_ids，并先 /rb bind"
    ),
    "fight": (
        "/fight  要打的谱面列表（按谱面编号，不是按歌）\n"
        "/fight 未投  只看自己还没投的（编号跟完整列表一样）\n"
        "/fight <编号>  看当前打架信息、均分和投票明细\n"
        "/fight <编号> <展示值>  投票\n"
        "先 /rb bind"
    ),
    "来首": (
        "来首XXX  搜网易云；带图直接回未找到，原图留在原位置"
    ),
    "是什么歌": (
        "XXX是什么歌  查群梗别名\n"
        "有自制谱 SongID 的回夹克；remywiki 先试抓图，失败再回链接\n"
        "别名用 /rb alias add 加"
    ),
    "复读": (
        "/复读  本周最长复读链\n"
        "/复读 周|月|总\n"
        "/复读 链  最近复读链\n"
        "/复读 链 <编号>  看内容和参与者\n"
        "同一个人连发不算；短于 3 人的链不记"
    ),
    "金句": (
        "/金句  昨日金句\n"
        "/金句 7  近7天\n"
        "/金句 总  历史里最长的5句\n"
        "每天挑最长的 5 条；重复过的字只算一次，不看顺序。我知道我爱你 只算 我知道爱你，5 个字\n"
        "每条后面带日期和作者，例如 1、句子 （2026-10-20 by @称呼）\n"
        "指令、对机器人说的话、链接、特殊字符、满 3 人的复读都不算\n"
        "0 点后本群第一条消息会报昨日金句"
    ),
    "city": (
        "/city <城市>  记下你所在的城市\n"
        "/city  看当前设置\n"
        "/city 清  清掉"
    ),
    "weather": (
        "/weather  查自己城市的天气（先 /city）\n"
        "/weather <城市>  查指定城市"
    ),
    "sleep": (
        "/sleep  去睡觉，回晚安\n"
        "下次再说话会叫你，并说睡了多久"
    ),
}

ALIASES = {
    "help": "help",
    "帮助": "help",
    "ask": "ask",
    "rbdx": "rbdx",
    "recommend": "recommend",
    "散包": "recommend",
    "pack": "pack",
    "排包": "pack",
    "top": "top",
    "bottom": "bottom",
    "rb": "rb",
    "bind": "rb",
    "绑号": "rb",
    "song": "rb",
    "alias": "rb",
    "别名": "rb",
    "nick": "nick",
    "称呼": "nick",
    "dib": "dib",
    "口香": "dib",
    "占坑": "dib",
    "advice": "advice",
    "审核": "advice",
    "fight": "fight",
    "打架": "fight",
    "来首": "来首",
    "是什么歌": "是什么歌",
    "laishou": "来首",
    "复读": "复读",
    "fudu": "复读",
    "金句": "金句",
    "jiju": "金句",
    "city": "city",
    "城市": "city",
    "weather": "weather",
    "天气": "weather",
    "sleep": "sleep",
    "睡觉": "sleep",
}

PUBLIC_TOPIC_KEYS = frozenset({"help", "rbdx", "rb"})


def _normalize(token: str) -> str:
    raw = (token or "").strip().lower()
    raw = raw.lstrip("/")
    return ALIASES.get(raw, raw)


def _topic_key(args: list[str]) -> str | None:
    joined = " ".join(args).strip()
    compact = "".join(args)
    if "是什么歌" in compact:
        return "是什么歌"
    if compact.startswith("来首"):
        return "来首"
    key = _normalize(joined)
    if key in TOPICS:
        return key
    first = _normalize(args[0]) if args else ""
    if first in TOPICS:
        return first
    return None


async def handle_help(event: AstrMessageEvent, settings: Settings | None = None):
    parts = event.message_str.split()
    args = parts[1:] if parts else []
    public = bool(settings and is_public_group(event, settings))
    overview = OVERVIEW_PUBLIC if public else OVERVIEW
    if not args:
        yield event.plain_result(overview)
        return
    key = _topic_key(args)
    if public:
        if key not in PUBLIC_TOPIC_KEYS:
            yield event.plain_result(f"没有「{' '.join(args)}」这条。\n{overview}")
            return
        if key == "help":
            key = "help_public"
        elif key == "rb":
            key = "rb_public"
        # rbdx stays public-facing docs
    elif key == "rb":
        if is_private_chat(event):
            key = "rb_private"
        elif settings and settings.allow_restricted(group_key(event)):
            key = "rb_admin"
    elif key == "rbdx" and settings and settings.allow_restricted(group_key(event)):
        key = "rbdx_admin"
    text = TOPICS.get(key or "")
    if text:
        yield event.plain_result(text)
        return
    yield event.plain_result(f"没有「{' '.join(args)}」这条。\n{overview}")
