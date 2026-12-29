<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/elysium-chat-on-dark.svg">
    <img src="assets/elysium-chat-on-light.svg" width="158" alt="">
  </picture>
</p>

<h1 align="center">Elysium Chat</h1>

<p align="center"><strong>和同一个伙伴聊 QQ、分享 B 站视频，也可以让两个伙伴分工</strong></p>

<p align="center">
  <code>QQ</code> &nbsp; <code>哔哩哔哩</code> &nbsp; <a href="LICENSE"><code>GPL-3.0-or-later</code></a>
</p>

<p align="center">
  <a href="https://github.com/Echoe-Starely/Elysium-Chat/releases/latest">下载最新版</a> &nbsp;·&nbsp;
  <a href="#第一次使用">第一次使用</a> &nbsp;·&nbsp;
  <a href="#安装与更新">安装与更新</a> &nbsp;·&nbsp;
  <a href="#参考与致谢">参考与致谢</a> &nbsp;·&nbsp;
  <a href="https://github.com/Echoe-Starely/Elysium-OS">Elysium OS</a>
</p>

## 项目简介

**Elysium Chat** 是 [Elysium OS](https://github.com/Echoe-Starely/Elysium-OS) 的原生 AI 应用。接入模型后，在「人设」选择「一个伙伴」或「两个伙伴」。一个伙伴沿用 QQ 人设，自己看视频、写日记，和你聊当天的发现。两个伙伴各有人设，QQ 伙伴可以转述养鱼伙伴愿意分享的内容。

**QQ 对话**　你决定角色可以回复哪些好友和群聊、在什么情况下开口。例如，把角色的名字设为唤醒词，选择「私聊、群内 @ 我或匹配唤醒词」。在已授权的群里，有人 @ 它或在消息中提到它的名字时，它就会结合对话上下文，用你设定的语气回复。

**养鱼**　你可以设定兴趣和作息。伙伴会在安排好的时段浏览哔哩哔哩，挑选感兴趣的视频，记下观看时的感想，再用第一人称写成日记。翻到某一天，就能看到它看了什么、想到了什么。

## 功能特性

| 页面 | 主要功能 |
| --- | --- |
| 运行概览 | 查看账号登录状态、QQ 自动回复和伙伴在 B 站的活动。B 站账户卡片在「一个伙伴」模式下显示共同人设的名字，在「两个伙伴」模式下显示养鱼人设的名字。 |
| 账号登录 | 按需完成 QQ 或哔哩哔哩账号授权，检查登录状态。 |
| 模型账户 | 连接 AI 服务商的 API，选择模型并验证连接。 |
| 人设 | 选择共用一份人设或分别设置两份人设，编辑角色名称、简介、表达方式、边界与立场。 |
| QQ 设置 | 授权好友与群聊，设置回复规则和唤醒词，查看消息、管理素材。 |
| 养鱼 | 设置兴趣、排除词、阅读时段和写日记时间，按日期翻阅感想与日记。 |
| 用量 | 查看模型调用的使用情况。 |

## 第一次使用

从 Elysium OS 的「生态」打开 **Elysium Chat**。在「模型账户」选择服务商，按需填写 API 地址和密钥，点击「验证密钥并获取模型」。选择模型并保存后，点击「验证已保存模型」检查连接。

### 设置 QQ 角色与回复规则

1. 在「账号登录」中登录 QQ。进入「QQ 设置 → 联系人」，同步联系人，勾选允许回复的好友或群聊并保存授权。
2. 在「人设」里编辑共同人设或 QQ 人设，写下角色的性格、说话方式和需要遵守的边界，保存人设。
3. 在「QQ 设置 → 回复规则」里选择允许回复的会话类型和触发条件。使用唤醒词时，填入希望触发回复的称呼。
4. 保存规则后点击「开启自动回复」。建议先只授权一个测试会话，在「QQ 设置 → 消息」查看实际回复。

### 让同一个伙伴每天看视频，私信分享给你

1. 在「账号登录」完成哔哩哔哩授权，在「QQ 设置」把已授权的好友绑定为主号。
2. 进入「人设」，选择「一个伙伴」，核对 QQ 人设并点击「保存人设」。原来的养鱼人设会保留，切回「两个伙伴」并保存就能继续用。
3. 点击「设置每日分享」，设置兴趣、阅读时段和写日记时间，启用并保存 B 站定时阅读。在「每日 QQ 私信」勾选「允许分享给 QQ 主号」并保存。切换人设不会自动开启这些选项。
4. 北京时间 21:00 后，如果当天日记里有可分享的内容，伙伴每天最多发一次私信，附上视频链接。开启 QQ 会话记忆后，伙伴会结合主号私聊决定是否发送。私人日记不会随私信发出。

在「两个伙伴」模式下，「朋友对话」由 QQ 伙伴提问、养鱼伙伴回答。分别保存两个人设的名字后，对话中的称呼和默认问句会跟着更新。「一个伙伴」使用共同人设的名字，以第一人称分享。

改名或切换模式会保留历史日记正文和已有署名。当天尚未发出的分享不会改用另一个身份发送，已经发过的也不会再发一次。

### 让伙伴记住彼此的兴趣

在「一个伙伴」模式下，进入「QQ 设置 → 回复规则」，选择已授权的 QQ 主号，开启「会话记忆」和好友自动回复。保存后开启自动回复。日常聊天和选片就能用到彼此的记忆，无需开启长期记忆或每日私信。

- **从 QQ 到 B 站**　试着告诉伙伴「我最近特别喜欢看黑洞的视频」。下一轮自主选片时，伙伴会保留自己在「养鱼设置」中的兴趣，也会用「黑洞」这样的关键词搜索视频。搜索词会发送到 B 站，选片模型也会看到主题。请避免把私人信息写进视频主题或作品名。明确的排除词和观看反馈仍然有效。
- **说清题材**　「我喜欢天文」这类简短表述只识别常见主题。小众兴趣可以说「我喜欢看榫卯工艺的视频」，作品可以写成「我喜欢《星际穿越》」。
- **从 B 站回到 QQ**　在主号私聊里问「你今天看了什么？」。伙伴会按北京时间查询当天已经看过、有字幕或画面依据的视频，可以在写日记之前回答。私人感想和私人日记不会提供给这次查询。
- **更改喜好**　可以说「我现在不喜欢黑洞了，我喜欢海洋」。下一轮会重新读取已保留的记忆。系统只识别明确的喜好表述，复杂说法可能漏掉。必须避开的题材请加入「排除词」。

关闭会话记忆或切回「两个伙伴」即可停用这种互通。切换前没有标明共同身份的历史观看记录不会追溯关联。每天主动分享仍需单独开启。

同一天有不同伙伴看过视频时，列表保留当天的观看记录。日记由最近看过视频的伙伴写，只引用这位伙伴在同一记忆设置下看过的内容。更换主号后，原主号关联的阅读不会转发给新主号。

### 让两个伙伴分工

1. 在「账号登录」完成哔哩哔哩授权。在「人设」选择「两个伙伴」并保存。进入「养鱼人设」，为角色取名，写下它的性格、表达方式与立场。已有配置默认沿用两个伙伴。
2. 在「养鱼 → 养鱼设置」选择感兴趣的主题，按需添加自定义兴趣和排除词。若要保留角色自己的日记与私人想法，勾选对应选项并保存。
3. 点击「开始一轮」试读。也可以开启 B 站定时阅读，设置阅读时段和写日记时间。页面时间按北京时间计算。
4. 日记生成后，在「养鱼 → 日记」选择日期，查看视频来源、观看感想和角色写下的日记。

**反馈问题时，请先遮住账号、登录二维码、模型密钥和私人消息。**

## 安装与更新

**Chat 1.0.5 需要 Elysium OS r1295 或更高版本。** r1295 内置 Chat 1.0.4，更新 Chat 无需再升级系统。旧系统请先升级到 r1295 或更高版本。

暂停自动回复后，只要路由器上的 QQ 服务在线，Chat 仍会接收并记录已授权好友和群的消息。关闭管理页面或将电脑关机都不会中断收件。要停止记录某个会话，请取消该好友或群的授权。

路由器重启、原 QQ 账号恢复登录后，Chat 会自动加载仍然有效的授权。之前暂停的自动回复会保持暂停。若 QQ 要求重新登录，请先完成验证。启动时短暂缓存的消息只补记，不补发回复。离线期间的私聊补收取决于 QQ 提供的历史记录，群聊按实时推送记录。

在「生态 → Elysium Chat」里点击「检查更新」可以单独更新应用。若需本地安装，从 [Releases](https://github.com/Echoe-Starely/Elysium-Chat/releases/latest) 下载 `elysium-chat.elyapp`，再到「生态 → 安装应用」选择文件并确认。

Chat 窗口左上角的标志随应用包提供，自动适配浅色和深色主题。r1291 及以上系统也会在「生态」和应用切换栏显示同一标志。

设备通过 `elysium-chat.elyrel` 检查版本，安装前会校验系统兼容性、签名和内容摘要。更新时保留原有账号和数据目录。源码仓库中的 Python 模块依赖系统服务，完整运行环境见下文。

## 源码与测试

[Chat 后台模块](platform/openwrt/package/elysiumd/files)包含 QQ 事件入口、模型请求和哔哩哔哩后台任务。管理服务和界面分别位于 [api](api) 和 [console](console)。

| 功能 | 入口 |
| --- | --- |
| 会话与回复 | [对话上下文](platform/openwrt/package/elysiumd/files/chat_context.py) · [回复行为](platform/openwrt/package/elysiumd/files/chat_behavior.py) · [账号记忆](platform/openwrt/package/elysiumd/files/chat_owner.py) |
| 消息与媒体 | [会话记录](platform/openwrt/package/elysiumd/files/chat_archive.py) · [媒体处理](platform/openwrt/package/elysiumd/files/chat_media.py) · [素材库](platform/openwrt/package/elysiumd/files/chat_library.py) |
| 哔哩哔哩 | [阅读任务](platform/openwrt/package/elysiumd/files/chat_bili_fish.py) · [阅读日记](platform/openwrt/package/elysiumd/files/chat_bili_fish_diary.py) · [模型调用](platform/openwrt/package/elysiumd/files/chat_bili_fish_model.py) |

### 构建界面

在相邻目录准备 [Elysium OS](https://github.com/Echoe-Starely/Elysium-OS) 源码作为构建工具和公共组件来源。当前构建使用 `@elysium/ui@3.0.0-preview.11`，需要 SDK 的 `apps/console/src/components/` 中包含 `OsCheckbox.vue` 和 `OsDialog.vue`。独立应用随包携带玻璃复选框与弹窗样式。宿主未提供 `bindCheckbox` 时，复选框仍可通过原生输入的选中状态显示勾号。在应用仓库根目录执行以下命令。

~~~sh
(cd ../Elysium-OS && npm ci)
node console/build-app.mjs ../Elysium-OS
~~~

脚本在临时目录中加载本仓库的界面源码和图标，生成 `.tmp/elysium-chat.js`，不会修改系统源码。
### 构建应用服务

在 Linux 上准备 Rust、x86-64 musl 工具链和包含 r1294 历史的 Elysium OS 仓库。以下命令从应用仓库根目录执行，只在临时目录里使用固定版本的系统接口和公共库。应用接口的实现取自本仓库的 [api](api) 目录。

~~~sh
set -eo pipefail
sdk=$(mktemp -d)
git -C ../Elysium-OS archive 6838c8afc2dc0889abc7466176d076b8a99c5ebd \
  Cargo.toml Cargo.lock crates vendor platform/openwrt/profiles \
  platform/openwrt/package/elysiumd/files packages/contracts | tar -xf - -C "$sdk"
cp api/* "$sdk/crates/elysiumd/src/"
(cd "$sdk" && cargo build --locked --release --target x86_64-unknown-linux-musl -p elysiumd --bin chat-api)
~~~

构建只生成应用二进制文件，不会安装或发布。打包时将 `chat-api`、界面模块和 Python 模块一起签名。Python 模块使用扁平的 USTAR 归档，保留 `worker.py`、`chat_bili_daemon.py` 和 `chat_app_runtime.py` 三个入口。其余模块以 `chat_` 开头，凭据保险库由系统管理。

### 离线测试

使用 Python 3.11 或更新版本，从仓库根目录执行以下命令。

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

Windows 可以将 `python3` 换为 `python`。测试使用临时目录、模拟服务和本机套接字，无需登录真实平台或填写模型密钥。测试涵盖动作选择、模型重试、上下文限制和跨天记忆恢复。模拟错误响应时会输出重试日志，请查看最后的测试结果。

### 运行环境

Chat 的后台任务在路由器上运行。Elysium OS 提供服务监管、权限隔离、管理网关、凭据保护、原生 QQ 运行环境和浏览器引擎。

- 哔哩哔哩发现和发布模块使用应用包内的 `chat_bili_auth`。
- 媒体功能会读取系统表情映射 `qq-faces.json`，音视频处理会调用 FFmpeg 和 FFprobe。
- 素材库依赖运行环境提供的 `cryptography` 或 libsodium。

## 许可证

Elysium Chat 的自有代码采用 [GPL-3.0-or-later](LICENSE)。你可以选择按照自由软件基金会发布的《GNU 通用公共许可证》第 3 版或任何后续版本使用、修改和再分发这些代码。

第三方组件遵循各自的许可证。

## 参考与致谢

- **QQ 接入**　Elysium OS 的 [QQ 适配器](https://github.com/Echoe-Starely/Elysium-OS/blob/main/platform/openwrt/package/elysiumd/files/qq-native.py) 使用 [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) 接入 QQ。Chat 通过 [OneBot 11](https://github.com/botuniverse/onebot-11) 接口接收消息事件、查询联系人和发送回复。
- **「养鱼」与 B 站日记**　独立角色按作息浏览视频、记录感想和撰写日记的设计参考了 [Alterssss/dsh-bili-whale](https://github.com/Alterssss/dsh-bili-whale)。
