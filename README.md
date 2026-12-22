# Elysium Chat

Elysium Chat 是 Elysium OS 的原生聊天应用。它在路由器上处理会话、回复规则、记忆和媒体，并为已授权的账号提供内容阅读与记录功能。

This repository contains the 29 Python modules that Elysium OS r1276 can update independently, together with offline tests. The OS provides the service processes, authentication and management interface.

## 从哪里开始

应用模块使用设备上的[原始相对路径](platform/openwrt/package/elysiumd/files)。首批源码对应 **r1276** 的应用更新范围。

| 功能 | 入口 |
| --- | --- |
| 会话与回复 | [对话上下文](platform/openwrt/package/elysiumd/files/chat_context.py) · [回复行为](platform/openwrt/package/elysiumd/files/chat_behavior.py) · [账号记忆](platform/openwrt/package/elysiumd/files/chat_owner.py) |
| 消息与媒体 | [会话记录](platform/openwrt/package/elysiumd/files/chat_archive.py) · [媒体处理](platform/openwrt/package/elysiumd/files/chat_media.py) · [素材库](platform/openwrt/package/elysiumd/files/chat_library.py) |
| 哔哩哔哩 | [阅读任务](platform/openwrt/package/elysiumd/files/chat_bili_fish.py) · [阅读日记](platform/openwrt/package/elysiumd/files/chat_bili_fish_diary.py) · [模型调用](platform/openwrt/package/elysiumd/files/chat_bili_fish_model.py) |
| X | [关注动态](platform/openwrt/package/elysiumd/files/chat_x_feed.py) · [任务调度](platform/openwrt/package/elysiumd/files/chat_x_fish_schedule.py) |

## 离线测试

使用 Python 3.11 或更新版本，从仓库根目录执行以下命令。

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

Windows 可以将 `python3` 换为 `python`。测试使用临时目录、模拟服务和本机套接字，无需登录真实平台或填写模型密钥。测试涵盖动作选择、模型重试、上下文限制和跨天记忆恢复。模拟错误响应时会输出重试日志，请查看最后的测试结果。

## 运行环境

这些模块由 Elysium OS 的后台服务加载。管理网关、登录适配器、凭据存储、浏览器进程和服务启动脚本随系统提供。完整运行需要相应的系统组件。

- 哔哩哔哩发现和发布模块使用系统提供的 `chat_bili_auth`。
- 媒体功能会读取系统表情映射 `qq-faces.json`，音视频处理会调用 FFmpeg 和 FFprobe。
- 素材库依赖运行环境提供的 `cryptography` 或 libsodium。

## 设备更新

在支持应用更新的系统中，打开「生态 → Elysium Chat → 检查更新」。设备从 [GitHub Releases](https://github.com/Echoe-Starely/Elysium-Chat/releases) 读取 `elysium-chat.elyrel` 和 `elysium-chat.elyapp`，校验系统版本、签名和内容摘要。源码提交不会触发安装。升级时请使用正式签名包，保留设备现有的账号和数据目录。
