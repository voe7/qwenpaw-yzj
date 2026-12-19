"""YunZhiJia wire format and mapping to public SDK messages."""

import json
import math
import re
from urllib.parse import parse_qs, quote, urlsplit

from qwenpaw.plugins.channels import ChannelMessage, OutgoingMessage
from qwenpaw.plugins.messages import ContentBlock


def websocket_url(send_url: str) -> str:
    try:
        # urlsplit silently strips tabs and newlines, even inside the host.
        if not send_url.isprintable():
            raise ValueError
        parts = urlsplit(send_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port == 0
            or "\\" in parts.netloc
            or any(c.isspace() for c in parts.netloc)
        ):
            raise ValueError
        query = parse_qs(parts.query, keep_blank_values=True, errors="strict")
        token = query.get("yzjtoken", [""])[0].strip()
    except ValueError:
        # Parser exceptions may include the full URL.
        raise ValueError("Invalid HTTPS sendMsgUrl") from None

    if not token:
        raise ValueError("Missing yzjtoken in sendMsgUrl")
    return f"wss://{parts.netloc}/xuntong/websocket?yzjtoken={quote(token, safe='')}"


def _number(value: object) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _name(value: object) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def decode_frame(data: str) -> ChannelMessage | dict | None:
    """Return a message, an ACK to write, or None for an ignored control/frame."""
    try:
        record = json.loads(data)
    except json.JSONDecodeError:
        record = data  # Plain ping/pong are also valid.
    if _name(record) in ("ping", "pong"):
        return None
    if not isinstance(record, dict) or not record:
        raise ValueError("Invalid frame")

    cmd = _name(record.get("cmd"))
    kind = _name(record.get("type"))
    if kind == "robotmessage":
        record = record.get("msg")

    strings = (
        "robotId",
        "robotName",
        "operatorOpenid",
        "operatorName",
        "msgId",
        "content",
    )
    if (
        not isinstance(record, dict)
        or not all(isinstance(record.get(key), str) for key in strings)
        or not _number(record.get("time"))
        or not _number(record.get("type"))
    ):
        # A complete business message takes precedence over control names.
        if kind != "robotmessage" and (cmd == "directpush" or kind == "msgchg"):
            if record.get("needAck") is True and _number(record.get("seq")):
                return {"cmd": "ack", "seq": record["seq"]}
            return None
        if kind != "robotmessage" and (cmd or kind or _name(record.get("event"))):
            return None
        raise ValueError("Incomplete robot message")
    if record["type"] != 2:
        return None  # No media support.

    sender = record["operatorOpenid"].strip()
    robot = record["robotId"].strip()
    text = record["content"].strip()
    if not sender or not robot or not text:
        raise ValueError("Missing sender, robot or text")

    name = record["operatorName"].strip() or "未知用户"
    bot = record["robotName"].strip()
    mid = record["msgId"].strip()
    group_type = record.get("groupType")
    # No structured mentions on this wire. The SDK applies require_mention
    # (off by default) using the literal @robotName in the original text.
    mentioned = bool(bot and re.search(r"@" + re.escape(bot) + r"(?!\w)", text))
    # inbound-dispatcher.ts routes every event by robotId as a group.
    # groupType only changes notifications, not session or ACL identity.
    # SDK 1.0 and 1.1 only carry the display name in our reply metadata.
    sender_fields = (
        {"sender_name": name} if hasattr(ChannelMessage, "sender_name") else {}
    )
    return ChannelMessage(
        sender_id=sender,
        acl_sender_id=sender,
        session_id=f"yzj:{robot}",
        session_scope="group",
        is_group=True,
        mentioned=mentioned,
        reply_to=sender,
        message_id=mid,
        content=(ContentBlock(text=text),),
        metadata={
            "groupType": group_type if _number(group_type) else 0,
            "replyMsgId": mid,
            "replySummary": text,
            "replyPersonName": name,
        },
        **sender_fields,
    )


def outbound_payload(message: OutgoingMessage) -> dict:
    if any(part.type not in ("text", "markdown") for part in message.content):
        raise ValueError("YunZhiJia only supports text and Markdown")
    # Markdown is carried as plain text. There is no separate rich message type.
    text = "".join(part.text for part in message.content)
    if not text.strip():
        raise ValueError("Empty YunZhiJia message")
    body = {"msgtype": 2, "content": text}
    meta = message.metadata
    if meta.get("groupType") == 3:
        body["notifyParams"] = []
    elif message.target:
        body["notifyParams"] = [{"type": "openIds", "values": [message.target]}]
    if meta.get("replyMsgId"):
        body["paramType"] = 3
        body["param"] = {
            "replyMsgId": meta["replyMsgId"],
            "replyTitle": "",
            "isReference": True,
            "replySummary": meta.get("replySummary", ""),
            "replyPersonName": meta.get("replyPersonName", ""),
        }
    return body
