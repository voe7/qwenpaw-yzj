# 云之家机器人 × QwenPaw

将云之家（YunZhiJia）群聊接入 QwenPaw 2.x。这个 Python 通道插件移植了 TypeScript 项目 [openclaw-yzj](https://github.com/kingdee/openclaw-yzj) 的群聊收发功能，按云之家通信协议独立实现。机器人通过 WebSocket 接收群消息，QwenPaw 智能体处理后通过 HTTPS 回复原群。

**插件 ID** `yzj` · **Python** 3.11–3.13 · **QwenPaw 插件 SDK** 1.2.0 · **许可** [Apache-2.0](LICENSE)

[安装与启用](#安装与启用) · [配置](#配置) · [联调与排查](#联调与排查) · [离线自测](#离线自测) · [参考项目与致谢](#参考项目与致谢)

> **会话隔离**　每个通道实例连接一个机器人。同一 `robotId` 下的所有群共享会话。如需隔离不同群的上下文，请为各群分别配置机器人和通道实例。

## 特性

| 能力 | 行为 |
| --- | --- |
| WebSocket 长连接 | 从机器人发送地址推导 WSS 地址，定时心跳，断线后按退避间隔重连 |
| 文本接收与去重 | 只接收 `type=2` 文本，同一实例在 10 分钟内过滤重复消息 ID |
| 群消息过滤 | 可要求群成员 @机器人，支持宿主按发送者 OpenID 控制访问 |
| 引用回复 | 通过 HTTP POST 发送文本和 Markdown 源文，有消息 ID 时引用原文 |
| 凭据脱敏 | 以密码字段读取发送地址，断线日志只记录原因和重试间隔，发送异常不回显地址或正文 |
| 优雅停止 | 使用 SDK 的 `resources` 管理回调、读取任务和网络连接，清理失败时允许宿主重试 |

## 安装与启用

### 1. 准备环境

- 初始化 QwenPaw 2.x，确认目标智能体已配置可用模型。插件使用公开插件 SDK 1.2.0 和 [aiohttp 依赖](yzj/requirements.txt)（`>=3.9,<4`）。
- 将支持 WebSocket 收消息的机器人加入专用测试群，保存其完整 HTTPS 发送地址。
- 确认宿主能访问发送地址，以及同一主机、端口上的 WSS 服务。

### 2. 安装插件

在仓库根目录执行以下命令。安装源为包含 `plugin.json` 的完整 `yzj/` 目录。

```sh
qwenpaw plugin install ./yzj
qwenpaw plugin list
qwenpaw plugin info yzj
```

确认插件 ID 为 `yzj`，依赖安装成功。运行中的 QwenPaw 会尝试热安装。若宿主尚未运行，执行 `qwenpaw app` 启动并加载插件。若曾禁用插件，请先在插件管理中重新启用。

### 3. 启用频道

打开 [QwenPaw 控制台](http://127.0.0.1:8088/)（默认地址），选择目标智能体，进入 **设置 → 频道 → 云之家**。填入机器人发送地址，保留默认超时，打开频道开关并保存。随后按[联调步骤](#联调与排查)验证收发。

> **保护凭据**　完整发送地址包含 `yzjtoken`。只在目标智能体的频道配置中录入，避免写入命令行、源码、工单或截图。

## 配置

### 插件字段

[通道注册入口](yzj/main.py) 通过 `ChannelSpec.config_fields` 声明以下两个字段。

| 名称 | 用途 | 敏感 | 默认值 |
| --- | --- | --- | --- |
| `sendMsgUrl` | 必填，完整 HTTPS 发送地址，须含非空 `yzjtoken`。插件仅通过 `context.config.secret("sendMsgUrl")` 读取 | 是，整个地址 | 无 |
| `timeout` | HTTP 请求和 WebSocket 握手的超时，单位为毫秒。界面最小值为 `1`，插件换算为秒后交给 aiohttp | 否 | `10000`（10 秒） |

### 宿主开关与群消息策略

`plugins.yzj.enabled` 属于 QwenPaw 全局配置。其余字段位于智能体工作区 `agent.json` 的 `channels.yzj` 下。插件将所有入站消息标记为群消息，私聊策略不参与过滤。

| 名称 | 用途 | 敏感 | 默认值 |
| --- | --- | --- | --- |
| `plugins.yzj.enabled` | 加载插件并注册频道 | 否 | `true` |
| `enabled` | 启动当前工作区的机器人连接 | 否 | `false` |
| `group_disabled` | 忽略所有群消息 | 否 | `false` |
| `require_mention` | 仅接受识别到 @机器人的消息 | 否 | `false` |
| `access_control_group` | 启用宿主群消息访问控制，按发送者 OpenID 检查 | 否 | `false` |
| `group_policy` | 宿主群策略，可选 `open` 或 `allowlist` | 否 | `open` |
| `allow_from` | 宿主允许列表，单独填写该列表不会开启访问控制 | 是，含用户标识 | `[]` |
| `deny_message` | 宿主拒绝访问时的提示文案 | 否 | 空字符串 |

### 迁移检查（待运行时核实）

- **地址注入**　原项目仅在向导帮助中提及 `YZJ_SEND_MSG_URL`，本插件不读取该环境变量。若部署系统支持注入，请确认它实际填充了 `sendMsgUrl`，不要打印字段值。
- **超时单位**　原项目的配置 schema 默认值为 `10`，账户解析和向导使用 `10000`，向导标注毫秒，原发送逻辑未执行超时限制。迁移前请核对旧配置和部署层的单位。若旧值表示 10 秒，请在本插件中填 `10000`。

## 联调与排查

| 步骤 | 操作 | 预期结果 |
| --- | --- | --- |
| 1. 建连 | 在服务端检查 `/xuntong/websocket` 的升级响应和心跳，只记录状态码与时间 | HTTP 101，连接保持，约每 15 秒一次 ping/pong |
| 2. 收消息 | 用真实机器人名发送 `@机器人名 请回复联调甲`，在目标智能体会话中查找唯一标记 | 标记只出现一次。默认无需 @，开启 `require_mention` 后用两个新标记分别测试带 @ 和不带 @ 的消息，应只有前者进入会话 |
| 3. 收回复 | 在群里核对回复，有条件时核对服务端的一次 JSON POST 和 2xx 响应 | 有 `msgId` 时引用原文，`groupType=3` 时不额外通知发送者。以群内实际收到为准 |
| 4. 断线恢复 | 在测试环境短暂断网，恢复后发送新标记 | 日志出现 `YunZhiJia WebSocket disconnected`，带 `reason` 和 `retry_seconds`。恢复后只回复一次 |
| 5. 停止与重启 | 关闭频道，再启用并发送新标记 | 关闭后停止重试，重新启用后无重复回复 |

- **无法查看服务端记录**　`start()` 返回只表示后台任务已启动，插件没有握手成功日志。可用第 2 步的真实入站消息确认连接。
- **HTTP 401 或 403**　检查机器人权限以及发送地址是否失效。保留 TLS 证书校验，插件发送 HTTP 请求时不跟随重定向。
- **分享排障信息**　仅提供脱敏事件、异常类、状态码和重试时间。请勿附上完整地址、查询参数、原始帧或消息正文。

## 消息与生命周期

### 连接与恢复

插件使用发送地址的主机、端口和令牌构造 WSS 地址。支持直接业务帧、`robotMessage` 嵌套帧及控制通知。对 `directPush` / `msgChg` 通知，仅在 `needAck=true` 且 `seq` 为数字时回传确认。

每 15 秒发送一次原生 ping。若心跳检查发现连接已静默 45 秒，插件会重连。连续收到 3 个无效帧也会触发重连。重试间隔依次为 **1、2、5、10、30、60 秒**，随后保持 60 秒，握手成功后重置。

### 会话与去重

- 协议缺少独立会话 ID 和可靠的私聊标识。插件沿用原项目 `inbound-dispatcher.ts` 的群路由规则，会话 ID 为 `yzj:<robotId>`。`operatorOpenid` 同时作为发送者、访问控制身份和回复目标。
- 插件通过原文中的 `@机器人名` 推断 `mentioned`。名称后须为分隔符或文本结尾，例如 `@小云 请总结` 可以识别，`@小云请总结` 无法识别。宿主按 `require_mention` 决定是否过滤。
- 回调通过启动时的事件循环跨线程投递，调用同步的 `context.receive`。成功投递后按实例在内存中记录 `msgId`，有效期 10 分钟。空 ID 不去重，重连保留记录，重启或热重载清空记录。

### 发送与停止

- 文本和 Markdown 合并为 `msgtype=2` 发送，保留表格等 Markdown 源文，不依赖 OpenClaw 表格转换器。主动发送时用 `OutgoingMessage.target` 指定通知 OpenID，`groupType=3` 时通知列表为空。
- HTTP 2xx 仅表示请求成功。插件不解析平台业务码或返回的消息 ID，也不会自动重试发送。
- `start(context)` 创建 `context.resources.child()` 子作用域并在后台建连。`stop(context)` 停用回调、取消读取任务、关闭当前 WebSocket 和 HTTP 会话，确认全部清理完毕后才返回 `True`。清理失败时保留资源归属，供宿主重试。

## 暂未实现的能力

- **Webhook 入站与验签**　仅支持 WebSocket 入站，不提供 `inboundMode`、`webhookPath` 或 `secret` 配置。
- **多账户聚合**　每个实例仅连接一个机器人，不支持 `accounts` 或 `defaultAccount`。
- **更多消息类型**　不支持媒体收发、表情回应（reaction）、线程（thread）、投票（poll）、原生命令或流式输出。引用回复不创建线程。
- **其他认证方式**　不支持 OAuth / AppKey 登录、令牌续期或自动刷新。更换令牌后需更新发送地址并重启频道。

## 目录结构

```text
.
├── yzj/                  # 可直接安装的插件目录
│   ├── plugin.json       # SDK 版本、能力与 Python 入口
│   ├── main.py           # 注册 ChannelSpec 和配置字段
│   ├── channel.py        # 连接、心跳、重连、去重、投递、发送与停止
│   ├── protocol.py       # 地址推导、帧解析、SDK 消息映射与回复体
│   └── requirements.txt  # 运行依赖
├── tests/
│   └── test_yzj.py       # SDK 和网络替身、离线测试
├── LICENSE
└── README.md
```

插件通过 `entry.backend` 在宿主进程内注册 `ChannelSpec("yzj", …)`。当前 SDK 检查器会对 `type=channel` 执行独立进程描述符检查，因此清单使用 `type=general`，无需 `channel.json` 或独立运行器。

## 离线自测

在仓库根目录运行以下命令。测试只依赖 Python 标准库和 aiohttp，无需安装或启动 QwenPaw，也不会连接云之家。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r yzj/requirements.txt
.venv/bin/python -Werror -m unittest discover -s tests -v
```

当前共 26 项测试，覆盖插件注册、协议解析、消息投递、引用回复、超时、重连、脱敏和资源清理。

## 参考项目与致谢

| 项目 | 用途 | 许可证 |
| --- | --- | --- |
| [QwenPaw](https://github.com/agentscope-ai/QwenPaw) | 目标平台，提供 Python 插件 SDK、通道接口与资源管理 | [Apache License 2.0](https://github.com/agentscope-ai/QwenPaw/blob/b00e36b07a8c96d7ec9053bf9efcf50ee7e7bde9/LICENSE) |
| [openclaw-yzj](https://github.com/kingdee/openclaw-yzj) | 原 TypeScript 项目，本插件参考其云之家通信协议独立实现 | 上游 [README「许可证」](https://github.com/kingdee/openclaw-yzj/blob/430886af6d51be444ec35a06f295ba4d1ff0502d/README.md#L845-L847) 声明 MIT，所核查版本没有独立的 LICENSE 文件 |

## 开源协议

本项目采用 [Apache-2.0](LICENSE)，与 QwenPaw 一致。若 openclaw-yzj 后续变更许可声明，需重新评估兼容性。
