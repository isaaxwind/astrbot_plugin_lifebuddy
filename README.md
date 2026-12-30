# lifebuddy

AstrBot 插件：生活好基友。给做谱群 / 玩家群用。

| 触发 | 行为 |
|------|------|
| `/help` / `/help rbdx` | 总表 / 某一条用法 |
| `/ask 问题 选项A 选项B …` | 帮你选，不问算法 |
| `/rbdx` / `/rbdx 12` | 随机自制谱，可选指定 B/M/H 等级 |
| `/rbdx arcade ryu` | 管理群：随机一首街机里带 ryu 的谱；街机不显示谱师 |
| `/rbdx test 12` / `/rbdx test_all` | 管理群+内测群：内测 / 全部内测 |
| `/recommend` | 内测谱 Hard 里随机 4 首散包：14 级及以下，做谱人不重复，不含英国人和韩国人 |
| `/recommend exact` | 一首 Hard 11、一首 Hard 12，再加两首 Hard 13 或 14 |
| `/recommend all` / `/recommend all exact` | 同一规则，算上英国人（MENDES）和韩国人（Ixz&） |
| `/rb chart <曲名或SongID> [B/M/H/SP]` | 输出谱面图片，默认 H；也可用 `/rb 谱面`，只返回一张完整原图 |
| `/rb chart arcade <曲名或SongID> H` | 管理群街机谱；test/test_all/英国人沿用内测群权限 |
| `/rb song 关键词` | 外面只搜自制；管理群才加街机，内测群再加内测和英国人谱面 |
| `/rb song arcade 关键词` | 管理群才能指定 arcade / test / 英国人 |
| `/rb alias add 鸡犬 500100992` | 加别名（SongID 或图片 URL） |
| `来首XXX` | 搜网易云；带图直接回未找到，原图留在原位置 |
| `YYY是什么歌` | 查群梗；自制谱回夹克，remywiki 先试抓图失败再回链接 |
| `/nick 上帝` | QQ→称呼 |
| `/dib` | 看自己口香了几天 |
| `/dib <曲名或SongID>` | 口香一首，占了不能吐 |
| `/dib list` | 本群口香列表 |
| `/rb bind` | 一对一；管理群可直接绑，外面请私聊并带密码；ID 或用户名都可以 |
| `/rb who` | 看自己绑的号 |
| `/rb user <用户名或四位ID>` | 查用户名、ID、SKP、总 PC（全群可用） |
| `/rb recent` / `/rb r` | 先 @ 发消息的人，再封面 + 曲名/作者 + 难度 + score + AR + 评级 + 游玩时间（到分钟） |
| `/rb who <昵称/QQ/@>` | 反查 QQ 再看别人绑的号 |
| `/rb unbind` | 管理员解绑 |
| `/pack` | 组内群看接下来 4 个包；管理员用 `/pack add`、`/pack song` 录入，`/pack done` 标成已发 |
| `/release` / `/release 12` / `/release 12.10` | 逐张核对 B/M/H/SP 作者，仅列自己负责的难度。整数查整级，12.10 只查第 10 档。按档位升序，同档按单边 note 数升序，附平均等级（档位）、note 数和密度（note/秒） |
| 谱面署名 | 单人署名适用于主谱 B/M/H。多人署名按 `甲(B/M) 乙(H)` 或 `B/M：甲 H：乙` 等明确分工统计，未标难度的联名谱暂不计入。SP 通过独立谱包 ID 查作者和物量，查不到署名时跳过并提示。 |
| `/release @成员 [等级或档位]` / `/release 12345678 14.3` | 查他人，也可用 `/nick alias add` 登记的谱师别名。结果显示被查询人姓名。总览按曲目、等级或档位按谱面计数，超过 30 条提示如“多多的已发布6级谱太多了！” |
| `/top note [等级]` / `/top density [等级]` | 已发布谱物量 / 密度最高的 10 首；不写等级=全曲（有缓存秒出；没有则拉 note JSON） |
| `/top length [等级]` / `/bottom length [等级]` | 谱面时长最长 / 最短的 20 首（按歌去重；可带等级） |
| `/bottom note [等级]` / `/bottom density [等级]` | 物量 / 密度最低的 10 首；不写等级=全曲（与 /top 共用缓存） |
| `/top cache` | 看物量缓存进度（缺缓存时 `/top` `/bottom` `/bm` 会自动补） |
| `/bm <b\|m\|h\|s> <note数> <时长秒>` | 做完谱后按相近谱档位平均推荐新/旧等级；旧≥10 显示档位如 10.10；例如 `/bm b 300 120` |
| `/advice` | 审核列表（带编号；管理页 `advice_group_ids` 开群） |
| `/advice 未评` | 只列出自己还没写评的谱；编号与完整列表一致 |
| `/advice <编号或SongID> [0\|1] [正文]` | 写评（1/ok 可空，默认 ok.；0/ng 必须写评） |
| `/fight` | 打架谱面列表（按谱面编号，不是按歌） |
| `/fight 未投` | 只列出自己还没投票的谱；编号与完整列表一致 |
| `/fight <编号>` | 按当前列表编号查询该谱面的实时均分、自己的票、可投范围和投票明细 |
| `/fight <编号> <展示值>` | 投票 |

QQ / 称呼 / 口香 / 绑号在 SQLite：`data/plugin_data/lifebuddy/lifebuddy.db`。大肥鱼每轮只看到当前发言者的 `QQ + 称呼`。

`/advice` 默认全关，在 AstrBot 插件管理页把群号填进 `advice_group_ids`。`/rbdx test` 同理，填 `wip_group_ids`。街机和群内绑号只给管理群，填 `admin_group_ids`；不填则回退审核群+内测群。

谱面图片使用现有 `rbdx_api_base` 的 `/bot/chart-image/`，不需要新增配置。支持曲名、完整 SongID、精确登记别名和 SP 扩展谱 ID；多首匹配时列出 SongID。直接保存并返回 editor Linux 导图程序生成的完整 PNG，不拆分、不缩放、不重新编码。保留 editor 的随机排布、LO/SO 绘制与默认 480 px/s；图片保存在现有 ImageCache，遵循现有代理设置。
