<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/elysium-chat-on-dark.svg">
    <img src="assets/elysium-chat-on-light.svg" width="158" alt="">
  </picture>
</p>

<h1 align="center">Elysium Chat</h1>

<p align="center"><strong>为 QQ 对话和 B 站日记分别设定 AI 角色</strong></p>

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

**Elysium Chat** 是 [Elysium OS](https://github.com/Echoe-Starely/Elysium-OS) 的原生 AI 应用。接入 AI 服务商的模型 API 后，你可以分别设置「QQ 人设」和「养鱼人设」，为两个角色赋予不同的性格、表达方式和行为边界。

**QQ 对话**　你决定角色可以回复哪些好友和群聊、在什么情况下开口。例如，把角色的名字设为唤醒词，选择「私聊、群内 @ 我或匹配唤醒词」。在已授权的群里，有人 @ 它或在消息中提到它的名字时，它就会结合对话上下文，用你设定的语气回复。

**养鱼**　这是一个独立于 QQ 的 AI 角色。你可以给它起名、设定兴趣和作息。它会在安排好的时段浏览哔哩哔哩，挑选感兴趣的视频，记下观看时的感想，再用第一人称写成日记。翻到某一天，就能看到它看了什么、想到了什么。

## 功能特性

| 页面 | 主要功能 |
| --- | --- |
| 运行概览 | 查看服务和任务的运行情况。 |
| 账号登录 | 按需完成 QQ 或哔哩哔哩账号授权，检查登录状态。 |
| 模型账户 | 连接 AI 服务商的 API，选择模型并验证连接。 |
| 人设 | 分别编辑 QQ 和「养鱼」角色的简介、表达方式、边界与立场。 |
| QQ 设置 | 授权好友与群聊，设置回复规则和唤醒词，查看消息、管理素材。 |
| 养鱼 | 设置兴趣、排除词、阅读时段和写日记时间，按日期翻阅感想与日记。 |
| 用量 | 查看模型调用的使用情况。 |

## 第一次使用

从 Elysium OS 的「生态」打开 **Elysium Chat**。在「模型账户」选择服务商，按需填写 API 地址和密钥，点击「验证密钥并获取模型」。选择模型并保存后，点击「验证已保存模型」检查连接。

### 设置 QQ 角色与回复规则

1. 在「账号登录」中登录 QQ。进入「QQ 设置 → 联系人」，同步联系人，勾选允许回复的好友或群聊并保存授权。
2. 在「人设 → QQ 人设」里写下角色的性格、说话方式和需要遵守的边界。
3. 在「QQ 设置 → 回复规则」里选择允许回复的会话类型和触发条件。使用唤醒词时，填入希望触发回复的称呼。
4. 保存规则后点击「开启自动回复」。建议先只授权一个测试会话，在「QQ 设置 → 消息」查看实际回复。

### 创建独立的「养鱼」角色

1. 在「账号登录」完成哔哩哔哩授权。进入「人设 → 养鱼人设」，为角色取名，写下它的性格、表达方式与立场。
2. 在「养鱼 → 养鱼设置」选择感兴趣的主题，按需添加自定义兴趣和排除词。若要保留角色自己的日记与私人想法，勾选对应选项并保存。
3. 点击「开始一轮」试读。也可以开启 B 站定时阅读，设置阅读时段和写日记时间。页面时间按北京时间计算。
4. 日记生成后，在「养鱼 → 日记」选择日期，查看视频来源、观看感想和角色写下的日记。

**反馈问题时，请先遮住账号、登录二维码、模型密钥和私人消息。**

## 安装与更新

Elysium OS r1291 内置 Chat 1.0.3。在「生态 → Elysium Chat」里点击「检查更新」可以单独更新应用。若需本地安装，从 [Releases](https://github.com/Echoe-Starely/Elysium-Chat/releases/latest) 下载 `elysium-chat.elyapp`，再到「生态 → 安装应用」选择文件并确认。

Chat 窗口左上角的标志随应用包提供，自动适配浅色和深色主题。r1291 及以上系统也会在「生态」和应用切换栏显示同一标志。

设备通过 `elysium-chat.elyrel` 检查版本，安装前会校验系统兼容性、签名和内容摘要。更新时保留原有账号和数据目录。源码仓库中的 Python 模块依赖系统服务，完整运行环境见下文。

## 源码与测试

[24 个 Python 模块](platform/openwrt/package/elysiumd/files)沿用设备上的目录结构。

| 功能 | 入口 |
| --- | --- |
| 会话与回复 | [对话上下文](platform/openwrt/package/elysiumd/files/chat_context.py) · [回复行为](platform/openwrt/package/elysiumd/files/chat_behavior.py) · [账号记忆](platform/openwrt/package/elysiumd/files/chat_owner.py) |
| 消息与媒体 | [会话记录](platform/openwrt/package/elysiumd/files/chat_archive.py) · [媒体处理](platform/openwrt/package/elysiumd/files/chat_media.py) · [素材库](platform/openwrt/package/elysiumd/files/chat_library.py) |
| 哔哩哔哩 | [阅读任务](platform/openwrt/package/elysiumd/files/chat_bili_fish.py) · [阅读日记](platform/openwrt/package/elysiumd/files/chat_bili_fish_diary.py) · [模型调用](platform/openwrt/package/elysiumd/files/chat_bili_fish_model.py) |

### 构建界面

将本仓库与 [Elysium OS r1291](https://github.com/Echoe-Starely/Elysium-OS/tree/r1291) 放在同一目录下。在 Elysium OS 根目录执行以下命令，生成带有本仓库[图标资源](assets)的独立界面模块 `apps/console/dist/assets/elysium-chat.js`。

```sh
npm ci
node apps/console/build-apps.mjs chat ../Elysium-Chat/assets
```

### 离线测试

使用 Python 3.11 或更新版本，从仓库根目录执行以下命令。

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

Windows 可以将 `python3` 换为 `python`。测试使用临时目录、模拟服务和本机套接字，无需登录真实平台或填写模型密钥。测试涵盖动作选择、模型重试、上下文限制和跨天记忆恢复。模拟错误响应时会输出重试日志，请查看最后的测试结果。

### 运行环境

这些模块由 Elysium OS 的后台服务加载。管理网关、登录适配器、凭据存储、浏览器进程和服务启动脚本随系统提供。完整运行需要相应的系统组件。

- 哔哩哔哩发现和发布模块使用系统提供的 `chat_bili_auth`。
- 媒体功能会读取系统表情映射 `qq-faces.json`，音视频处理会调用 FFmpeg 和 FFprobe。
- 素材库依赖运行环境提供的 `cryptography` 或 libsodium。

## 许可证

Elysium Chat 的自有代码采用 [GPL-3.0-or-later](LICENSE)。你可以选择按照自由软件基金会发布的《GNU 通用公共许可证》第 3 版或任何后续版本使用、修改和再分发这些代码。

第三方组件遵循各自的许可证。

## 参考与致谢

- **QQ 接入**　Elysium OS 的 [QQ 适配器](https://github.com/Echoe-Starely/Elysium-OS/blob/main/platform/openwrt/package/elysiumd/files/qq-native.py) 使用 [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) 接入 QQ。Chat 通过 [OneBot 11](https://github.com/botuniverse/onebot-11) 接口接收消息事件、查询联系人和发送回复。
- **「养鱼」与 B 站日记**　独立角色按作息浏览视频、记录感想和撰写日记的设计参考了 [Alterssss/dsh-bili-whale](https://github.com/Alterssss/dsh-bili-whale)。
