import asyncio
import json
import socket
import ssl
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import aiohttp
import httpx

from .settings import get_discord_token, logger, runtime_state
from .telemetry import bot_telemetry, sanitize_log_text


def _format_step(
    key: str,
    label: str,
    ok: bool,
    latency_ms: int,
    detail: str,
    remediation: str = "",
) -> Dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "ok": bool(ok),
        "latencyMs": max(0, int(latency_ms)),
        "detail": sanitize_log_text(detail),
        "remediation": sanitize_log_text(remediation),
    }


async def run_gateway_diagnostics(bot: Any) -> Dict[str, Any]:
    """
    Execute an in-container diagnostic probe of Discord REST /gateway/bot, DNS,
    TCP/TLS, and WebSocket OP 10 Hello without disrupting the live Discord client.
    """
    steps: List[Dict[str, Any]] = []
    token, token_source = get_discord_token()
    gateway_url = "wss://gateway.discord.gg/?v=10&encoding=json"

    if not token:
        steps.append(
            _format_step(
                "token",
                "Bot Token",
                False,
                0,
                "No Discord bot token configured.",
                "Add DISCORD_TOKEN in .env or paste it in Discord Bot Token setup.",
            )
        )
        result = {
            "overallOk": False,
            "checkedAt": time.time(),
            "gatewayUrl": gateway_url,
            "tokenSource": token_source,
            "steps": steps,
        }
        runtime_state.last_gateway_probe = result
        return result

    steps.append(
        _format_step(
            "token",
            "Bot Token",
            True,
            0,
            f"Configured ({token_source})",
        )
    )

    # 1. REST /api/v10/gateway/bot & /api/v10/applications/@me
    t0 = time.monotonic()
    rest_ok = False
    app_info: Optional[Dict[str, Any]] = None
    members_portal_enabled: Optional[bool] = None
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(
                "https://discord.com/api/v10/gateway/bot",
                headers={"Authorization": f"Bot {token}"},
            )
            lat = int((time.monotonic() - t0) * 1000)
            if resp.status_code == 200:
                payload = resp.json()
                raw_url = str(payload.get("url") or "wss://gateway.discord.gg").rstrip("/")
                gateway_url = f"{raw_url}/?v=10&encoding=json"
                limit = payload.get("session_start_limit") or {}
                rem = limit.get("remaining")
                tot = limit.get("total")
                shards = payload.get("shards", 1)
                rest_ok = True
                steps.append(
                    _format_step(
                        "rest_gateway",
                        "REST /gateway/bot",
                        True,
                        lat,
                        f"HTTP 200 · shards={shards}, sessions={rem}/{tot}",
                    )
                )
                try:
                    app_resp = await client.get(
                        "https://discord.com/api/v10/applications/@me",
                        headers={"Authorization": f"Bot {token}"},
                    )
                    if app_resp.status_code == 200:
                        app_info = app_resp.json()
                except Exception:
                    app_info = None
            elif resp.status_code == 401:
                steps.append(
                    _format_step(
                        "rest_gateway",
                        "REST /gateway/bot",
                        False,
                        lat,
                        "HTTP 401 Unauthorized (invalid or revoked bot token)",
                        "Reset and re-paste the Bot Token from Discord Developer Portal -> Bot.",
                    )
                )
            else:
                steps.append(
                    _format_step(
                        "rest_gateway",
                        "REST /gateway/bot",
                        False,
                        lat,
                        f"HTTP {resp.status_code}: {resp.text[:160]}",
                        "Check Discord API status or rate-limit headers.",
                    )
                )
    except Exception as exc:
        lat = int((time.monotonic() - t0) * 1000)
        steps.append(
            _format_step(
                "rest_gateway",
                "REST /gateway/bot",
                False,
                lat,
                f"{type(exc).__name__}: {exc}",
                "Verify container outbound HTTPS access and DNS resolution for discord.com.",
            )
        )

    if isinstance(app_info, dict):
        app_name = str(app_info.get("name") or "Discord App")
        app_id = str(app_info.get("id") or "?")
        flags = int(app_info.get("flags") or 0)
        members_portal_enabled = bool(flags & ((1 << 14) | (1 << 15)))
        presence_portal_enabled = bool(flags & ((1 << 12) | (1 << 13)))
        msg_content_portal_enabled = bool(flags & ((1 << 18) | (1 << 19)))
        portal_remediation = ""
        if not members_portal_enabled:
            portal_remediation = (
                f"Discord App '{app_name}' ({app_id}) does not have Server Members Intent saved yet. "
                "Enable Server Members Intent under Discord Developer Portal -> Bot -> Privileged Gateway Intents, "
                "click Save Changes, then click Reconnect."
            )
        elif not msg_content_portal_enabled:
            portal_remediation = (
                "Optional: Message Content Intent is OFF — @Res mentions work, but 'hey res' wake phrases "
                "and recent channel history require Message Content Intent ON in Discord Developer Portal."
            )
        steps.append(
            _format_step(
                "app_intents",
                "Portal App Intents",
                members_portal_enabled,
                0,
                (
                    f"App '{app_name}' ({app_id}) · "
                    f"Members={'ON' if members_portal_enabled else 'OFF'}, "
                    f"Presence={'ON' if presence_portal_enabled else 'OFF'}, "
                    f"MsgContent={'ON' if msg_content_portal_enabled else 'OFF'}"
                ),
                portal_remediation,
            )
        )

    parsed = urlparse(gateway_url)
    host = parsed.hostname or "gateway.discord.gg"
    port = parsed.port or 443

    # 2. DNS Lookup (IPv4 & IPv6)
    t0 = time.monotonic()
    ipv4_addrs: List[str] = []
    ipv6_addrs: List[str] = []
    try:
        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=5.0,
        )
        lat = int((time.monotonic() - t0) * 1000)
        for family, _stype, _proto, _canon, sockaddr in infos:
            ip = str(sockaddr[0])
            if family == socket.AF_INET and ip not in ipv4_addrs:
                ipv4_addrs.append(ip)
            elif family == socket.AF_INET6 and ip not in ipv6_addrs:
                ipv6_addrs.append(ip)
        dns_ok = bool(ipv4_addrs or ipv6_addrs)
        remediation = ""
        if not ipv4_addrs and ipv6_addrs:
            remediation = "Only IPv6 resolved; ensure Docker container has IPv6 routing or enable IPv4 DNS."
        steps.append(
            _format_step(
                "dns_resolution",
                "DNS Lookup",
                dns_ok,
                lat,
                f"{host} -> IPv4={len(ipv4_addrs)} ({', '.join(ipv4_addrs[:2]) or 'none'}), IPv6={len(ipv6_addrs)}",
                remediation,
            )
        )
    except Exception as exc:
        lat = int((time.monotonic() - t0) * 1000)
        steps.append(
            _format_step(
                "dns_resolution",
                "DNS Lookup",
                False,
                lat,
                f"{type(exc).__name__}: {exc}",
                "Container DNS failed; check /etc/resolv.conf or Docker daemon DNS settings.",
            )
        )

    # 3. TCP + TLS Handshake
    t0 = time.monotonic()
    try:
        ssl_ctx = ssl.create_default_context()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_ctx, server_hostname=host),
            timeout=5.0,
        )
        lat = int((time.monotonic() - t0) * 1000)
        cipher = writer.get_extra_info("cipher")
        cipher_name = cipher[0] if isinstance(cipher, tuple) and cipher else "TLS"
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        steps.append(
            _format_step(
                "tcp_tls",
                "TCP / TLS :443",
                True,
                lat,
                f"Handshake OK ({cipher_name})",
            )
        )
    except Exception as exc:
        lat = int((time.monotonic() - t0) * 1000)
        steps.append(
            _format_step(
                "tcp_tls",
                "TCP / TLS :443",
                False,
                lat,
                f"{type(exc).__name__}: {exc}",
                "Check container firewall, outbound port 443, SSL CA certificates, or IPv6 connectivity.",
            )
        )

    # 4. WebSocket OP 10 Hello Handshake
    t0 = time.monotonic()
    try:
        timeout = aiohttp.ClientTimeout(total=6.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.ws_connect(gateway_url) as ws:
                msg = await asyncio.wait_for(ws.receive(), timeout=5.0)
                lat = int((time.monotonic() - t0) * 1000)
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    op = data.get("op")
                    hb = (data.get("d") or {}).get("heartbeat_interval")
                    ws_ok = op == 10
                    steps.append(
                        _format_step(
                            "wss_handshake",
                            "WSS Hello",
                            ws_ok,
                            lat,
                            f"Received OP {op} (heartbeat={hb}ms)",
                            "" if ws_ok else "Unexpected initial gateway opcode.",
                        )
                    )
                else:
                    steps.append(
                        _format_step(
                            "wss_handshake",
                            "WSS Hello",
                            False,
                            lat,
                            f"WebSocket closed/unexpected frame ({msg.type}: {msg.data})",
                            "Check proxy/firewall WebSocket upgrade support.",
                        )
                    )
    except Exception as exc:
        lat = int((time.monotonic() - t0) * 1000)
        steps.append(
            _format_step(
                "wss_handshake",
                "WSS Hello",
                False,
                lat,
                f"{type(exc).__name__}: {exc}",
                "Container reached HTTPS or failed WebSocket upgrade to wss://gateway.discord.gg.",
            )
        )

    # 5. Client Intents & Gateway Readiness
    members_intent = (
        bot.members_intent_enabled()
        if hasattr(bot, "members_intent_enabled")
        else bool(getattr(getattr(bot, "intents", None), "members", False))
    )
    msg_content_intent = (
        bot.message_content_intent_enabled()
        if hasattr(bot, "message_content_intent_enabled")
        else bool(getattr(getattr(bot, "intents", None), "message_content", False))
    )
    bot_ready = bool(bot.is_ready())
    if runtime_state.intent_fallback_active and runtime_state.bot_error:
        rem = (
            "Portal shows Server Members Intent is ON — click Reconnect to restart the Discord client."
            if members_portal_enabled
            else "Fallback reconnect failed — click Reconnect to retry Discord Gateway startup."
        )
        steps.append(
            _format_step(
                "client_state",
                "Intents & Client",
                False,
                0,
                runtime_state.bot_error,
                rem,
            )
        )
    elif runtime_state.intent_fallback_active:
        rem = (
            "Portal shows Server Members Intent is now ON — click Reconnect to enable full member intents."
            if members_portal_enabled
            else "Enable 'Server Members Intent' in Discord Developer Portal -> Bot -> Privileged Gateway Intents, then click Reconnect."
        )
        steps.append(
            _format_step(
                "client_state",
                "Intents & Client",
                bot_ready,
                0,
                f"Fallback active (membersIntent=False, msgContentIntent={msg_content_intent}, ready={bot_ready})",
                rem,
            )
        )
    elif runtime_state.bot_error:
        rem = (
            "Portal shows Server Members Intent is ON — click Reconnect to restart the Discord client."
            if members_portal_enabled
            else "Check Privileged Gateway Intents or Bot Token in Discord Developer Portal, then click Reconnect."
        )
        steps.append(
            _format_step(
                "client_state",
                "Intents & Client",
                False,
                0,
                runtime_state.bot_error,
                rem,
            )
        )
    else:
        steps.append(
            _format_step(
                "client_state",
                "Intents & Client",
                bot_ready,
                0,
                (
                    f"phase={runtime_state.gateway_phase}, ready={bot_ready}, "
                    f"membersIntent={members_intent}, msgContentIntent={msg_content_intent}, "
                    f"closeCode={runtime_state.last_close_code}"
                ),
                "" if bot_ready else "Gateway handshake still in progress or waiting for READY.",
            )
        )

    overall_ok = all(step["ok"] for step in steps) and rest_ok
    result = {
        "overallOk": overall_ok,
        "checkedAt": time.time(),
        "gatewayUrl": gateway_url,
        "tokenSource": token_source,
        "steps": steps,
    }
    runtime_state.last_gateway_probe = result
    summary = ", ".join(f"{s['label']}={'OK' if s['ok'] else 'FAIL'}" for s in steps)
    bot_telemetry.emit(
        "DISCORD",
        f"Gateway diagnostics probe complete ({summary})",
        "INFO" if overall_ok else "WARN",
    )
    logger.info("Gateway diagnostics probe: %s", summary)
    return result
