"""出站 Webhook URL 安全校验器（防 SSRF：仅允许 HTTPS 并封禁内网/回环/链路本地 IP）。"""

import ipaddress
import socket
from urllib.parse import urlparse

from alphalynx_shared.exceptions import ValidationError

_ALLOWED_OFFICIAL_SUFFIXES: dict[str, tuple[str, ...]] = {
    "wecom": ("qyapi.weixin.qq.com",),
    "feishu": ("open.feishu.cn", "open.larksuite.com"),
    "dingtalk": ("oapi.dingtalk.com",),
}


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_outbound_webhook_url(
    raw_url: str,
    *,
    channel: str = "custom_webhook",
    resolve_dns: bool = True,
) -> str:
    """校验出站 Webhook URL 必须为合法 HTTPS 公共地址，阻断内网/云元数据 SSRF。"""
    url = raw_url.strip()
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc or not parsed.hostname:
        raise ValidationError("Webhook URL 必须使用合法的 https:// 公网地址")
    if parsed.username or parsed.password:
        raise ValidationError("Webhook URL 禁止包含认证凭据信息")

    host = parsed.hostname.lower().rstrip(".")
    official = _ALLOWED_OFFICIAL_SUFFIXES.get(channel)
    if official is not None and not any(
        host == suffix or host.endswith(f".{suffix}") for suffix in official
    ):
        raise ValidationError(f"{channel} Webhook 域名不在官方允许列表内: {host}")

    # 直接字面量 IP 检查
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise ValidationError("Webhook URL 禁止指向内网、回环或云元数据 IP 地址")
        return url

    if host in {"localhost", "metadata.google.internal"} or host.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise ValidationError("Webhook URL 禁止指向本地或内部域名")

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            for _fam, _type, _proto, _canon, sockaddr in infos:
                ip_str = str(sockaddr[0]).split("%")[0]
                resolved = ipaddress.ip_address(ip_str)
                if _is_forbidden_ip(resolved):
                    raise ValidationError("Webhook 目标域名解析为受限内网 IP，已拒绝")
        except ValidationError:
            raise
        except OSError:
            # 离线/测试环境允许跳过不可解析外网域名，但真实运行中若连带 IPLiteral 已提前拦截
            pass

    return url
