# Meta 视频数据脚本开发方案

Dec 17, 2026 · @Li

## 目标与范围

做一个跑在 Li 自己 VPS 上的 Python 小脚本：每天自动读 Facebook 主页 Folded Sea 和 Instagram 专业账号 hey.milesli 上每条视频（Reels）的数据，按天存进 SQLite，并生成一份「每条视频一行」的 CSV 报告，附上 Umami 里按 utm\_content 统计的网站访问数。目的是不再靠截图，就能比较不同视频版本的效果。

- **要做：** FB 主页的 Reels 和普通视频；IG 的 Reels；每日快照（积累历史，能画累计曲线）；CSV 报告和每日报告邮件；令牌续期；出错提醒。
- **不做：** Li Shuai 个人主页上的视频（接口读不到）；X、YouTube 等其他平台；网页看板；发帖或改任何 Meta 设置；付费工具。
- **技术约束：** 只用免费方案。Python 3 + cron + SQLite，依赖尽量只用标准库加 requests。不依赖 GitHub Actions（本月额度已用完），测试在本地跑。

背景资料：[Meta 接口能读到哪些视频数据（对照截图）](https://claude.ai/artifact/FboN4oQUAAg4cNRKq8iWGv)，里面有每项数据和后台截图的逐项对照。

## 前置条件

开发前 Li 要先确认下面 5 项。第 2 项 Li 已在 2026-12-17 确认（已绑定），所以令牌走方案 A（见「Meta 应用与令牌」）。

1. **IG 是专业账号：** hey.milesli 在 IG 设置里是商业或创作者账号，不是个人账号。
2. **IG 已关联 FB 主页：** Li 已于 2026-12-17 确认 hey.milesli 已绑定 Folded Sea 主页。部署前在 Business Suite 再看一眼「绑定 Instagram」显示已完成。
3. **企业资产齐全：** 企业资产组合「Miles Li」里同时有 Folded Sea 主页和 IG hey.milesli，Li 是这个组合的管理员。
4. **视频发在主页上：** 要统计的视频都发在 Folded Sea 主页和 hey.milesli 上。发在 Li Shuai 个人主页的视频接口读不到，不在统计范围。
5. **VPS 环境：** 有 Python 3.10 以上、cron、能访问 graph.facebook.com 和 s.foldedsea.com（Umami）的出站 HTTPS。

分工：Meta 应用、令牌和 Umami 账号密码这些真实凭据由 Li 自己创建并填进 VPS 上的配置文件；同事只交付代码、配置样例和部署说明，不经手真实凭据。

## 指标清单

全部用 Graph API v27.0（2026-12-17 官方文档当前版本），在 URL 里写死版本号。FB 视频指标只支持 `period=lifetime`，即发布以来的累计值；IG 数据最多延迟 48 小时，没数据时返回空而不是 0。「后台对应」一列标「待核」的，要在验收时拿 Business Suite 的数字对一次，所以两个候选字段都存。

**FB 主页 Reels。** 列表：`GET /{page-id}/video_reels`（返回 id、updated\_time、description），再用 \`GET /{video-id}?fields=created\_time,length,permalink\_url\` 补发布时间、视频长度和链接；数据：`GET /{video-id}/video_insights?metric=…`。权限：`read_insights`、`pages_read_engagement`，文档还列了 `pages_manage_engagement`。来源：[Video Insights](https://developers.facebook.com/docs/graph-api/reference/video/video_insights/)。

| 后台显示 | 接口字段 | 后台对应 |
| --- | --- | --- |
| 浏览量 | `blue_reels_play_count`（不含重播）、`fb_reels_total_plays`（含重播） | 待核：两个都存，验收时定哪个对得上 |
| 浏览人数 | `post_impressions_unique` | 待核：文档写的是「看到过的人，不论是否播放」 |
| 重播次数 | `fb_reels_replay_count` | 后台无此项，留作参考 |
| 平均观看时长 | `post_video_avg_time_watched`（毫秒，含重播，可大于视频长度） | 待核四舍五入 |
| 总观看时长 | `post_video_view_time`（毫秒） | 待核 |
| 观众留存曲线 | `post_video_retention_graph`（各时间段仍在播的百分比） | 待核分段方式 |
| 心情 | `post_video_likes_by_reaction_type` | 待核 |
| 评论和分享 | `post_video_social_actions`（两者合计） | 后台分开显示，接口只给合计 |
| 新增关注 | `post_video_followers` | 待核 |

**FB 普通视频（非 Reel）**用同一接口的 `total_video_views`（3 秒）、`total_video_avg_time_watched`、`total_video_retention_graph`、`total_video_complete_views`（看到 97%）。现阶段几乎都是 Reel，普通视频列为可选。

**IG Reels。** 列表：`GET /{ig-user-id}/media?fields=id,caption,media_product_type,timestamp,permalink`，只留 `media_product_type=REELS`；数据：`GET /{ig-media-id}/insights?metric=…`。来源：[Instagram Media Insights](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights)。

| 后台显示 | 接口字段 | 后台对应 |
| --- | --- | --- |
| Views 浏览量 | `views` | 文档标「开发中」 |
| Viewers 浏览者 | `viewers`（只有走 Facebook 登录才有） | 待核 |
| 触达 | `reach` | 官方建议改看 viewers |
| 赞、评论、收藏、分享、转发 | `likes`、`comments`、`saved`、`shares`、`reposts`（reposts 只有 Facebook 登录才有） | 直接对应 |
| 互动总数 | `total_interactions` | 文档标「开发中」 |
| 平均观看时长 | `ig_reels_avg_watch_time` | 手机端才显示 |
| 总观看时长 | `ig_reels_video_view_total_time`（毫秒，含重播） | 文档标「开发中」 |
| 跳过率 | `reels_skip_rate`（前 3 秒划走的比例，估算） | 手机端才显示 |
| 同步到 FB 的播放 | `facebook_views`、`crossposted_views` | 没同步到 FB 的 Reel 会报错 |

**读不到的（不用做）：** FB 的流量来源、按人数统计的年龄性别和国家、完播率（用留存曲线最后一段估算）、链接点击（用 Umami 的 utm 代替）；IG 单条 Reel 的粉丝占比、主页访问和带来的关注。已停用的 `plays`、`clips_replays_count`、`impressions` 不要用。

**实现要点：** Graph API 的数据请求里如果有一个指标不被支持，通常整个请求报错（按经验，文档没写明）。所以「稳定」的指标合成一次请求，`facebook_views`、`crossposted_views`、`viewers` 这类可能报错的单独请求，报错时记空值，不影响其他字段。

## Meta 应用与令牌

推荐用「系统用户」令牌：一个令牌同时读 FB 主页和 IG，可以设成不过期或 60 天，不依赖 Li 的个人登录状态。只读自己企业的资产，用自动获得的标准权限，不需要应用审核，也不需要企业验证（[Access Levels](https://developers.facebook.com/docs/graph-api/overview/access-levels/)）。以下步骤由 Li 操作，同事写进部署说明。

**方案 A：系统用户（已选定，IG 已关联主页）**

1. 在 developers.facebook.com 建一个「企业（Business）」类型的应用，归属企业资产组合「Miles Li」，保持开发模式即可。
2. 在 Business Suite 的企业设置里新建一个普通系统用户（例如 stats-reader），不用管理员系统用户。
3. 给它分配资产：Folded Sea 主页只给「查看数据分析」类权限，IG hey.milesli 同样只读；再把第 1 步的应用分配给它。
4. 生成令牌时只勾这 5 个权限：`pages_show_list`、`pages_read_engagement`、`read_insights`、`instagram_basic`、`instagram_manage_insights`。过期时间建议选 60 天（官方推荐），脚本自动续期。
5. 脚本运行时用系统用户令牌调 `GET /{page-id}?fields=access_token,instagram_business_account`，拿到主页令牌和 IG 账号 id。FB 视频数据用主页令牌读，IG 数据走 graph.facebook.com。

续期：60 天令牌要在到期前调 `GET /oauth/access_token?grant_type=fb_exchange_token&set_token_expires_in_60_days=true&...` 换新，脚本每 30 天做一次并写回配置。来源：[Install Apps, Generate, Refresh, and Revoke Tokens](https://developers.facebook.com/docs/business-management-apis/system-users/install-apps-and-generate-tokens)。

**待核：** 这份文档写着「只有具备 Ads Management API 标准权限的应用才能装给系统用户」。如果企业设置里给系统用户生成令牌时选不到这个应用，改用方案 B。`pages_manage_engagement` 在 video\_insights 文档里也列为必需，先不勾，读数报权限错误时再加。IG 文档还写着：用户在主页上有 Business Manager 角色时，要加 \`ads\_management\` 和 \`ads\_read\`。Li 的主页在企业资产组合里，可能适用，同样是报权限错误时再加。

**方案 B：主页令牌（A 不行时）**

1. Li 在 Graph API Explorer 里选第 1 步的应用，用个人账号 Li Shuai 授权上面 5 个权限，得到短期用户令牌。
2. 在服务器上用 `GET /oauth/access_token?grant_type=fb_exchange_token` 换成约 60 天的长期用户令牌。
3. 用长期用户令牌调 `GET /me/accounts`，取出 Folded Sea 的主页令牌。主页令牌没有固定过期时间，但 Li 改密码、移除应用或失去主页权限时会失效（[长期令牌](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived/)）。

**方案 C：IG 单独授权（IG 已关联主页，本项目不用，留作参考）**

走「Instagram 登录」，接口地址是 graph.instagram.com，权限 `instagram_business_basic`、`instagram_business_manage_insights`。令牌 60 天，满 24 小时后可刷新，脚本每 30 天刷新一次（[Refresh Access Token](https://developers.facebook.com/documentation/instagram-platform/reference/refresh_access_token)）。这条路读不到 `viewers` 和 `reposts`。

**限流：** 用主页令牌或系统用户令牌时，FB 的上限是每 24 小时 4800 × 当天互动人数，IG 是 4800 × 当天曝光次数（[Rate Limiting](https://developers.facebook.com/docs/graph-api/overview/rate-limiting/)）。新号互动人数很少，所以调用量要压到最低：每天一次，每条视频 1 到 3 个请求，总量控制在 200 次以内。

## 数据模型

一个 SQLite 文件，5 张表。Meta 的数字都是「发布以来累计」，每天存一份快照，当天新增 = 今天快照 − 昨天快照；Umami 的数字是「当天」的，累计要自己加。两类口径在报告里分开写明。

| 表 | 主键 | 字段 | 说明 |
| --- | --- | --- | --- |
| videos | platform + video\_id | account\_id、caption（前 100 字）、permalink、published\_at（UTC）、length\_sec、first\_seen\_at | platform 取 `fb` 或 `ig` |
| metric\_snapshots | platform + video\_id + snapshot\_date + metric | value\_num、value\_json、fetched\_at | 长表：一个指标一行，新增指标不用改表；留存曲线和心情分类存 value\_json；接口返回空就存 NULL，不存 0 |
| video\_utm | platform + video\_id | utm\_content | 视频和 utm\_content 的对应接口里没有，由 Li 在 `utm_map.csv` 里手填，脚本每次运行时导入 |
| umami\_daily | website\_id + date + utm\_content | visitors、visits、views | Umami 每天按 utm\_content 的访客、访问和浏览次数 |
| runs | run\_id | started\_at、finished\_at、status、videos\_ok、videos\_failed、error\_summary | 每次运行一行，验收「无人值守跑 3 天」时看这张表 |

同一天重复运行按主键覆盖（upsert），不产生重复行。snapshot\_date 按太平洋时间取日期，和 Li 看后台的日期一致。表结构用一个 `schema.sql` 建，脚本启动时自动建表。

## 调度与限流

每天太平洋时间早上 7:00 跑一次，Li 上午看到的就是当天的报告。一天一次就够：IG 数据本来就有最多 48 小时延迟，而 FB 的调用上限和主页互动人数挂钩，新号调用越少越稳。

- **cron：** `0 15 * * *`（UTC 15:00 即太平洋时间 7:00，夏令时会变成 8:00，可以接受），或者用 `CRON_TZ=America/Los_Angeles`。
- **范围：** 只拉发布 90 天以内的视频，更早的数字基本不变，停止采集但保留历史。
- **节制：** 请求之间停 1 秒；每次读响应头 `X-Business-Use-Case-Usage` 和 `X-App-Usage`，任一占用超过 80% 就停止本次采集，已存的保留。
- **限流报错：** 错误码 4、17、32、613、80001、80002 按限流处理，当次不重试，等第二天。网络超时和 5xx 最多重试 2 次，间隔 10 秒和 60 秒。
- **令牌续期：** 同一个脚本里判断，距上次续期满 30 天就续一次，不单开 cron。
- **手动运行：** 支持 `--once`（立即拉一次）和 `--report`（只生成报告不调接口），验收和排查时用。

## 输出报告

每次运行后生成一份 CSV：`reports/video_report_YYYY-MM-DD.csv`，并覆盖 `reports/latest.csv`。每条视频一行，按发布时间倒序。

| 列 | 来源 |
| --- | --- |
| platform、published\_at（太平洋时间）、caption、permalink、utm\_content、days\_live | videos、video\_utm |
| plays、plays\_incl\_replays、plays\_delta\_1d | FB：`blue_reels_play_count`、`fb_reels_total_plays`；IG：`views` |
| viewers | FB：`post_impressions_unique`；IG：`viewers`，没有就用 `reach` 并在 note 列注明 |
| avg\_watch\_sec、avg\_watch\_pct | 平均观看时长；pct = 平均时长 ÷ 视频长度（IG 没有视频长度时留空） |
| retention\_3s、biggest\_drop\_sec | FB 留存曲线：3 秒所在分段的百分比、跌幅最大的时间点（都是近似值） |
| skip\_rate | IG：`reels_skip_rate` |
| reactions\_or\_likes、comments\_shares、saves、follows | 两边各自的互动字段，口径不同的在 note 列注明 |
| site\_visitors、site\_visits | Umami 按 utm\_content 累计（发布日至今） |
| visit\_rate | site\_visitors ÷ viewers，分母为空就留空 |
| note | 缺测、口径替代、接口报错的说明 |

缺的数留空，不填 0。另附一个 `reports/README.md`，写明每列的定义和数据源。

**每日报告邮件：** 每次运行成功后，用和告警相同的邮件配置，把当天的 `video_report_YYYY-MM-DD.csv` 作为附件发到 `MAIL_TO`。正文三四行：本次采集的视频条数、当天新增播放最多的 3 条、有没有报错。VPS 上的 CSV 照常保存，邮件只是另一份副本。配置项 `REPORT_EMAIL=on|off` 控制发不发。

**Umami 能按 utm\_content 取数：能，但要核对版本。** 官方文档里自建 Umami 用 API key（设置 → API keys，不过期，可吊销）或 `POST /api/auth/login` 拿令牌，请求头 `Authorization: Bearer …`（[Authentication](https://docs.umami.is/docs/api/authentication)）。按 utm\_content 取访客数用 `POST /api/reports/breakdown`，`parameters.fields=["utmContent"]`，每行有 visitors、visits、views；只要浏览次数也可以用 `POST /api/reports/utm`（[Reports](https://docs.umami.is/docs/api/reports)）。这是当前版本的文档，Li 的 Umami 是哪个版本还没查，同事开工前先用 curl 试一次这两个接口。每个产品站在 Umami 里是单独的 website（Memory Tree、Folded Sea、Pinload、Mainstay），配置里列出要取的 website\_id。

## 密钥、出错和告警

**密钥只存在 VPS 上的一个配置文件里。**

- 用专门的非 root 用户运行（例如 `metastats`），配置放 `/etc/meta-stats/config.env`，属主是这个用户，权限 600。
- 配置项：`META_APP_ID`、`META_APP_SECRET`、`META_TOKEN`、`META_TOKEN_REFRESHED_AT`、`FB_PAGE_ID`、`IG_USER_ID`（可由脚本自动取）、`UMAMI_URL`、`UMAMI_API_KEY`、`UMAMI_WEBSITE_IDS`、`SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM`、`MAIL_TO`、`REPORT_EMAIL`。
- 仓库里只有 `config.env.example`（只有字段名，值留空）；`.gitignore` 忽略 `*.env`、`data/`、`reports/`。缺配置项时启动就报错并说明缺哪一项。
- 日志里不打印令牌和密钥，请求 URL 里的 `access_token` 参数记日志前替换成 `***`。
- Meta 应用设置里开启「要求应用密钥」，脚本每个请求带 `appsecret_proof`（令牌用应用密钥做 HMAC-SHA256），这样令牌单独泄露也用不了。
- Umami 用单独建的只读账号生成 API key，不用 Li 的管理员账号。

**出错处理：** 单条视频失败只记入 runs 表和日志，继续下一条；整次失败时保留已存的数据，退出码非 0。日志写 `/var/log/meta-stats/run.log`，按周轮转。

**告警（任一情况发一条提醒）：**

1. 每天调 `GET /debug_token?input_token=…`，`is_valid` 为 false，或 `expires_at`、`data_access_expires_at` 不到 14 天。
2. 接口返回错误码 190（令牌失效）、10 或 200（权限不足）。
3. 自动续期失败。
4. 某个平台本次拿到 0 条视频，而上次有视频。
5. 超过 26 小时没有一次成功运行（在下次运行时检查 runs 表）。
6. Umami 接口连续 2 天失败（不影响 Meta 数据的采集）。

提醒只发邮件（SMTP，免费）。SMTP 服务器和发件账号由 Li 提供并填进配置；收件地址是配置项 `MAIL_TO`，也由 Li 自己填，代码、样例配置和文档里都不写任何真实邮箱地址。邮件发不出去时写日志和 `reports/ALERT.txt`，不影响数据采集。不做 Telegram。

## 代码位置与目录

代码放新建的私有仓库 `lishuai9584/meta-stats`（Li 2026-12-17 定）。仓库由 Li 新建并邀请同事，Claude 只读仓库做审核。

```
meta-stats/
  meta_stats/
    meta_client.py     # Graph API 请求、appsecret_proof、限流与重试
    collect_fb.py      # 主页 Reels 列表和 video_insights
    collect_ig.py      # IG media 列表和 insights
    umami.py           # breakdown 报表
    token.py           # debug_token、续期
    store.py           # SQLite 建表和 upsert
    report.py          # 生成 CSV 和 README
    mailer.py          # SMTP：告警邮件和每日报告邮件
    __main__.py        # --once / --report / --check-token
  schema.sql
  utm_map.csv          # Li 手填：platform,video_id 或 permalink,utm_content
  config.env.example
  deploy/crontab.example
  deploy/install.md    # 建用户、目录、权限、cron 的步骤
  tests/fixtures/*.json  # 按官方文档格式伪造的接口返回，不含真实数据
  tests/test_*.py
```

VPS 上：代码 `/opt/meta-stats`，数据库 `/var/lib/meta-stats/stats.db`，报告 `/var/lib/meta-stats/reports/`，配置 `/etc/meta-stats/config.env`。运行依赖只用标准库加 `requests`，装在虚拟环境里。测试用 `python -m pytest` 在本地跑，只用 fixtures，不访问真实接口；不配 GitHub Actions。

## 验收清单

同事交付时给出仓库地址、部署说明，以及第 4 至 12 项的实跑输出（命令、日志片段、CSV、邮件截图，收件地址可以遮住）。第 1、2 项由 Claude 在仓库上直接验；Claude 连不上 VPS，第 3 至 12 项靠同事或 Li 贴出的输出和 Business Suite 截图核对。全部通过才算交付。

- [ ] 1\. **仓库无密钥：** 全部提交历史里没有令牌、应用密钥、Umami key（搜 `EAA`、`access_token=`、`secret`）；`config.env.example` 的值都是空的（包括 MAIL\_TO）；代码里没有写死任何邮箱地址；`.gitignore` 含 `*.env`、`data/`、`reports/`。
- [ ] 2\. **本地测试全过：** `python -m pytest` 全部通过，且用例覆盖：正常返回、接口返回空（存 NULL 不存 0）、单个指标报错（其他字段照常存）、错误码 190、限流 80001、同一天重跑不产生重复行、日志里令牌被遮挡。
- [ ] 3\. **部署规范：** 用非 root 用户运行；`config.env` 权限 600；cron 已安装（贴 `crontab -l -u metastats` 输出）；照 `install.md` 能从零部署。
- [ ] 4\. **视频不漏：** 首次 `--once` 列出的 FB 主页和 IG 视频条数，与 Business Suite 内容列表里近 90 天的条数一致。
- [ ] 5\. **数字对得上：** 取 FB 主页 12-17 发布的「Too late to ship Mom a gift?」Reel，和 IG 上 12-17 发布的 Pinload 视频，脚本运行后 1 小时内截 Business Suite：播放、观看人数、平均观看时长、互动各项与 CSV 的差距在 ±5% 或 ±3 以内（取较大者）。同时定下 FB「浏览量」对应哪个字段，写进 `reports/README.md`。IG 发布不满 48 小时的不参与核对。
- [ ] 6\. **Umami 对得上：** `open_a` 的 site\_visitors 与 Umami 后台按 utm\_content=open\_a、同一日期范围筛出的访客数一致。
- [ ] 7\. **无人值守跑 3 天：** runs 表连续 3 条 success，每天一份 CSV，metric\_snapshots 的行数按天增长，plays\_delta\_1d 从第 2 天起有值。
- [ ] 8\. **告警邮件能到：** 把配置里的令牌改错跑一次，MAIL\_TO 收到一封令牌失效告警邮件，邮件里不含令牌；改回后再跑一次，恢复正常，不再告警。
- [ ] 9\. **续期能跑：** `--check-token` 显示到期时间；把 `META_TOKEN_REFRESHED_AT` 改到 31 天前再跑，续期成功并写回配置（不过期的系统用户令牌可跳过）。
- [ ] 10\. **调用量受控：** 单次运行请求数不超过 200，日志里记录了 `X-Business-Use-Case-Usage` 的占用。
- [ ] 11\. **缺测留空：** CSV 里没有数据的字段是空，不是 0；note 列写了原因。
- [ ] 12\. **每日报告邮件能到：** 无人值守的 3 天里，`MAIL_TO` 每天收到一封报告邮件，附件和 VPS 上当天的 `reports/video_report_YYYY-MM-DD.csv` 内容一致；把 `REPORT_EMAIL` 设成 off 后不再发，CSV 照常生成。

## 已定事项

Li 已于 2026-12-17 定下这 4 项：

1. **代码放哪：** 新私有仓库 `lishuai9584/meta-stats`。
2. **令牌方案：** IG 已绑定主页，走方案 A 系统用户，令牌选 60 天，脚本自动续期；企业设置里给系统用户选不到应用时退到方案 B。
3. **告警：** 发邮件。
4. **报告：** CSV 留在 VPS 上，另外每天用同一套邮件配置发一份给 Li（见「输出报告」），收件地址由 Li 填进 `MAIL_TO`。

## 来源

以下页面于 2026-12-17 打开核对（部分为工具取到的缓存版本）：

- [Video Insights（FB 视频和 Reels 指标，v27.0）](https://developers.facebook.com/docs/graph-api/reference/video/video_insights/)
- [Instagram Media Insights（v27.0）](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights)
- [Reels Publishing（video\_reels 列表）](https://developers.facebook.com/docs/video-api/guides/reels-publishing/)
- [Install Apps, Generate, Refresh, and Revoke Tokens（系统用户令牌）](https://developers.facebook.com/docs/business-management-apis/system-users/install-apps-and-generate-tokens)
- [Long-Lived Access Tokens](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived/)
- [Access Levels](https://developers.facebook.com/docs/graph-api/overview/access-levels/)
- [Rate Limiting](https://developers.facebook.com/docs/graph-api/overview/rate-limiting/)
- [Umami Authentication](https://docs.umami.is/docs/api/authentication)、[Umami Reports](https://docs.umami.is/docs/api/reports)
- [Meta 接口能读到哪些视频数据（对照截图）](https://claude.ai/artifact/FboN4oQUAAg4cNRKq8iWGv)
