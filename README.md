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

## 在 QwenPaw 中安装并启用

1. 在已初始化 QwenPaw 的机器上，确认目标智能体已配置可用模型。准备一个加入测试群、可通过 WebSocket 接收消息的云之家机器人，妥善保存它的完整发送地址。宿主需要能访问该地址的 HTTPS 和同一主机、端口的 WSS 服务。
2. 在仓库根目录执行以下命令，安装源指向包含 `plugin.json` 的子目录。

   ```sh
   qwenpaw plugin install ./yzj
   qwenpaw plugin list
   qwenpaw plugin info yzj
   ```

3. 核对插件 ID 为 `yzj`，并确认依赖安装成功。运行中的 QwenPaw 会尝试热安装。若安装时宿主未运行，执行 `qwenpaw app` 启动并加载插件。若此前禁用过该插件，先在宿主插件管理中重新启用。
4. 打开控制台（默认 `http://127.0.0.1:8088/`），选择目标智能体，在 **设置 → 频道 → 云之家** 中填入机器人发送地址，保留默认超时，打开频道开关并保存。为避免不同群共用会话，先用专用测试机器人验证。

## 配置

插件在 `ChannelSpec.config_fields` 中声明两个字段。请只在目标智能体的频道配置中录入地址，避免将其写入命令行、代码、工单或截图。

| 字段 | 用途 | 敏感 | 默认值 |
| --- | --- | --- | --- |
| `sendMsgUrl` | 必填。机器人完整 HTTPS 发送地址，须含非空 `yzjtoken`。作为密码字段，仅通过 `context.config.secret("sendMsgUrl")` 读取 | 是，整个地址均视为凭据 | 无 |
| `timeout` | HTTP 请求与 WebSocket 握手的超时，单位为毫秒。界面最小值为 1，插件换算为秒交给 aiohttp | 否 | `10000`（10 秒） |

影响启用和入站的宿主设置如下。`plugins.yzj.enabled` 属于全局配置，其余字段属于智能体工作区 `agent.json` 的 `channels.yzj`。本插件只产生群消息，私聊策略不参与过滤。

| 字段 | 用途 | 敏感 | 默认值 |
| --- | --- | --- | --- |
| `plugins.yzj.enabled` | 加载插件并注册频道 | 否 | `true` |
| `enabled` | 启动该工作区的机器人连接 | 否 | `false` |
| `group_disabled` | 忽略全部群消息 | 否 | `false` |
| `require_mention` | 仅接受识别到 @机器人的群消息 | 否 | `false` |
| `access_control_group` | 启用宿主群消息访问控制，按发送者 OpenID 检查 | 否 | `false` |
| `group_policy` | 宿主群策略，可选 `open` 或 `allowlist` | 否 | `open` |
| `allow_from` | 宿主允许列表，单独设置此列表不能开启访问控制 | 含用户标识，勿公开 | `[]` |
| `deny_message` | 宿主拒绝访问时的提示文案 | 否 | 空字符串 |

### 迁移时待运行时核实

- `YZJ_SEND_MSG_URL` 只出现在原项目的向导帮助中。本插件不读取该变量。若部署系统声称支持注入，请核实它是否实际填充了 `sendMsgUrl`，不要通过打印值检查。
- 原项目 schema 的 `timeout` 默认值为 10，账户解析与向导使用 10000，向导标注毫秒，原发送逻辑未实施超时。迁移前需核实旧配置及部署层的单位。若旧值代表 10 秒，在本插件中应填 `10000`。

## 真实联调与排查

1. **确认建连。** `start()` 返回仅代表后台任务已启动。若可查看服务端连接记录，核对 `/xuntong/websocket` 的升级响应为 HTTP 101，并观察连接保持及约 15 秒一次的 ping/pong。只查看状态码和时间，避免记录查询参数。插件没有握手成功日志，无服务端视图时可用下一步的真实入站确认连接。
2. **确认入站。** 在测试群发送含唯一标记的文本，例如“@机器人名 请回复联调甲”，用实际机器人名替换占位词。在目标智能体的会话中核对该标记只出现一次。默认不要求 @，开启 `require_mention` 后，再分别发送带 @ 和不带 @ 的新文本，应只有前者进入会话。
3. **确认出站。** 检查群内收到对应回复。有 `msgId` 时应引用原文，`groupType=3` 时不额外通知发送者。可在服务端核对一次 JSON POST 和 2xx 响应，最终以群内实际收到为准。看到 `HTTP 401` 或 `HTTP 403` 时，核对机器人权限与地址是否已失效。
4. **验证恢复与停止。** 在测试环境短暂断开连接，查看 `YunZhiJia WebSocket disconnected` 及 `reason`、`retry_seconds`，恢复后发送新标记确认只回复一次。关闭频道后应停止重试，再启用并确认没有重复回复。

保留 TLS 证书校验，HTTP 发送不跟随重定向。排障时仅分享脱敏后的事件、异常类、状态码与重试时间，避免分享完整地址、原始帧和消息正文。

## 消息与生命周期

- 使用宿主内 `ChannelSpec`。清单的 `type` 为 `general`，用 `entry.backend` 加载并注册通道。该版本的 SDK 检查器会对 `type=channel` 执行独立进程描述符检查，因此这里没有 `channel.json` 或独立 runner。
- 从发送地址的主机、端口和令牌构造 WSS 连接。支持直接业务帧、`robotMessage` 嵌套帧、控制通知和要求确认的 `directPush` / `msgChg`。每 15 秒发送原生 ping，心跳检查时若已 45 秒无活动，或连续 3 帧无效，则重连。重试间隔依次为 1、2、5、10、30、60 秒，之后保持 60 秒，握手成功重置。
- 只接收 `type=2` 文本。沿用原 `inbound-dispatcher.ts` 的群路由，同一 `robotId` 共享会话，`operatorOpenid` 用作发送人、ACL 身份和回复目标。协议没有独立会话 ID 或可靠的私聊标识，请勿让需要隔离的会话共用机器人。仅用文本中的 `@机器人名` 推断 `mentioned`，名字后需为分隔符或文本结尾。宿主开启提及时会过滤未识别的消息。
- 回调通过启动时的事件循环调用同步的 `context.receive`。以实例为单位在内存中去重 10 分钟，空 `msgId` 不去重。重连保留记录，重启或热重载会清空。
- 主动发送用 `OutgoingMessage.target` 指定通知 OpenID。入站回复在有消息 ID 时携带引用，`groupType=3` 时发送空通知列表。文本和 Markdown 合并为 `msgtype=2`，保留 Markdown 源文，包括表格，不依赖 OpenClaw 的表格转换器。HTTP 2xx 表示请求成功，不解析平台业务码或返回消息 ID，不自动重试发送。
- `start(context)` 建立资源子作用域，连接在后台启动。`stop(context)` 关闭回调、读任务、当前 WebSocket 和 HTTP 会话，确认完成才返回 `True`。清理失败时保留资源归属，供宿主重试。

## 暂未实现的能力

- 仅支持 WebSocket 入站。没有 Webhook 路由或验签，不提供 `inboundMode`、`webhookPath`、`secret` 配置。
- 每个实例仅连接一个机器人。没有多账户聚合、`accounts` 或 `defaultAccount`。
- 不支持媒体收发、reaction、线程（thread）、投票（poll）、原生命令和流式输出。引用消息不创建线程。
- 不支持 OAuth / AppKey 登录、令牌续期或自动刷新。更换令牌后需更新发送地址并重启频道。

## 离线自测

在本仓库根目录运行以下命令。测试只需 aiohttp 和 Python 标准库，不安装或启动 QwenPaw，不连接云之家。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r yzj/requirements.txt
.venv/bin/python -Werror -m unittest discover -s tests -v
```
