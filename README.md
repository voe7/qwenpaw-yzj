# 云之家机器人通道

将 `yzj/` 作为一个完整插件目录交给 QwenPaw 2.x 的 Python 插件加载器。要求公开插件 SDK 1.2.0，使用 Python 3.11–3.13 和 `yzj/requirements.txt` 中的 aiohttp。每个通道实例连接一个机器人。

| 路径 | 用途 |
| --- | --- |
| `yzj/plugin.json` | 声明 SDK 版本、`channels` 等能力和 Python 入口 |
| `yzj/main.py` | 注册 `ChannelSpec("yzj", …)` 与通道配置 |
| `yzj/channel.py` | 连接、心跳、重连、去重、跨线程投递、发送和停止 |
| `yzj/protocol.py` | 地址推导、帧解析、SDK 消息映射与回复体 |
| `yzj/requirements.txt` | 插件运行依赖 |
| `tests/test_yzj.py` | SDK 和网络替身、离线测试 |

## 配置

在宿主的通道配置中选择云之家，填入发送地址并启用通道。

| 选项 | 说明 |
| --- | --- |
| `sendMsgUrl` | 必填密码字段。粘贴机器人完整 HTTPS 发送地址，必须含非空 `yzjtoken`。地址等同凭据，只通过 `context.config.secret()` 读取。 |
| `timeout` | 正数，单位毫秒，默认 10000。用于 HTTP 请求和 WebSocket 握手。 |
| `enabled`、`require_mention`、群访问策略 | 由宿主管理。默认不要求 @，与原插件一致。 |

原项目只在向导文案提到 `YZJ_SEND_MSG_URL`，本插件不主动读取环境变量。请求超时沿用 `accounts.ts` 的默认数值与向导的毫秒单位，并实际施加超时。保留 TLS 证书验证，HTTP 发送不跟随重定向。日志只记录固定事件、异常类名和重试时间，排障时请勿分享完整地址或原始帧。

## 消息与生命周期

- 使用宿主内 `ChannelSpec`。清单的 `type` 为 `general`，用 `entry.backend` 加载并注册通道。该版本的 SDK 检查器会对 `type=channel` 执行独立进程描述符检查，因此这里没有 `channel.json` 或独立 runner。
- 从发送地址的主机、端口和令牌构造 WSS 连接。支持直接业务帧、`robotMessage` 嵌套帧、控制通知和要求确认的 `directPush` / `msgChg`。每 15 秒发送原生 ping，心跳检查时若已 45 秒无活动，或连续 3 帧无效，则重连。重试间隔依次为 1、2、5、10、30、60 秒，之后保持 60 秒，握手成功重置。
- 只接收 `type=2` 文本。沿用原 `inbound-dispatcher.ts` 的群路由，同一 `robotId` 共享会话，`operatorOpenid` 用作发送人、ACL 身份和回复目标。协议没有独立会话 ID 或可靠的私聊标识，请勿让需要隔离的会话共用机器人。仅用文本中的 `@机器人名` 推断 `mentioned`，名字后需为分隔符或文本结尾。宿主开启提及时会过滤未识别的消息。
- 回调通过启动时的事件循环调用同步的 `context.receive`。以实例为单位在内存中去重 10 分钟，空 `msgId` 不去重。重连保留记录，重启或热重载会清空。
- 主动发送用 `OutgoingMessage.target` 指定通知 OpenID。入站回复在有消息 ID 时携带引用，`groupType=3` 时发送空通知列表。文本和 Markdown 合并为 `msgtype=2`，保留 Markdown 源文，包括表格，不依赖 OpenClaw 的表格转换器。HTTP 2xx 表示请求成功，不解析平台业务码或返回消息 ID，不自动重试发送。
- `start(context)` 建立资源子作用域，连接在后台启动。`stop(context)` 关闭回调、读任务、当前 WebSocket 和 HTTP 会话，确认完成才返回 `True`。清理失败时保留资源归属，供宿主重试。

## 范围

本期只支持 WebSocket 入站。宿主内上下文没有进程型通道的 ingress，未提供 Webhook 路由、签名或相关配置。未实现多账户聚合、媒体、reaction、线程、投票、原生命令、流式输出、OAuth / AppKey 登录、令牌续期或自动刷新。令牌更换后需要更新发送地址并重启通道。

## 离线自测

在本仓库根目录运行以下命令。测试只需 aiohttp 和 Python 标准库，不安装或启动 QwenPaw，不连接云之家。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r yzj/requirements.txt
.venv/bin/python -Werror -m unittest discover -s tests -v
```
