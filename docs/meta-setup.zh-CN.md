# 从零开始设置 Meta 访问

[English](meta-setup.md) | 简体中文

meta-stats 通过 Meta Graph API 读取你的 Facebook 主页和 Instagram 数据。你需要：一个 Meta 应用、一个带五项只读权限的令牌，以及主页 ID。本文按步骤说明，每一步都附 Meta 官方文档链接。标 **未核实** 的步骤在撰写时没能对照到 Meta 官方页面；Meta 的界面经常改，请以你实际看到的为准。

官方页面核对日期：2026-12-19。

## 1. 开始前

- 一个你管理的 Facebook 主页，并且它在一个你是管理员的企业资产组合（Meta Business Suite）里。
  文档：[创建企业资产组合](https://www.facebook.com/business/help/1710077379203657)。
- 要 Instagram 数据的话：一个与该主页关联的 Instagram **专业账号**（商家或创作者）。Meta 的 Instagram 平台要求这类访问使用与 Facebook 主页关联的专业账号。
  文档：[Instagram Platform 概览](https://developers.facebook.com/docs/instagram-platform/overview/)；在 Business Suite 里关联：[关联 Instagram 账号](https://www.facebook.com/business/help/620548115562686)（**未核实**：界面步骤）。

## 2. 创建 Meta 应用

1. 打开 Meta for Developers 的创建应用页面（需要开发者账号）：填应用名称和联系邮箱，选择用例，关联你的企业资产组合，查看要求，然后点 **Go to dashboard**。
   文档：[Create an App with Meta](https://developers.facebook.com/docs/development/create-an-app/)、[App types](https://developers.facebook.com/docs/development/create-an-app/app-dashboard/app-types/)。
   **未核实**：具体选哪个用例。选包含主页和 Instagram 数据分析的那个；都不合适就选 **Other**。
2. 应用保持开发模式即可，meta-stats 只读你自己的数据。
   **未核实**：你选的用例在开发模式下用这些权限是否需要应用审核。
3. 打开 **Require App Secret**（应用后台的高级设置，Security 部分）。meta-stats 每次请求都带 `appsecret_proof`，不受影响。
   文档：[Advanced settings](https://developers.facebook.com/documentation/development/create-an-app/app-dashboard/advanced-settings)、[Securing Graph API requests](https://developers.facebook.com/docs/graph-api/securing-requests)。
4. 记下 **App ID** 和 **App Secret**，分别填进 `META_APP_ID` 和 `META_APP_SECRET`。
   文档：[App Dashboard](https://developers.facebook.com/docs/development/create-an-app/app-dashboard/)（App ID 显示在后台工具栏）。**未核实**：App Secret 的具体位置（通常在 App settings 的 Basic 里）。

## 3. 创建系统用户并分配权限

系统用户是企业资产组合里的非真人账号。用普通系统用户，不要用管理员系统用户：普通系统用户只能访问你分配给它的资产。
文档：[System users overview](https://developers.facebook.com/docs/business-management-apis/system-users/overview)。

1. 在企业设置里添加一个系统用户（角色：普通 / 员工）。
   文档：[Add system users to your business portfolio](https://www.facebook.com/business/help/503306463479099)。**未核实**：界面步骤。
2. 把你的**主页**和 **Instagram 账号**分配给它，选包含数据分析的最小权限；再把你的**应用**分配给它。
   文档：[Assign business assets](https://www.facebook.com/business/help/2169003770027706)。**未核实**：界面上各权限级别的名称。

## 4. 生成令牌

1. 在企业设置里打开这个系统用户，为你的应用生成令牌。Meta 文档确认可以在 Business Manager 界面里生成。
   文档：[Install apps and generate tokens](https://developers.facebook.com/docs/business-management-apis/system-users/install-apps-and-generate-tokens)。**未核实**：界面步骤。
2. 只勾选这五项权限：

   | 权限 | Meta 对它的说明 |
   | --- | --- |
   | `pages_show_list` | 读取用户管理的主页列表 |
   | `pages_read_engagement` | 读取主页发布的内容，以及主页元数据和数据分析 |
   | `read_insights` | 读取用户拥有的主页的数据分析 |
   | `instagram_basic` | 读取 Instagram 账号的资料和媒体 |
   | `instagram_manage_insights` | 读取与主页关联的 Instagram 账号的数据分析 |

   文档：[Permissions reference](https://developers.facebook.com/docs/permissions)。以后某项指标报权限错误时，错误信息会写明缺哪项权限。
3. 选择有效期。Meta 提供永不过期和 60 天过期两种，推荐用会过期的令牌。meta-stats 会在满 30 天时自动续期，并把新令牌写回 `config.env`。
   文档：[Install apps and generate tokens](https://developers.facebook.com/docs/business-management-apis/system-users/install-apps-and-generate-tokens)（有效期和刷新）。
4. 令牌填进 `META_TOKEN`，当前 UTC 时间填进 `META_TOKEN_REFRESHED_AT`，例如 `2026-12-19T00:00:00Z`。

如果给系统用户选不到你的应用（系统用户文档里列了对应用访问级别的要求），可以改用主页令牌：

1. 用你的应用获取带这五项权限的用户令牌（可以用 Graph API Explorer），再换成长期令牌（约 60 天）。
   文档：[Access token guide for Pages](https://developers.facebook.com/docs/pages/access-tokens/)。**未核实**：具体的换取调用，Meta 在长期令牌的页面里说明。
2. 用这个令牌调用 `GET /{你的用户 ID}/accounts`。返回的每个主页都有 `access_token`，它就是填进 `META_TOKEN` 的主页令牌。
   文档：[Access token guide for Pages](https://developers.facebook.com/docs/pages/access-tokens/)。

## 5. 找到主页 ID

把 Facebook 主页的数字 ID 填进 `FB_PAGE_ID`。上面 `/accounts` 的返回里每个主页都有 `id`。
**未核实**：Facebook 或 Business Suite 界面里哪里显示主页 ID。

`IG_USER_ID` 可以留空：meta-stats 会从主页读取（`instagram_business_account`）。

## 6. 验证

```bash
sudoedit /etc/meta-stats/config.env
sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --check-token
```

`--check-token` 调用 Meta 的 `debug_token` 接口，打印令牌是否有效、类型、到期时间、数据访问到期时间和权限；令牌无效，或令牌、数据访问在 14 天内到期时会提醒。
文档：[debug_token](https://developers.facebook.com/docs/graph-api/reference/debug_token)。

然后完整采集一次：`sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --once`。
