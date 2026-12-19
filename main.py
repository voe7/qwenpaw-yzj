"""In-process QwenPaw channel registration. No I/O during discovery."""

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.channels import ChannelSpec

from .channel import YunZhiJia


class Plugin:
    def register(self, context: PluginContext) -> None:
        context.register_channel(
            ChannelSpec(
                name="yzj",
                label="云之家",
                create=YunZhiJia,
                streaming=False,
                config_fields=(
                    {
                        "name": "sendMsgUrl",
                        "type": "password",
                        "label": "机器人发送地址",
                        "help": "含 yzjtoken 的完整 HTTPS 地址",
                        "required": True,
                    },
                    {
                        "name": "timeout",
                        "type": "number",
                        "label": "请求超时（毫秒）",
                        "default": 10000,
                        "min": 1,
                    },
                ),
            )
        )


plugin = Plugin()
