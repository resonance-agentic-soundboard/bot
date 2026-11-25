import base64
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parents[1]
if str(MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MODULE_ROOT))

_TEST_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _TEST_TMP.name)

if importlib.util.find_spec("dotenv") is None:
    sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *args, **kwargs: False)

HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None
HAS_DISCORD = importlib.util.find_spec("discord") is not None

from bot_app.settings import (  # noqa: E402
    BotConfigStore,
    clamp_volume,
    decode_audio_data_uri,
    format_reminder_due_at,
    format_repeat_interval,
    mask_url,
)
from bot_app.sound_store import SoundStore  # noqa: E402
from bot_app.telemetry import BotTelemetryStore  # noqa: E402
from bot_app.vc_stats import SyntheticVcUser, VcReceiveStats  # noqa: E402


class TestBotSettingsHelpers(unittest.TestCase):
    def test_formatters_and_clamping(self) -> None:
        self.assertEqual(clamp_volume(-1.0), 0.0)
        self.assertEqual(clamp_volume(2.5), 1.5)
        self.assertEqual(clamp_volume("invalid", default=0.75), 0.75)

        self.assertEqual(format_repeat_interval(3600), "Hourly")
        self.assertEqual(format_repeat_interval(86400 * 2), "Every 2 days")
        self.assertEqual(format_reminder_due_at(1700000000), "<t:1700000000:f>")
        self.assertEqual(mask_url("https://discord.com/api/webhooks/123456/abcdef"), "https://disc...abcdef")

        raw = b"RIFFdemo"
        uri = "data:audio/wav;base64," + base64.b64encode(raw).decode("ascii")
        decoded, ext = decode_audio_data_uri(uri)
        self.assertEqual(decoded, raw)
        self.assertEqual(ext, "wav")

    def test_config_store_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bot_config.json"
            store = BotConfigStore(cfg_path)
            updated = store.update({"default_sfx_volume": 2.0, "vc_role_name": "VoiceCrew"})
            self.assertEqual(updated["default_sfx_volume"], 1.5)
            self.assertEqual(updated["vc_role_name"], "VoiceCrew")

            reloaded = BotConfigStore(cfg_path)
            self.assertEqual(reloaded.get("vc_role_name"), "VoiceCrew")


class TestBotSoundStore(unittest.TestCase):
    def test_save_resolve_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = SoundStore(tmp_path / "cache", tmp_path / "manifest.json")
            uri = "data:audio/mpeg;base64," + base64.b64encode(b"ID3sound").decode("ascii")
            saved_path = store.save_sound(
                sound_id="usr_test_1",
                title="Test Horn",
                category="Memes",
                tags=["Horn"],
                profiles=["Default"],
                audio_data=uri,
                volume=1.8,
            )
            self.assertIsNotNone(saved_path)
            self.assertTrue(saved_path.exists())
            self.assertEqual(store.manifest["usr_test_1"]["volume"], 1.5)
            self.assertEqual(store.resolve_cached_file("usr_test_1"), saved_path)

            self.assertTrue(store.delete_sound("usr_test_1"))
            self.assertNotIn("usr_test_1", store.manifest)
            self.assertIsNone(store.resolve_cached_file("usr_test_1"))


class TestBotVcStatsAndTelemetry(unittest.TestCase):
    def test_vc_stats_snapshot(self) -> None:
        stats = VcReceiveStats()
        stats.record_raw_udp(is_rtp=True)
        stats.record_rx(voice=True, rms=920.5, sub_vad=False)
        stats.record_tx(3840)
        snap = stats.snapshot()
        self.assertEqual(snap["vcRawUdpRxRtp"], 1)
        self.assertEqual(snap["vcRxVoicePackets"], 1)
        self.assertEqual(snap["vcTxPackets"], 1)
        self.assertEqual(snap["vcRecentPeakRms"], 920)

        synth = SyntheticVcUser(987654321)
        self.assertEqual(synth.name, "User-4321")

    def test_telemetry_ring_buffer(self) -> None:
        tel = BotTelemetryStore(max_events=3)
        tel.emit("BOT", "one", "DEBUG")
        tel.emit("VC", "two", "DEBUG")
        tel.emit("SFX", "three", "DEBUG")
        tel.emit("TTS", "four", "DEBUG")
        items = tel.recent(limit=10)
        self.assertEqual(len(items), 3)
        self.assertEqual([x["message"] for x in items], ["two", "three", "four"])


@unittest.skipUnless(HAS_FASTAPI and HAS_DISCORD, "fastapi and discord.py required to verify route parity")
class TestBotRoutes(unittest.TestCase):
    def test_expected_routes_registered(self) -> None:
        from bot_app.routes import ALL_ROUTERS

        paths = set()
        for router in ALL_ROUTERS:
            for route in router.routes:
                p = getattr(route, "path", None)
                if p:
                    paths.add(p)

        expected = {
            "/api/health",
            "/api/gateway/diagnose",
            "/api/gateway/reconnect",
            "/api/members",
            "/api/guilds/{guild_id}/leave",
            "/api/voice/channels",
            "/api/voice/join",
            "/api/voice/leave",
            "/api/role-sync/options",
            "/api/text-chat/options",
            "/api/bot/identity",
            "/api/play",
            "/api/stop",
            "/api/sounds/cache",
            "/api/soundboard/panel",
            "/api/soundboard/profile",
            "/api/soundboard/panel/refresh",
            "/api/soundboard/block",
            "/api/soundboard/block/{user_id}",
            "/api/tts/stream",
            "/api/notify",
            "/api/config",
            "/api/logs",
            "/ws/audio-in",
            "/ws/browser-audio",
            "/api/ws/browser-audio",
        }
        self.assertTrue(expected.issubset(paths), f"Missing routes: {expected - paths}")


def _ensure_discord_stub_for_role_sync():
    if HAS_DISCORD:
        import discord

        return discord

    class _FakeHTTPException(Exception):
        def __init__(self, status: int = 500, message: str = "http error") -> None:
            super().__init__(message)
            self.status = status

    class _FakeForbidden(_FakeHTTPException):
        def __init__(self) -> None:
            super().__init__(status=403, message="forbidden")

    class _FakeNotFound(_FakeHTTPException):
        def __init__(self) -> None:
            super().__init__(status=404, message="not found")

    class _FakeStageChannel:
        pass

    class _FakeRole:
        pass

    class _FakeMember:
        pass

    class _FakeGuild:
        pass

    class _FakeClient:
        pass

    class _FakeVoiceState:
        pass

    def _utils_get(iterable, **attrs):
        for elem in iterable:
            if all(getattr(elem, k, None) == v for k, v in attrs.items()):
                return elem
        return None

    fake_discord = types.SimpleNamespace(
        Client=_FakeClient,
        Guild=_FakeGuild,
        Member=_FakeMember,
        Role=_FakeRole,
        VoiceState=_FakeVoiceState,
        StageChannel=_FakeStageChannel,
        HTTPException=_FakeHTTPException,
        Forbidden=_FakeForbidden,
        NotFound=_FakeNotFound,
        utils=types.SimpleNamespace(get=_utils_get),
    )
    sys.modules["discord"] = fake_discord
    return fake_discord


class TestVoiceRoleSync(unittest.IsolatedAsyncioTestCase):
    async def test_stale_member_cache_without_members_intent(self) -> None:
        _ensure_discord_stub_for_role_sync()
        from bot_app.role_sync import VoiceRoleSyncManager
        from bot_app.settings import bot_config

        class FakeRole:
            def __init__(self, rid: int, name: str, position: int = 1) -> None:
                self.id = rid
                self.name = name
                self.position = position
                self.managed = False
                self.color = types.SimpleNamespace(value=0)

            def is_default(self) -> bool:
                return False

            def __ge__(self, other: "FakeRole") -> bool:
                return self.position >= other.position

            def __gt__(self, other: "FakeRole") -> bool:
                return self.position > other.position

            def __lt__(self, other: "FakeRole") -> bool:
                return self.position < other.position

        class FakeGuild:
            def __init__(self, gid: int, name: str, chatting_role: FakeRole, bot_role: FakeRole) -> None:
                self.id = gid
                self.name = name
                self.roles = [chatting_role, bot_role]
                self.voice_channels = []
                self.stage_channels = []
                self.me = types.SimpleNamespace(
                    guild_permissions=types.SimpleNamespace(manage_roles=True),
                    top_role=bot_role,
                )
                self._cached_members = {}
                self.server_roles = {}
                self.fetch_calls = []
                self.add_calls = []
                self.remove_calls = []

            def get_role(self, rid: int):
                for r in self.roles:
                    if r.id == rid:
                        return r
                return None

            def get_member(self, uid: int):
                return self._cached_members.get(uid)

            async def fetch_member(self, uid: int):
                self.fetch_calls.append(uid)
                cached = self._cached_members.get(uid)
                name = cached.display_name if cached else f"User-{uid}"
                role_ids = self.server_roles.get(uid, set())
                fresh_roles = [r for r in self.roles if r.id in role_ids]
                return FakeMember(uid, name, self, fresh_roles)

        class FakeMember:
            def __init__(self, uid: int, display_name: str, guild: FakeGuild, roles=None) -> None:
                self.id = uid
                self.display_name = display_name
                self.name = display_name
                self.guild = guild
                self.bot = False
                self.roles = list(roles or [])

            async def add_roles(self, role: FakeRole, reason: str = "") -> None:
                self.guild.add_calls.append((self.id, role.id, reason))
                # Discord updates server state, while cached Member.roles stays stale without GUILD_MEMBERS.
                self.guild.server_roles.setdefault(self.id, set()).add(role.id)

            async def remove_roles(self, role: FakeRole, reason: str = "") -> None:
                self.guild.remove_calls.append((self.id, role.id, reason))
                self.guild.server_roles.setdefault(self.id, set()).discard(role.id)

        class FakeChannel:
            def __init__(self, cid: int, name: str, position: int = 0) -> None:
                self.id = cid
                self.name = name
                self.position = position
                self.members = []

        class FakeVoiceState:
            def __init__(self, channel) -> None:
                self.channel = channel

        class FakeBot:
            def __init__(self, guild: FakeGuild) -> None:
                self.intents = types.SimpleNamespace(members=False)
                self.guilds = [guild]

            def is_ready(self) -> bool:
                return True

        orig_cfg = dict(bot_config.config)
        try:
            bot_config.update(
                {
                    "vc_role_sync_enabled": True,
                    "vc_role_guild_id": "",
                    "vc_role_channel_id": "",
                    "vc_role_channel_name": "Chat",
                    "vc_role_id": "",
                    "vc_role_name": "Chatting",
                }
            )
            with tempfile.TemporaryDirectory() as tmp:
                state_path = Path(tmp) / "vc_role_sync_state.json"
                mgr = VoiceRoleSyncManager(state_path)

                chatting = FakeRole(100, "Chatting", position=1)
                bot_role = FakeRole(200, "Resonance", position=5)
                guild = FakeGuild(1, "Test Guild", chatting, bot_role)
                chat_ch = FakeChannel(10, "Chat", position=0)
                gaming_ch = FakeChannel(20, "Gaming", position=1)
                guild.voice_channels = [chat_ch, gaming_ch]
                mgr.bind_bot(FakeBot(guild))

                # 1. User joins #Chat -> granted @Chatting; cache remains stale (roles=[]).
                alice = FakeMember(501, "Alice", guild, roles=[])
                guild._cached_members[alice.id] = alice
                chat_ch.members = [alice]
                await mgr.handle_voice_state_update(
                    alice, FakeVoiceState(None), FakeVoiceState(chat_ch)
                )
                self.assertIn(chatting.id, guild.server_roles[alice.id])
                self.assertEqual(alice.roles, [])

                # 2. User disconnects with stale cache -> removed directly without extra fetch_member.
                chat_ch.members = []
                await mgr.handle_voice_state_update(
                    alice, FakeVoiceState(chat_ch), FakeVoiceState(None)
                )
                self.assertNotIn(chatting.id, guild.server_roles[alice.id])
                self.assertEqual(len(guild.remove_calls), 1)
                self.assertEqual(guild.fetch_calls, [])

                # 3. User joins #Chat then switches to #Gaming -> removed directly.
                chat_ch.members = [alice]
                await mgr.handle_voice_state_update(
                    alice, FakeVoiceState(None), FakeVoiceState(chat_ch)
                )
                self.assertIn(chatting.id, guild.server_roles[alice.id])
                chat_ch.members = []
                gaming_ch.members = [alice]
                await mgr.handle_voice_state_update(
                    alice, FakeVoiceState(chat_ch), FakeVoiceState(gaming_ch)
                )
                self.assertNotIn(chatting.id, guild.server_roles[alice.id])
                self.assertEqual(len(guild.remove_calls), 2)
                self.assertEqual(guild.fetch_calls, [])

                # 4. Reconcile cleans up tracked stale-cached user AND untracked other-VC holder,
                #    while verifying untracked non-holder without calling remove_roles.
                guild.server_roles[alice.id] = {chatting.id}
                mgr._record_grant(guild.id, chatting.id, alice.id)

                bob = FakeMember(502, "Bob", guild, roles=[])
                carol = FakeMember(503, "Carol", guild, roles=[])
                guild._cached_members[bob.id] = bob
                guild._cached_members[carol.id] = carol
                guild.server_roles[bob.id] = {chatting.id}
                guild.server_roles[carol.id] = set()
                gaming_ch.members = [alice, bob, carol]

                res = await mgr.reconcile_guild(guild, reason="manual_sync")
                self.assertEqual(res["removed"], 2)
                self.assertNotIn(chatting.id, guild.server_roles[alice.id])
                self.assertNotIn(chatting.id, guild.server_roles[bob.id])
                self.assertEqual(set(guild.fetch_calls), {bob.id, carol.id})
                self.assertNotIn(carol.id, [uid for uid, _, _ in guild.remove_calls])

                # 5. Stale-positive cache on join verifies via fetch_member and re-grants.
                guild.fetch_calls.clear()
                stale_alice = FakeMember(alice.id, "Alice", guild, roles=[chatting])
                guild._cached_members[alice.id] = stale_alice
                guild.server_roles[alice.id] = set()
                chat_ch.members = [stale_alice]
                gaming_ch.members = []
                await mgr.handle_voice_state_update(
                    stale_alice, FakeVoiceState(None), FakeVoiceState(chat_ch)
                )
                self.assertEqual(guild.fetch_calls, [alice.id])
                self.assertIn(chatting.id, guild.server_roles[alice.id])

                # 6. Untracked leave checks fresh member state: skips remove if truly absent,
                #    removes if actually held on Discord.
                dave = FakeMember(504, "Dave", guild, roles=[])
                guild.server_roles[dave.id] = set()
                guild.fetch_calls.clear()
                removes_before = len(guild.remove_calls)
                await mgr.handle_voice_state_update(
                    dave, FakeVoiceState(chat_ch), FakeVoiceState(None)
                )
                self.assertEqual(guild.fetch_calls, [dave.id])
                self.assertEqual(len(guild.remove_calls), removes_before)

                guild.server_roles[dave.id] = {chatting.id}
                await mgr.handle_voice_state_update(
                    dave, FakeVoiceState(chat_ch), FakeVoiceState(None)
                )
                self.assertNotIn(chatting.id, guild.server_roles[dave.id])
                self.assertEqual(len(guild.remove_calls), removes_before + 1)
        finally:
            bot_config.config = orig_cfg
            bot_config.save()


class TestVoiceControlHelpers(unittest.IsolatedAsyncioTestCase):
    async def test_serialize_join_move_and_leave_voice_channel(self) -> None:
        fake_discord = _ensure_discord_stub_for_role_sync()
        if not hasattr(fake_discord, "VoiceChannel"):
            fake_discord.VoiceChannel = type("_FakeVoiceChannel", (), {})

        class FakeVoiceRecvClient:
            pass

        saved_modules = {
            name: sys.modules.get(name)
            for name in (
                "discord.ext",
                "discord.ext.voice_recv",
                "bot_app.audio",
                "bot_app.dave_patch",
                "bot_app.discord_client",
                "bot_app.vc_listener",
                "bot_app.vc_control",
            )
        }

        class FakeVoiceClient:
            def __init__(self, channel) -> None:
                self.channel = channel
                self.guild = channel.guild
                self._connected = True
                self._listening = False
                self.moved_to = []
                self.disconnected = False

            def is_connected(self) -> bool:
                return self._connected

            def is_listening(self) -> bool:
                return self._listening

            def stop_listening(self) -> None:
                self._listening = False

            async def move_to(self, target) -> None:
                self.moved_to.append(target.id)
                self.channel = target
                self.guild = target.guild

            async def disconnect(self, force: bool = False) -> None:
                self.disconnected = True
                self._connected = False

        class FakePerms:
            def __init__(self, view=True, connect=True, speak=True) -> None:
                self.view_channel = view
                self.connect = connect
                self.speak = speak

        class _FakeChannelMixin:
            def __init__(self, cid: int, name: str, guild, position: int = 0, perms=None) -> None:
                self._id = cid
                self._name = name
                self._guild = guild
                self._position = position
                self._category = None
                self._members = []
                self._perms = perms or FakePerms()

            @property
            def id(self) -> int:
                return self._id

            @id.setter
            def id(self, value: int) -> None:
                self._id = value

            @property
            def name(self) -> str:
                return self._name

            @name.setter
            def name(self, value: str) -> None:
                self._name = value

            @property
            def guild(self):
                return self._guild

            @guild.setter
            def guild(self, value) -> None:
                self._guild = value

            @property
            def position(self) -> int:
                return self._position

            @position.setter
            def position(self, value: int) -> None:
                self._position = value

            @property
            def category(self):
                return self._category

            @category.setter
            def category(self, value) -> None:
                self._category = value

            @property
            def members(self):
                return self._members

            @members.setter
            def members(self, value) -> None:
                self._members = value

            def permissions_for(self, _member):
                return self._perms

            async def connect(self, **_kwargs):
                vc = FakeVoiceClient(self)
                self.guild.voice_client = vc
                return vc

        class FakeVoiceChannel(_FakeChannelMixin, fake_discord.VoiceChannel):
            pass

        class FakeStageChannel(_FakeChannelMixin, fake_discord.StageChannel):
            pass

        class FakeGuild:
            def __init__(self, gid: int, name: str) -> None:
                self.id = gid
                self.name = name
                self.me = types.SimpleNamespace(id=999)
                self.voice_channels = []
                self.stage_channels = []
                self.voice_client = None

            def get_channel(self, cid: int):
                for ch in self.voice_channels + self.stage_channels:
                    if ch.id == cid:
                        return ch
                return None

        class FakeBot:
            def __init__(self, guilds) -> None:
                self.guilds = guilds
                self.active_vc = None
                self.cached_members = []

            def is_ready(self) -> bool:
                return True

            def get_connected_vc(self):
                if self.active_vc and self.active_vc.is_connected():
                    return self.active_vc
                return None

            def cache_vc_member(self, member) -> None:
                self.cached_members.append(member.id)

        guild = FakeGuild(10, "Resonance Server")
        ch_chat = FakeVoiceChannel(101, "Chat", guild, position=0)
        ch_locked = FakeVoiceChannel(102, "VIP", guild, position=1, perms=FakePerms(connect=False, speak=False))
        ch_stage = FakeStageChannel(103, "Stage", guild, position=2)
        human = types.SimpleNamespace(id=55, display_name="Casey", bot=False)
        bot_member = types.SimpleNamespace(id=999, display_name="Resonance", bot=True)
        ch_chat.members = [human, bot_member]
        guild.voice_channels = [ch_chat, ch_locked]
        guild.stage_channels = [ch_stage]

        fake_bot = FakeBot([guild])
        sent_controls = []
        stream_stops = []
        mixer_stops = []
        detached = []
        listened = []

        async def _stop_active(reason):
            stream_stops.append(reason)
            return False

        async def _pinhole(_vc, _reason):
            return None

        def _ensure_listening(vc):
            vc._listening = True
            listened.append(vc.channel.id)

        fake_ext = types.ModuleType("discord.ext")
        fake_vr = types.ModuleType("discord.ext.voice_recv")
        fake_vr.VoiceRecvClient = FakeVoiceRecvClient
        fake_ext.voice_recv = fake_vr

        fake_audio = types.ModuleType("bot_app.audio")
        fake_audio.audio_hub = types.SimpleNamespace(
            send_control=lambda event, payload: sent_controls.append((event, payload))
        )
        fake_audio.browser_stream_manager = types.SimpleNamespace(stop_active=_stop_active)
        fake_audio.mixer = types.SimpleNamespace(stop_all=lambda: mixer_stops.append(True))

        fake_dave = types.ModuleType("bot_app.dave_patch")
        fake_dave.detach_raw_udp_probe = lambda vc: detached.append(vc.channel.id)

        fake_client = types.ModuleType("bot_app.discord_client")
        fake_client.bot = fake_bot

        fake_listener = types.ModuleType("bot_app.vc_listener")
        fake_listener.ensure_listening = _ensure_listening
        fake_listener.send_udp_pinhole_burst = _pinhole

        try:
            sys.modules["discord.ext"] = fake_ext
            sys.modules["discord.ext.voice_recv"] = fake_vr
            sys.modules["bot_app.audio"] = fake_audio
            sys.modules["bot_app.dave_patch"] = fake_dave
            sys.modules["bot_app.discord_client"] = fake_client
            sys.modules["bot_app.vc_listener"] = fake_listener
            sys.modules.pop("bot_app.vc_control", None)

            import bot_app.vc_control as vc_control

            # 1. Serialize voice channels includes human counts and permission flags.
            snap = vc_control.serialize_voice_channels()
            self.assertTrue(snap["botReady"])
            self.assertFalse(snap["vcConnected"])
            self.assertEqual([c["id"] for c in snap["channels"]], ["101", "102", "103"])
            self.assertEqual(snap["channels"][0]["humanCount"], 1)
            self.assertTrue(snap["channels"][0]["canJoin"])
            self.assertFalse(snap["channels"][1]["canJoin"])
            self.assertEqual(snap["channels"][1]["missingPermissions"], ["Connect", "Speak"])
            self.assertEqual(snap["channels"][2]["type"], "stage")

            # 2. Joining a channel lacking permissions raises VcControlError(403).
            with self.assertRaises(vc_control.VcControlError) as ctx_perm:
                await vc_control.join_voice_channel(ch_locked, actor="UI")
            self.assertEqual(ctx_perm.exception.status_code, 403)

            # 3. Joining #Chat connects, starts listening, and notifies current human member.
            join_res = await vc_control.join_voice_channel(ch_chat, actor="UI", notify_members=True)
            self.assertEqual(join_res["status"], "joined")
            self.assertEqual(join_res["channelId"], "101")
            self.assertIsNotNone(fake_bot.get_connected_vc())
            self.assertEqual(listened, [101])
            self.assertEqual(len(sent_controls), 1)
            self.assertEqual(sent_controls[0][0], "event.vc_member_join")
            self.assertEqual(sent_controls[0][1]["userId"], "55")
            self.assertFalse(sent_controls[0][1]["fromJoinEvent"])

            # 4. Joining #Stage while already in #Chat moves seamlessly.
            move_res = await vc_control.join_voice_channel(ch_stage, actor="UI", notify_members=True)
            self.assertEqual(move_res["status"], "moved")
            self.assertTrue(move_res["moved"])
            self.assertEqual(move_res["previousChannelName"], "Chat")
            self.assertEqual(move_res["channelId"], "103")

            # 5. Leaving disconnects, stops stream/mixer, detaches probe, and clears active_vc.
            leave_res = await vc_control.leave_voice_channel(actor="UI", reason="vc_leave_ui")
            self.assertEqual(leave_res["status"], "left")
            self.assertEqual(leave_res["channelId"], "103")
            self.assertIsNone(fake_bot.get_connected_vc())
            self.assertEqual(stream_stops, ["vc_leave_ui"])
            self.assertEqual(len(mixer_stops), 1)
            self.assertEqual(detached, [103])

            # 6. Leaving when idle raises VcControlError(409).
            with self.assertRaises(vc_control.VcControlError) as ctx_idle:
                await vc_control.leave_voice_channel(actor="UI")
            self.assertEqual(ctx_idle.exception.status_code, 409)
        finally:
            for name, orig in saved_modules.items():
                if orig is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = orig


@unittest.skipUnless(HAS_DISCORD, "discord.py required to test ResonanceBot member collection")
class TestBotMemberLookup(unittest.TestCase):
    def test_collect_known_members_dedupes_and_excludes_bots(self) -> None:
        from bot_app.discord_client import ResonanceBot

        guild = types.SimpleNamespace(id=10, name="Main", members=[])
        vc_user = types.SimpleNamespace(
            id=1, display_name="c453y", name="c453y99", global_name="Casey", nick="c453y", bot=False, guild=guild
        )
        guild_user = types.SimpleNamespace(
            id=2, display_name="Alex", name="alex", global_name="Alex M", nick="", bot=False, guild=guild
        )
        bot_user = types.SimpleNamespace(
            id=99, display_name="Resonance", name="Resonance", global_name="", nick="", bot=True, guild=guild
        )
        guild.members = [vc_user, guild_user, bot_user]

        vc_channel = types.SimpleNamespace(id=50, name="Chat", members=[vc_user, bot_user])
        fake_vc = types.SimpleNamespace(channel=vc_channel, guild=guild)

        dummy = types.SimpleNamespace(
            guilds=[guild],
            _vc_user_cache={3: types.SimpleNamespace(id=3, display_name="CachedSam", name="sam", global_name="", nick="", bot=False, guild=guild)},
            get_connected_vc=lambda: fake_vc,
        )
        members = ResonanceBot.collect_known_members(dummy)
        ids = [m["userId"] for m in members]
        self.assertEqual(ids, ["1", "2", "3"])
        self.assertTrue(members[0]["inSameVc"])
        self.assertEqual(members[0]["sourcePriority"], "vc_live")
        self.assertFalse(members[1]["inSameVc"])
        self.assertEqual(members[1]["sourcePriority"], "guild_member")


class TestBotObserverWebhook(unittest.IsolatedAsyncioTestCase):
    async def test_handle_transcript_formats_observer_change_on_and_off(self) -> None:
        from unittest.mock import AsyncMock, patch

        saved_modules = {
            name: sys.modules.get(name)
            for name in ("httpx", "bot_app.discord_client", "bot_app.identity", "bot_app.webhooks")
        }
        if importlib.util.find_spec("httpx") is None:
            sys.modules["httpx"] = types.SimpleNamespace(AsyncClient=object)
        if not HAS_DISCORD:
            fake_dc = types.ModuleType("bot_app.discord_client")
            fake_dc.bot = types.SimpleNamespace(get_connected_vc=lambda: None)
            sys.modules["bot_app.discord_client"] = fake_dc

            fake_id = types.ModuleType("bot_app.identity")
            fake_id.bot_identity = types.SimpleNamespace(
                get_transcript_webhook_identity=lambda: ("Resonance", "https://example.com/av.png")
            )
            fake_id.safe_username = lambda name: str(name or "User")[:80]
            sys.modules["bot_app.identity"] = fake_id
            sys.modules.pop("bot_app.webhooks", None)

        try:
            import bot_app.webhooks as webhooks

            posted = []

            async def _fake_post(url, payload):
                posted.append((url, payload))
                return True

            with (
                patch.object(webhooks, "post_discord_webhook_payload", new=AsyncMock(side_effect=_fake_post)),
                patch.object(
                    webhooks.bot_identity,
                    "get_transcript_webhook_identity",
                    return_value=("Resonance", "https://example.com/av.png"),
                ),
                patch.object(
                    webhooks.bot_config,
                    "get",
                    side_effect=lambda k, d=None: "https://discord.com/api/webhooks/1/abc" if k == "discord_webhook_url" else d,
                ),
            ):
                await webhooks.handle_transcript({"type": "observer_change", "enabled": True, "actor": "Casey"})
                await webhooks.handle_transcript({"type": "observer_change", "enabled": False, "actor": "Web UI"})
                await webhooks.handle_transcript({"type": "observer_change", "enabled": True})

            self.assertEqual(len(posted), 3)
            self.assertTrue(posted[0][1]["content"].startswith("-# 🎧 **Observer Mode ON**"))
            self.assertIn("(by Casey)", posted[0][1]["content"])
            self.assertEqual(posted[0][1]["username"], "Resonance")
            self.assertEqual(posted[0][1]["allowed_mentions"], {"parse": []})

            self.assertTrue(posted[1][1]["content"].startswith("-# 🔕 **Observer Mode OFF**"))
            self.assertIn("(by Web UI)", posted[1][1]["content"])

            self.assertTrue(posted[2][1]["content"].startswith("-# 🎧 **Observer Mode ON**"))
            self.assertNotIn("(by ", posted[2][1]["content"])
        finally:
            for name, orig in saved_modules.items():
                if orig is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = orig


class TestInviteAndGuildIdSystem(unittest.TestCase):
    def test_required_permission_bitmask_includes_send_embed_and_role_sync(self) -> None:
        from bot_app.settings import (
            DEFAULT_INVITE_PERMISSIONS,
            DEFAULT_INVITE_PERMISSIONS_INT,
            REQUIRED_GUILD_PERMISSIONS,
        )

        # 1024 (view_channel) + 2048 (send_messages) + 16384 (embed_links) + 1048576 (connect)
        # + 2097152 (speak) + 33554432 (use_voice_activation) + 67108864 (change_nickname)
        # + 268435456 (manage_roles) = 372263936
        self.assertEqual(DEFAULT_INVITE_PERMISSIONS_INT, 372263936)
        self.assertEqual(DEFAULT_INVITE_PERMISSIONS, "372263936")
        attrs = {attr for attr, _, _ in REQUIRED_GUILD_PERMISSIONS}
        self.assertEqual(
            attrs,
            {
                "view_channel",
                "send_messages",
                "embed_links",
                "connect",
                "speak",
                "use_voice_activation",
                "change_nickname",
                "manage_roles",
            },
        )

    def test_build_discord_invite_url_auto_and_install_link_enrichment(self) -> None:
        from urllib.parse import parse_qs, urlparse
        from bot_app.settings import build_discord_invite_url

        # 1. Auto-generated from bot application ID + target guild_id
        url, source = build_discord_invite_url(
            configured_url="",
            env_url="",
            client_id="123456789012345678",
            guild_id="987654321098765432",
        )
        self.assertEqual(source, "auto")
        q = parse_qs(urlparse(url).query)
        self.assertEqual(q["client_id"], ["123456789012345678"])
        self.assertEqual(q["permissions"], ["372263936"])
        self.assertEqual(q["integration_type"], ["0"])
        self.assertEqual(q["scope"], ["bot applications.commands"])
        self.assertEqual(q["guild_id"], ["987654321098765432"])
        self.assertNotIn("disable_guild_select", q)

        # 2. Shared Discord Install Link (minimal portal link) enriched with permissions, scopes, and guild_id
        portal_url = "https://discord.com/oauth2/authorize?client_id=555555555555555555&disable_guild_select=true"
        url2, source2 = build_discord_invite_url(
            configured_url=portal_url,
            env_url="",
            client_id=None,
            guild_id="111111111111111111",
        )
        self.assertEqual(source2, "ui_override")
        q2 = parse_qs(urlparse(url2).query)
        self.assertEqual(q2["client_id"], ["555555555555555555"])
        self.assertEqual(q2["permissions"], ["372263936"])
        self.assertEqual(q2["scope"], ["bot applications.commands"])
        self.assertEqual(q2["guild_id"], ["111111111111111111"])
        self.assertNotIn("disable_guild_select", q2)

        # 3. Existing permissions integer gets bitwise-merged so required bits are never dropped
        partial_oauth = "https://discord.com/oauth2/authorize?client_id=555&permissions=1024&scope=bot"
        url3, source3 = build_discord_invite_url(
            configured_url="",
            env_url=partial_oauth,
            client_id=None,
            guild_id=None,
        )
        self.assertEqual(source3, "env")
        q3 = parse_qs(urlparse(url3).query)
        self.assertEqual(int(q3["permissions"][0]), 372263936)
        self.assertEqual(q3["scope"], ["bot applications.commands"])
        self.assertNotIn("guild_id", q3)

        # 4. Non-OAuth custom invite URL passes through untouched
        custom_url, custom_src = build_discord_invite_url(
            configured_url="https://example.com/invite-resonance",
            env_url="",
            client_id="123",
            guild_id="999",
        )
        self.assertEqual(custom_url, "https://example.com/invite-resonance")
        self.assertEqual(custom_src, "ui_override")

    def test_effective_guild_id_precedence(self) -> None:
        from unittest.mock import patch
        import bot_app.settings as settings

        orig_cfg = dict(settings.bot_config.config)
        orig_auto = settings.runtime_state.auto_detected_guild_id
        try:
            settings.bot_config.config["discord_guild_id"] = ""
            settings.runtime_state.auto_detected_guild_id = None
            with patch.object(settings, "DISCORD_GUILD_ID", ""):
                self.assertEqual(settings.get_effective_guild_id(), (None, "none"))

                settings.runtime_state.auto_detected_guild_id = "400000000000000004"
                self.assertEqual(
                    settings.get_effective_guild_id(),
                    ("400000000000000004", "auto_detected"),
                )

            with patch.object(settings, "DISCORD_GUILD_ID", "300000000000000003"):
                self.assertEqual(
                    settings.get_effective_guild_id(),
                    ("300000000000000003", "env"),
                )

                settings.bot_config.config["discord_guild_id"] = "200000000000000002"
                self.assertEqual(
                    settings.get_effective_guild_id(),
                    ("200000000000000002", "ui_override"),
                )
                self.assertEqual(
                    settings.get_effective_guild_id("100000000000000001"),
                    ("100000000000000001", "explicit"),
                )
        finally:
            settings.bot_config.config = orig_cfg
            settings.runtime_state.auto_detected_guild_id = orig_auto

    @unittest.skipUnless(HAS_DISCORD, "discord.py required for guild permission inspection")
    def test_inspect_guild_permissions(self) -> None:
        from bot_app.discord_client import inspect_guild_permissions

        partial_perms = types.SimpleNamespace(
            administrator=False,
            view_channel=True,
            send_messages=False,
            embed_links=False,
            connect=True,
            speak=True,
            use_voice_activation=True,
            change_nickname=True,
            manage_roles=False,
        )
        guild_partial = types.SimpleNamespace(me=types.SimpleNamespace(guild_permissions=partial_perms))
        missing, ok = inspect_guild_permissions(guild_partial)
        self.assertFalse(ok)
        self.assertEqual(missing, ["Send Messages", "Embed Links", "Manage Roles"])

        admin_perms = types.SimpleNamespace(administrator=True, send_messages=False)
        guild_admin = types.SimpleNamespace(me=types.SimpleNamespace(guild_permissions=admin_perms))
        missing_admin, ok_admin = inspect_guild_permissions(guild_admin)
        self.assertTrue(ok_admin)
        self.assertEqual(missing_admin, [])


class TestBotDiscordTokenPrecedence(unittest.TestCase):
    def test_mask_secret_and_token_source_precedence(self) -> None:
        from unittest.mock import patch
        import bot_app.settings as settings
        from bot_app.settings import mask_secret

        self.assertEqual(mask_secret(""), "")
        self.assertEqual(mask_secret("shorttok"), "********")
        self.assertEqual(mask_secret("MTIzNDU2Nzg5MDEyMzQ1Njc4.abcdef"), "MTIzND...cdef")

        orig_cfg = dict(settings.bot_config.config)
        try:
            settings.bot_config.config["discord_token"] = ""
            with patch.object(settings, "DISCORD_TOKEN", ""):
                self.assertEqual(settings.get_discord_token(), ("", "none"))

            settings.bot_config.config["discord_token"] = "ui_saved_token_12345"
            with patch.object(settings, "DISCORD_TOKEN", ""):
                self.assertEqual(settings.get_discord_token(), ("ui_saved_token_12345", "ui"))

            with patch.object(settings, "DISCORD_TOKEN", "env_token_override_999"):
                self.assertEqual(settings.get_discord_token(), ("env_token_override_999", "env"))
        finally:
            settings.bot_config.config = orig_cfg
            settings.bot_config.save()


class TestGatewayDiagnosticsAndFallback(unittest.IsolatedAsyncioTestCase):
    def test_telemetry_bridge_captures_gateway_info_and_redacts_secrets(self) -> None:
        import logging
        from unittest.mock import patch
        import bot_app.telemetry as tel_mod

        orig_cfg = dict(tel_mod.bot_config.config)
        orig_close = tel_mod.runtime_state.last_close_code
        orig_reason = tel_mod.runtime_state.last_close_reason
        try:
            tel_mod.bot_config.config["discord_token"] = "secret_tok_987654321"
            with patch.object(tel_mod, "DISCORD_TOKEN", "env_secret_123456789"):
                self.assertEqual(
                    tel_mod.sanitize_log_text("token=secret_tok_987654321 env=env_secret_123456789"),
                    "token=[REDACTED] env=[REDACTED]",
                )

            handler = tel_mod.DiscordVoiceTelemetryHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            emitted = []
            with patch.object(tel_mod.bot_telemetry, "emit", side_effect=lambda c, m, l="INFO": emitted.append((c, m, l))):
                rec_info = logging.LogRecord(
                    name="discord.client",
                    level=logging.INFO,
                    pathname=__file__,
                    lineno=10,
                    msg="Shard ID None has closed with code 4014",
                    args=(),
                    exc_info=None,
                )
                handler.emit(rec_info)

            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][0], "DISCORD")
            self.assertEqual(emitted[0][2], "INFO")
            self.assertEqual(tel_mod.runtime_state.last_close_code, 4014)
        finally:
            tel_mod.bot_config.config = orig_cfg
            tel_mod.runtime_state.last_close_code = orig_close
            tel_mod.runtime_state.last_close_reason = orig_reason

    async def test_startup_and_privileged_intents_fallback_with_missing_sentinel(self) -> None:
        import asyncio
        from unittest.mock import patch

        class _MissingSentinel:
            def __repr__(self) -> str:
                return "..."

        class _LoopSentinel:
            def __getattr__(self, attr: str):
                raise AttributeError("loop cannot be accessed before setup_hook")

        missing = discord_missing = _MissingSentinel()
        loop_sentinel = _LoopSentinel()

        class _FakePrivIntentsError(Exception):
            def __init__(self, shard_id=None) -> None:
                super().__init__(f"Privileged intents required for shard {shard_id}")
                self.shard_id = shard_id

        class _FakeLoginFailure(Exception):
            pass

        if HAS_DISCORD and HAS_FASTAPI:
            import discord
            import bot as bot_mod

            missing = discord.utils.MISSING
            priv_err_cls = discord.errors.PrivilegedIntentsRequired
            saved_modules = None
        else:
            priv_err_cls = _FakePrivIntentsError
            fake_discord = types.ModuleType("discord")
            fake_discord.utils = types.SimpleNamespace(MISSING=discord_missing)
            fake_discord.errors = types.SimpleNamespace(
                PrivilegedIntentsRequired=_FakePrivIntentsError,
                LoginFailure=_FakeLoginFailure,
            )

            fake_uvicorn = types.ModuleType("uvicorn")
            fake_uvicorn.run = lambda *a, **kw: None

            class _FakeFastAPI:
                def __init__(self, **_kw) -> None:
                    pass

                def add_middleware(self, *_a, **_kw) -> None:
                    pass

                def include_router(self, *_a, **_kw) -> None:
                    pass

                def mount(self, *_a, **_kw) -> None:
                    pass

            fake_fastapi = types.ModuleType("fastapi")
            fake_fastapi.FastAPI = _FakeFastAPI
            fake_mw = types.ModuleType("fastapi.middleware")
            fake_cors = types.ModuleType("fastapi.middleware.cors")
            fake_cors.CORSMiddleware = object
            fake_static = types.ModuleType("fastapi.staticfiles")
            fake_static.StaticFiles = lambda *_a, **_kw: None

            fake_audio = types.ModuleType("bot_app.audio")
            fake_audio.mixer = types.SimpleNamespace(stop_all=lambda: None)
            fake_audio.store = types.SimpleNamespace(manifest={})

            fake_cmds = types.ModuleType("bot_app.commands")
            fake_cmds.register_commands = lambda _b: None

            fake_dave = types.ModuleType("bot_app.dave_patch")
            fake_dave.detach_raw_udp_probe = lambda _vc: None

            fake_routes = types.ModuleType("bot_app.routes")
            fake_routes.ALL_ROUTERS = []

            fake_listener = types.ModuleType("bot_app.vc_listener")
            fake_listener.reattach_listening_if_lost = lambda _vc, _r: None
            fake_listener.send_udp_pinhole_once = lambda _vc: None

            fake_client_mod = types.ModuleType("bot_app.discord_client")
            fake_client_mod.bot = types.SimpleNamespace(get_connected_vc=lambda: None)

            mod_overrides = {
                "discord": fake_discord,
                "uvicorn": fake_uvicorn,
                "fastapi": fake_fastapi,
                "fastapi.middleware": fake_mw,
                "fastapi.middleware.cors": fake_cors,
                "fastapi.staticfiles": fake_static,
                "bot_app.audio": fake_audio,
                "bot_app.commands": fake_cmds,
                "bot_app.dave_patch": fake_dave,
                "bot_app.routes": fake_routes,
                "bot_app.vc_listener": fake_listener,
                "bot_app.discord_client": fake_client_mod,
            }
            saved_modules = {k: sys.modules.get(k) for k in mod_overrides}
            sys.modules.update(mod_overrides)
            sys.modules.pop("bot", None)
            import bot as bot_mod

        class RealisticFakeBot:
            def __init__(self) -> None:
                self.loop = loop_sentinel
                self._ready = missing
                self._closing_task = None
                self.http = types.SimpleNamespace(
                    loop=loop_sentinel,
                    connector=None,
                    _HTTPClient__session=missing,
                    cleared=0,
                    closed=0,
                )
                self._connection = types.SimpleNamespace(
                    _intents=types.SimpleNamespace(members=True),
                    loop=loop_sentinel,
                    cleared=0,
                    closed=0,
                )
                self.close_calls = 0
                self.clear_calls = 0
                self.setup_hook_calls = 0
                self.starts = []

            def is_closed(self) -> bool:
                return self._closing_task is not None

            def members_intent_enabled(self) -> bool:
                return bool(self._connection._intents.members)

            def set_members_intent(self, enabled: bool) -> bool:
                self._connection._intents.members = bool(enabled)
                return True

            async def _async_setup_hook(self) -> None:
                loop = asyncio.get_running_loop()
                self.loop = loop
                self.http.loop = loop
                self._connection.loop = loop
                self._ready = asyncio.Event()
                self.setup_hook_calls += 1

            async def close(self) -> None:
                self.close_calls += 1
                self._closing_task = True
                self._connection.closed += 1
                self.http.closed += 1
                if self.http.connector is not None:
                    self.http.connector.closed = True
                if self.http._HTTPClient__session is not missing:
                    self.http._HTTPClient__session.closed = True
                if self._ready is not missing:
                    self._ready.clear()
                # Replicate discord.py Client.close(): sets loop = MISSING!
                self.loop = missing

            def clear(self) -> None:
                self.clear_calls += 1
                self._closing_task = None
                # Replicate discord.py Client.clear(): crashes if _ready is MISSING!
                self._ready.clear()
                self._connection.cleared += 1
                self.http.cleared += 1

            async def start(self, token: str) -> None:
                # Replicate discord.py Client.login(): ONLY runs _async_setup_hook if loop is _loop!
                if self.loop is loop_sentinel:
                    await self._async_setup_hook()
                # Replicate HTTPClient.static_login(): only creates connector when None!
                if self.http.connector is None:
                    self.http.connector = types.SimpleNamespace(closed=False)
                if getattr(self.http.connector, "closed", False):
                    raise RuntimeError("Session is closed")
                self.http._HTTPClient__session = types.SimpleNamespace(closed=False)
                self.starts.append((token, self.members_intent_enabled()))
                if self.members_intent_enabled():
                    # Replicate Client.connect() calling self.dispatch('disconnect') -> self.loop.create_task(...)
                    t = self.loop.create_task(asyncio.sleep(0))
                    await t
                    raise priv_err_cls(shard_id=None)

        orig_started = bot_mod._bot_ever_started
        orig_task = bot_mod._bot_task
        try:
            # 1. Fresh startup via ensure_discord_client_running MUST NOT call close()/clear(),
            #    and fallback restart clears stale closed http.connector before re-starting.
            fresh_bot = RealisticFakeBot()
            bot_mod._bot_ever_started = False
            bot_mod._bot_task = None
            with (
                patch.object(bot_mod, "bot", fresh_bot),
                patch.object(bot_mod, "get_discord_token", return_value=("tok_demo_12345", "env")),
            ):
                ok = await bot_mod.ensure_discord_client_running()
                self.assertTrue(ok)
                self.assertIsNotNone(bot_mod._bot_task)
                await bot_mod._bot_task

            self.assertEqual(fresh_bot.starts, [("tok_demo_12345", True), ("tok_demo_12345", False)])
            # Only 1 close+clear happened (during PrivilegedIntentsRequired fallback, NOT before initial start)
            self.assertEqual(fresh_bot.close_calls, 1)
            self.assertEqual(fresh_bot.clear_calls, 1)
            self.assertEqual(fresh_bot.setup_hook_calls, 2)
            self.assertEqual(fresh_bot._connection.cleared, 1)
            self.assertEqual(fresh_bot.http.cleared, 1)
            self.assertIsNotNone(fresh_bot.http.connector)
            self.assertFalse(fresh_bot.http.connector.closed)
            self.assertFalse(fresh_bot.members_intent_enabled())
            self.assertTrue(bot_mod.runtime_state.intent_fallback_active)
            self.assertIsNone(bot_mod.runtime_state.bot_error)
            self.assertIn("Server Members Intent", bot_mod.runtime_state.bot_warning or "")

            # 2. Resetting a client closed early (while _ready is still MISSING) must still clear & re-bind loop.
            early_closed_bot = RealisticFakeBot()
            await early_closed_bot.close()
            self.assertIs(early_closed_bot._ready, missing)
            self.assertIs(early_closed_bot.loop, missing)
            await bot_mod._reset_discord_client_for_restart(early_closed_bot, members_intent=True)
            self.assertEqual(early_closed_bot.clear_calls, 1)
            self.assertEqual(early_closed_bot._connection.cleared, 1)
            self.assertEqual(early_closed_bot.http.cleared, 1)
            self.assertIsNone(early_closed_bot.http.connector)
            self.assertIsNot(early_closed_bot.loop, missing)
            self.assertTrue(hasattr(early_closed_bot.loop, "create_task"))
        finally:
            bot_mod._bot_ever_started = orig_started
            bot_mod._bot_task = orig_task
            if saved_modules is not None:
                sys.modules.pop("bot", None)
                for k, orig in saved_modules.items():
                    if orig is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = orig

    async def test_gateway_diagnostics_inspects_portal_application_flags(self) -> None:
        from unittest.mock import patch
        import socket

        saved_modules = {name: sys.modules.get(name) for name in ("aiohttp", "httpx", "bot_app.gateway_diag")}
        if importlib.util.find_spec("aiohttp") is None:
            class _FakeClientTimeout:
                def __init__(self, **_kw) -> None:
                    pass

            class _FakeWs:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_a):
                    return False

                async def receive(self):
                    return types.SimpleNamespace(type=1, data='{"op": 10, "d": {"heartbeat_interval": 41250}}')

            class _FakeAiohttpSession:
                def __init__(self, **_kw) -> None:
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_a):
                    return False

                def ws_connect(self, _url):
                    return _FakeWs()

            sys.modules["aiohttp"] = types.SimpleNamespace(
                ClientTimeout=_FakeClientTimeout,
                ClientSession=_FakeAiohttpSession,
                WSMsgType=types.SimpleNamespace(TEXT=1),
            )
        if importlib.util.find_spec("httpx") is None:
            sys.modules["httpx"] = types.SimpleNamespace(AsyncClient=object)
        sys.modules.pop("bot_app.gateway_diag", None)

        try:
            import bot_app.gateway_diag as gd

            class _FakeResp:
                def __init__(self, status_code: int, body: dict) -> None:
                    self.status_code = status_code
                    self._body = body
                    self.text = ""

                def json(self):
                    return self._body

            flags_to_return = {"value": 0}

            class _FakeHttpxClient:
                def __init__(self, **_kw) -> None:
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_a):
                    return False

                async def get(self, url: str, **_kw):
                    if url.endswith("/gateway/bot"):
                        return _FakeResp(
                            200,
                            {
                                "url": "wss://gateway.discord.gg",
                                "shards": 1,
                                "session_start_limit": {"remaining": 999, "total": 1000},
                            },
                        )
                    return _FakeResp(
                        200,
                        {"id": "123456789012345678", "name": "Resonance", "flags": flags_to_return["value"]},
                    )

            class _FakeWriter:
                def get_extra_info(self, key: str):
                    return ("TLS_AES_256_GCM_SHA384",) if key == "cipher" else None

                def close(self) -> None:
                    pass

                async def wait_closed(self) -> None:
                    pass

            async def _fake_open_conn(*_a, **_kw):
                return object(), _FakeWriter()

            fake_bot = types.SimpleNamespace(is_ready=lambda: False, members_intent_enabled=lambda: True)
            orig_probe = gd.runtime_state.last_gateway_probe
            orig_err = gd.runtime_state.bot_error
            try:
                gd.runtime_state.bot_error = "RuntimeError: Session is closed"
                with (
                    patch.object(gd, "get_discord_token", return_value=("tok_demo_12345", "env")),
                    patch.object(gd.httpx, "AsyncClient", _FakeHttpxClient),
                    patch.object(gd.asyncio, "open_connection", _fake_open_conn),
                    patch.object(
                        gd.asyncio.AbstractEventLoop,
                        "getaddrinfo",
                        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("162.159.135.232", 443))],
                    ),
                ):
                    if hasattr(gd.aiohttp, "ClientSession"):
                        with patch.object(gd.aiohttp, "ClientSession", sys.modules["aiohttp"].ClientSession):
                            flags_to_return["value"] = 0
                            res_off = await gd.run_gateway_diagnostics(fake_bot)
                            flags_to_return["value"] = 1 << 15
                            res_on = await gd.run_gateway_diagnostics(fake_bot)
                    else:
                        flags_to_return["value"] = 0
                        res_off = await gd.run_gateway_diagnostics(fake_bot)
                        flags_to_return["value"] = 1 << 15
                        res_on = await gd.run_gateway_diagnostics(fake_bot)

                step_off = next(s for s in res_off["steps"] if s["key"] == "app_intents")
                self.assertFalse(step_off["ok"])
                self.assertIn("Members=OFF", step_off["detail"])

                step_on = next(s for s in res_on["steps"] if s["key"] == "app_intents")
                self.assertTrue(step_on["ok"])
                self.assertIn("Members=ON", step_on["detail"])
                client_on = next(s for s in res_on["steps"] if s["key"] == "client_state")
                self.assertIn("click Reconnect", client_on["remediation"])
            finally:
                gd.runtime_state.last_gateway_probe = orig_probe
                gd.runtime_state.bot_error = orig_err
        finally:
            sys.modules.pop("bot_app.gateway_diag", None)
            for name, orig in saved_modules.items():
                if orig is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = orig


class TestMessageRemindersHelpers(unittest.IsolatedAsyncioTestCase):
    def test_excerpt_mentions_and_payload_builders(self) -> None:
        from bot_app.reminders_ui import (
            build_confirmation_reply_text,
            build_due_reply_payload,
            build_mention_summary,
            extract_message_excerpt,
        )

        msg_text = types.SimpleNamespace(content="let's play   Helldivers   sometime!", attachments=[], embeds=[], stickers=[])
        self.assertEqual(extract_message_excerpt(msg_text), "let's play Helldivers sometime!")

        msg_att = types.SimpleNamespace(
            content="",
            attachments=[types.SimpleNamespace(filename="squad.png")],
            embeds=[],
            stickers=[],
        )
        self.assertEqual(extract_message_excerpt(msg_att), "[Attachment: squad.png]")

        pings, allowed = build_mention_summary(
            {"roleIds": ["9001"], "userIds": ["1001"], "mentionHere": True},
            fallback_user_id="2002",
            fallback_user_name="Casey",
            delivery_mode="channel_reply",
        )
        self.assertEqual(pings, "<@&9001> <@1001> @here")
        self.assertEqual(allowed, {"users": ["1001"], "roles": ["9001"], "everyone": True})

        dm_pings, dm_allowed = build_mention_summary(
            {"roleIds": ["9001"], "userIds": ["1001"], "mentionHere": True},
            fallback_user_id="2002",
            fallback_user_name="Casey",
            delivery_mode="dm_private",
        )
        self.assertEqual(dm_pings, "<@2002>")
        self.assertEqual(dm_allowed, {"users": ["2002"], "roles": [], "everyone": False})

        conf = build_confirmation_reply_text(
            reminder_id=42,
            due_at_utc=1800000000,
            task="Squad up",
            invoker_id="2002",
            invoker_name="Casey",
            mention_targets={"roleIds": ["9001"], "userIds": [], "mentionHere": False},
        )
        self.assertIn("<t:1800000000:F>", conf)
        self.assertIn("<@&9001>", conf)

        due_payload = build_due_reply_payload(
            {
                "id": 42,
                "task": "Squad up",
                "userId": "2002",
                "userName": "Casey",
                "deliveryMode": "channel_reply",
                "vcSpokenLive": True,
                "dueAtUtc": 1800000000,
                "mentionTargets": {"roleIds": ["9001"], "userIds": [], "mentionHere": False},
                "messageAuthorName": "Alex",
                "messageExcerpt": "let's play this game sometime",
                "messageUrl": "https://discord.com/channels/1/2/3",
            }
        )
        self.assertIn("<@&9001>", due_payload["content"])
        self.assertIn("Squad up", due_payload["content"])
        self.assertIn("Jump to message", due_payload["embed"]["fields"][-1]["value"])
        self.assertIn("spoken aloud in voice channel", due_payload["embed"]["footer"]["text"])

    def test_ephemeral_confirmation_setting_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bot_config.json"
            cfg_store = BotConfigStore(cfg_path)
            self.assertFalse(bool(cfg_store.get("reminder_confirm_ephemeral", False)))
            cfg_store.update({"reminder_confirm_ephemeral": True})
            reloaded = BotConfigStore(cfg_path)
            self.assertTrue(bool(reloaded.get("reminder_confirm_ephemeral")))

    async def test_handle_reminder_due_delivers_channel_reply_and_private_dm(self) -> None:
        saved_modules = {
            name: sys.modules.get(name)
            for name in ("discord", "httpx", "bot_app.discord_client", "bot_app.identity", "bot_app.webhooks", "bot_app.reminders_ui")
        }
        if importlib.util.find_spec("httpx") is None:
            sys.modules["httpx"] = types.SimpleNamespace(AsyncClient=object)

        sent_channel_msgs = []
        sent_dm_msgs = []

        class _FakeEmbed:
            def __init__(self, payload: dict) -> None:
                self.payload = payload

            @classmethod
            def from_dict(cls, data: dict):
                return cls(data)

        class _FakeAllowedMentions:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs

            @classmethod
            def none(cls):
                return cls(none=True)

        class _FakeMessageReference:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs

        class _FakeObject:
            def __init__(self, id: int) -> None:
                self.id = id

        class _FakeHTTPException(Exception):
            pass

        class _FakeChannel:
            async def send(self, **kwargs):
                sent_channel_msgs.append(kwargs)

        class _FakeUser:
            async def send(self, **kwargs):
                sent_dm_msgs.append(kwargs)

        fake_discord = types.ModuleType("discord")
        fake_discord.Embed = _FakeEmbed
        fake_discord.AllowedMentions = _FakeAllowedMentions
        fake_discord.MessageReference = _FakeMessageReference
        fake_discord.Object = _FakeObject
        fake_discord.HTTPException = _FakeHTTPException

        fake_channel = _FakeChannel()
        fake_user = _FakeUser()
        fake_dc = types.ModuleType("bot_app.discord_client")
        fake_dc.bot = types.SimpleNamespace(
            get_channel=lambda cid: fake_channel if cid == 222 else None,
            get_user=lambda uid: fake_user if uid == 111 else None,
            get_connected_vc=lambda: None,
        )
        fake_id = types.ModuleType("bot_app.identity")
        fake_id.bot_identity = types.SimpleNamespace(
            get_transcript_webhook_identity=lambda: ("Resonance", ""),
            get_reminder_webhook_identity=lambda: ("Resonance", ""),
        )
        fake_id.safe_username = lambda name: str(name or "User")[:80]

        sys.modules["discord"] = fake_discord
        sys.modules["bot_app.discord_client"] = fake_dc
        sys.modules["bot_app.identity"] = fake_id
        sys.modules.pop("bot_app.reminders_ui", None)
        sys.modules.pop("bot_app.webhooks", None)

        try:
            import bot_app.webhooks as webhooks

            await webhooks.handle_reminder_due(
                {
                    "id": 7,
                    "task": "Revisit game night",
                    "userId": "111",
                    "userName": "Casey",
                    "deliveryMode": "channel_reply",
                    "sourceChannelId": "222",
                    "sourceMessageId": "333",
                    "messageUrl": "https://discord.com/channels/10/222/333",
                    "messageAuthorName": "Alex",
                    "messageExcerpt": "let's play this game sometime",
                    "mentionTargets": {"roleIds": ["444"], "userIds": ["555"], "mentionHere": False},
                    "dueAtUtc": 1800000000,
                    "vcSpokenLive": False,
                }
            )
            self.assertEqual(len(sent_channel_msgs), 1)
            self.assertEqual(sent_channel_msgs[0]["reference"].kwargs["message_id"], 333)
            self.assertEqual(sent_channel_msgs[0]["reference"].kwargs["channel_id"], 222)
            self.assertFalse(sent_channel_msgs[0]["reference"].kwargs["fail_if_not_exists"])
            self.assertEqual([r.id for r in sent_channel_msgs[0]["allowed_mentions"].kwargs["roles"]], [444])
            self.assertEqual([u.id for u in sent_channel_msgs[0]["allowed_mentions"].kwargs["users"]], [555])

            await webhooks.handle_reminder_due(
                {
                    "id": 8,
                    "task": "Private check-in",
                    "userId": "111",
                    "userName": "Casey",
                    "deliveryMode": "dm_private",
                    "sourceChannelId": "222",
                    "sourceMessageId": "333",
                    "messageUrl": "https://discord.com/channels/10/222/333",
                    "dueAtUtc": 1800000000,
                    "vcSpokenLive": False,
                }
            )
            self.assertEqual(len(sent_dm_msgs), 1)
            self.assertIn("Private check-in", sent_dm_msgs[0]["content"])
        finally:
            for name, orig in saved_modules.items():
                if orig is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = orig


class TestDiscordSoundboardPanel(unittest.IsolatedAsyncioTestCase):
    async def test_profile_filtering_pagination_gating_thread_and_blocking(self) -> None:
        import asyncio
        from unittest.mock import patch

        _ensure_discord_stub_for_role_sync()
        saved_modules = {
            name: sys.modules.get(name)
            for name in ("httpx", "bot_app.soundboard_panel", "bot_app.audio", "bot_app.vc_listener")
        }
        if importlib.util.find_spec("httpx") is None:
            sys.modules["httpx"] = types.SimpleNamespace(AsyncClient=object)

        import bot_app.soundboard_panel as sp_mod
        from bot_app.settings import bot_config

        orig_cfg = dict(bot_config.config)
        try:
            bot_config.update(
                {
                    "vc_role_channel_id": "",
                    "vc_role_channel_name": "Chat",
                    "vc_role_id": "",
                    "vc_role_name": "Chatting",
                }
            )
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                sound_store = SoundStore(tmp_path / "cache", tmp_path / "manifest.json")
                wav_uri = "data:audio/wav;base64," + base64.b64encode(b"RIFFdemo").decode("ascii")

                # 18 cached sounds in Gaming (with categories/tags), 1 uncached in Gaming, 1 in Other
                for idx in range(18):
                    cat = "Memes" if idx < 10 else "Alerts"
                    tags = ["Horn", "Loud"] if idx < 4 else (["Horn"] if idx < 8 else ["Ping"])
                    sound_store.save_sound(
                        sound_id=f"snd_{idx:02d}",
                        title=f"Clip {idx:02d}",
                        category=cat,
                        tags=tags,
                        profiles=["Gaming"] if idx < 17 else ["*"],
                        audio_data=wav_uri,
                    )

                sound_store.save_sound(
                    sound_id="snd_uncached",
                    title="Uncached Clip",
                    category="Memes",
                    tags=["Horn"],
                    profiles=["Gaming"],
                    audio_data=None,
                )
                sound_store.save_sound(
                    sound_id="snd_other_prof",
                    title="Other Profile Clip",
                    category="Memes",
                    tags=["Horn"],
                    profiles=["Chill"],
                    audio_data=wav_uri,
                )

                mgr = sp_mod.SoundboardPanelManager(
                    tmp_path / "soundboard_panel_state.json",
                    sound_store=sound_store,
                )
                mgr.sync_profile_state(
                    profiles=[{"id": "prof_1", "name": "Gaming"}, {"id": "prof_2", "name": "Chill"}],
                    active_profile_id="prof_1",
                    active_profile_name="Gaming",
                )

                # Unfiltered slice: 18 cached sounds -> page 0 shows 15, page 1 shows 3
                slice0 = mgr.compute_board_slice()
                self.assertEqual(slice0["profileTotal"], 18)
                self.assertEqual(slice0["filteredTotal"], 18)
                self.assertEqual(slice0["totalPages"], 2)
                self.assertEqual(len(slice0["pageSounds"]), 15)

                # Filter by cat:Memes + tag:Horn + tag:Loud -> 4 exact matches
                mgr.state["activeFilters"] = ["cat:Memes", "tag:Horn", "tag:Loud"]
                filtered_slice = mgr.compute_board_slice()
                self.assertEqual(filtered_slice["filteredTotal"], 4)
                self.assertEqual(filtered_slice["totalPages"], 1)
                self.assertEqual([s["soundId"] for s in filtered_slice["pageSounds"]], [f"snd_{i:02d}" for i in range(4)])

                # Fake Discord objects for panel post, role check, playback & audit thread logging
                class FakeRole:
                    def __init__(self, rid: int, name: str) -> None:
                        self.id = rid
                        self.name = name
                        self.managed = False

                    def is_default(self) -> bool:
                        return False

                class FakeThread:
                    def __init__(self, tid: int, parent) -> None:
                        self.id = tid
                        self.parent = parent
                        self.parent_id = parent.id
                        self.archived = True
                        self.edits = []
                        self.sent = []

                    async def edit(self, **kwargs):
                        self.edits.append(kwargs)
                        if "archived" in kwargs:
                            self.archived = bool(kwargs["archived"])

                    async def send(self, **kwargs):
                        self.sent.append(kwargs)

                class FakeMessage:
                    def __init__(self, mid: int, channel) -> None:
                        self.id = mid
                        self.channel = channel
                        self.thread = None
                        self.edits = []

                    async def edit(self, **kwargs):
                        self.edits.append(kwargs)

                    async def create_thread(self, *, name: str, auto_archive_duration: int = 10080, reason: str = ""):
                        th = FakeThread(9001, self.channel)
                        th.name = name
                        th.auto_archive_duration = auto_archive_duration
                        self.thread = th
                        self.channel.guild.channels_by_id[th.id] = th
                        return th

                class FakeChannel:
                    def __init__(self, cid: int, name: str, guild, *, manage_webhooks: bool = True) -> None:
                        self.id = cid
                        self.name = name
                        self.guild = guild
                        self.position = 0
                        self.category = None
                        self._manage_webhooks = manage_webhooks
                        self.messages = {}
                        self.webhooks_list = []
                        self.created_webhooks = []

                    def permissions_for(self, _me):
                        return types.SimpleNamespace(
                            administrator=False,
                            view_channel=True,
                            send_messages=True,
                            embed_links=True,
                            read_message_history=True,
                            create_public_threads=True,
                            send_messages_in_threads=True,
                            manage_webhooks=self._manage_webhooks,
                        )

                    async def send(self, **kwargs):
                        m = FakeMessage(8001, self)
                        m.initial_kwargs = kwargs
                        self.messages[m.id] = m
                        return m

                    async def fetch_message(self, mid: int):
                        return self.messages[mid]

                    async def webhooks(self):
                        return list(self.webhooks_list)

                    async def create_webhook(self, *, name: str, reason: str = ""):
                        wh = types.SimpleNamespace(
                            name=name,
                            url="https://discord.com/api/webhooks/777/tok",
                        )
                        self.webhooks_list.append(wh)
                        self.created_webhooks.append(name)
                        return wh

                chatting_role = FakeRole(100, "Chatting")

                class FakeGuild:
                    def __init__(self, gid: int) -> None:
                        self.id = gid
                        self.name = "Main Server"
                        self.roles = [chatting_role]
                        self.me = types.SimpleNamespace(id=999)
                        self.text_channels = []
                        self.channels_by_id = {}
                        self.members_by_id = {}

                    def get_role(self, rid: int):
                        return next((r for r in self.roles if r.id == rid), None)

                    def get_channel(self, cid: int):
                        return self.channels_by_id.get(cid)

                    def get_member(self, uid: int):
                        return self.members_by_id.get(uid)

                guild = FakeGuild(10)
                sb_ch = FakeChannel(200, "soundboard", guild, manage_webhooks=True)
                guild.text_channels = [sb_ch]
                guild.channels_by_id[sb_ch.id] = sb_ch

                vc_obj = types.SimpleNamespace(
                    channel=types.SimpleNamespace(id=300, name="Chat"),
                    guild=guild,
                    is_connected=lambda: True,
                )

                class FakeBot:
                    def __init__(self) -> None:
                        self.guilds = [guild]
                        self._vc = vc_obj

                    def is_ready(self) -> bool:
                        return True

                    def get_channel(self, cid: int):
                        return guild.get_channel(cid)

                    def get_connected_vc(self):
                        return self._vc

                fake_bot = FakeBot()
                mgr.bind_bot(fake_bot)

                # Reset filters to view all 18 sounds and post the panel
                mgr.state["activeFilters"] = []
                post_res = await mgr.post_or_update_panel(channel_id="200", thread_log_enabled=True)
                self.assertEqual(post_res["status"], "posted")
                self.assertEqual(post_res["threadId"], "9001")
                thread_obj = guild.get_channel(9001)
                self.assertIsNotNone(thread_obj)

                # Prepare interaction helper + fake audio/vc_listener modules
                added_tracks = []
                stopped_all = []
                browser_stops = []

                async def _stop_active(reason):
                    browser_stops.append(reason)
                    return False

                fake_audio = types.ModuleType("bot_app.audio")
                fake_audio.mixer = types.SimpleNamespace(
                    add_track=lambda **kw: added_tracks.append(kw),
                    stop_all=lambda: stopped_all.append(True),
                )
                fake_audio.browser_stream_manager = types.SimpleNamespace(stop_active=_stop_active)

                fake_listener = types.ModuleType("bot_app.vc_listener")
                fake_listener.ensure_vc_playing_mixer = lambda vc, tag: None

                sys.modules["bot_app.audio"] = fake_audio
                sys.modules["bot_app.vc_listener"] = fake_listener

                class FakeResp:
                    def __init__(self) -> None:
                        self.messages = []
                        self.edits = []
                        self.deferred = False

                    def is_done(self) -> bool:
                        return bool(self.messages or self.edits or self.deferred)

                    async def send_message(self, content: str, ephemeral: bool = False):
                        self.messages.append((content, ephemeral))

                    async def edit_message(self, **kwargs):
                        self.edits.append(kwargs)

                    async def defer(self):
                        self.deferred = True

                def _make_interaction(user, custom_id: str, values=None):
                    data = {"custom_id": custom_id}
                    if values is not None:
                        data["values"] = values
                    return types.SimpleNamespace(
                        guild=guild,
                        user=user,
                        channel=sb_ch,
                        message=sb_ch.messages[8001],
                        data=data,
                        response=FakeResp(),
                    )

                non_chatting = types.SimpleNamespace(
                    id=501,
                    display_name="Outsider",
                    name="outsider",
                    roles=[],
                    display_avatar=None,
                )
                chatting_user = types.SimpleNamespace(
                    id=502,
                    display_name="C453Y",
                    name="c453y99",
                    roles=[chatting_role],
                    display_avatar=types.SimpleNamespace(url="https://cdn.example.com/c453y.png"),
                )
                guild.members_by_id[502] = chatting_user

                # 1. User without @Chatting is rejected ephemerally
                int_no_role = _make_interaction(non_chatting, "res_sb:play:snd_00")
                await mgr.handle_component_interaction(int_no_role)
                self.assertEqual(len(int_no_role.response.messages), 1)
                self.assertTrue(int_no_role.response.messages[0][1])
                self.assertIn("@Chatting", int_no_role.response.messages[0][0])
                self.assertEqual(added_tracks, [])

                # 2. User with @Chatting triggers sound -> plays mixer + defers + posts user-emulated webhook in thread (after auto-unarchive)
                webhook_posts = []

                async def _fake_wh_post(url: str, tid: int, payload: dict) -> int:
                    webhook_posts.append((url, tid, payload))
                    return 204

                with patch.object(mgr, "_post_webhook_to_thread", side_effect=_fake_wh_post):
                    int_play = _make_interaction(chatting_user, "res_sb:play:snd_00")
                    await mgr.handle_component_interaction(int_play)
                    await asyncio.sleep(0)

                self.assertTrue(int_play.response.deferred)
                self.assertEqual(len(added_tracks), 1)
                self.assertEqual(added_tracks[0]["sound_id"], "snd_00")
                self.assertFalse(thread_obj.archived)
                self.assertEqual(len(webhook_posts), 1)
                self.assertEqual(webhook_posts[0][1], 9001)
                self.assertEqual(webhook_posts[0][2]["username"], "C453Y")
                self.assertEqual(webhook_posts[0][2]["avatar_url"], "https://cdn.example.com/c453y.png")
                self.assertIn("demanded **Clip 00**", webhook_posts[0][2]["content"])
                self.assertIn("@c453y99", webhook_posts[0][2]["content"])
                self.assertEqual(webhook_posts[0][2]["allowed_mentions"], {"parse": []})

                # 3. Pagination next -> updates page and calls edit_message
                int_next = _make_interaction(chatting_user, "res_sb:page:next")
                await mgr.handle_component_interaction(int_next)
                self.assertEqual(mgr.state["page"], 1)
                self.assertEqual(len(int_next.response.edits), 1)

                # 4. Stop button stops playback and falls back cleanly to thread.send when Manage Webhooks is absent
                sb_ch._manage_webhooks = False
                mgr.state["webhookUrl"] = ""
                int_stop = _make_interaction(chatting_user, "res_sb:stop")
                await mgr.handle_component_interaction(int_stop)
                await asyncio.sleep(0)
                self.assertEqual(len(stopped_all), 1)
                self.assertEqual(len(thread_obj.sent), 1)
                self.assertIn("stopped **All Playback**", thread_obj.sent[0]["content"])

                # 5. Blocking user immediately denies subsequent interaction ephemerally; unblocking restores access
                mgr.block_user(user_id="502", display_name="C453Y", reason="SFX spam", blocked_by="Admin")
                int_blocked = _make_interaction(chatting_user, "res_sb:play:snd_01")
                await mgr.handle_component_interaction(int_blocked)
                self.assertEqual(len(int_blocked.response.messages), 1)
                self.assertIn("restricted", int_blocked.response.messages[0][0])
                self.assertIn("SFX spam", int_blocked.response.messages[0][0])
                self.assertEqual(len(added_tracks), 1)

                self.assertTrue(mgr.unblock_user("502"))
                self.assertIsNone(mgr.is_user_blocked("502"))
        finally:
            bot_config.config = orig_cfg
            bot_config.save()
            for name, orig in saved_modules.items():
                if orig is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = orig


if __name__ == "__main__":
    unittest.main()


class TestDiscordTextChat(unittest.IsolatedAsyncioTestCase):
    def _install_stubs(self):
        saved = {
            name: sys.modules.get(name)
            for name in ("discord", "httpx", "bot_app.audio", "bot_app.text_chat")
        }
        try:
            if importlib.util.find_spec("httpx") is None:
                sys.modules["httpx"] = types.SimpleNamespace(__spec__=None, AsyncClient=object)
        except ValueError:
            pass

        class _FakeAllowedMentions:
            def __init__(
                self,
                *,
                everyone: bool = True,
                users: bool = True,
                roles: bool = True,
                replied_user: bool = True,
            ) -> None:
                self.everyone = everyone
                self.users = users
                self.roles = roles
                self.replied_user = replied_user

        class _FakeMessageReference:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs

            @classmethod
            def from_message(cls, msg, fail_if_not_exists: bool = False):
                return cls(
                    message_id=getattr(msg, "id", None),
                    channel_id=getattr(getattr(msg, "channel", None), "id", None),
                    fail_if_not_exists=fail_if_not_exists,
                )

        if not HAS_DISCORD:
            fake_discord = types.ModuleType("discord")
            fake_discord.__spec__ = None
            fake_discord.AllowedMentions = _FakeAllowedMentions
            fake_discord.MessageReference = _FakeMessageReference
            sys.modules["discord"] = fake_discord

        class _FakeAudioHub:
            def __init__(self) -> None:
                self.clients_present = True
                self.characters = [
                    {"id": "res", "name": "Resonance", "discordNickname": "Res", "active": False},
                    {"id": "pirate", "name": "Captain Coral", "discordNickname": "Coral", "active": True},
                ]
                self.active_character_id = "pirate"
                self.control_requests = []
                self.next_response = {"ok": True, "reply": "Aye aye!"}

            def has_clients(self) -> bool:
                return self.clients_present

            def get_cached_characters(self):
                return list(self.characters), self.active_character_id

            async def request_control(self, msg_type: str, data: dict, timeout: float = 45.0):
                self.control_requests.append((msg_type, data, timeout))
                return dict(self.next_response)

        fake_hub = _FakeAudioHub()
        fake_audio = types.ModuleType("bot_app.audio")
        fake_audio.audio_hub = fake_hub
        sys.modules["bot_app.audio"] = fake_audio
        sys.modules.pop("bot_app.text_chat", None)
        import bot_app.text_chat as text_chat_mod

        return saved, fake_hub, text_chat_mod

    @staticmethod
    def _restore_stubs(saved: dict) -> None:
        for name, orig in saved.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig

    def test_text_chat_config_persistence_and_allowlist_inheritance(self) -> None:
        saved, _hub, tc = self._install_stubs()
        orig_cfg = None
        bot_config_ref = None
        try:
            from bot_app.settings import bot_config, clamp_context_limit, normalize_channel_id_list

            bot_config_ref = bot_config
            orig_cfg = dict(bot_config.config)

            with tempfile.TemporaryDirectory() as tmp:
                cfg_path = Path(tmp) / "bot_config.json"
                store = BotConfigStore(cfg_path)
                updated = store.update(
                    {
                        "text_chat_enabled": False,
                        "text_chat_channel_ids": ["123456789012345678", "bad_id", "123456789012345678"],
                        "text_chat_reply_followup": False,
                        "text_chat_context_limit": 99,
                    }
                )
                self.assertFalse(updated["text_chat_enabled"])
                self.assertEqual(updated["text_chat_channel_ids"], ["123456789012345678"])
                self.assertFalse(updated["text_chat_reply_followup"])
                self.assertEqual(updated["text_chat_context_limit"], 20)

                reloaded = BotConfigStore(cfg_path)
                self.assertEqual(reloaded.get("text_chat_channel_ids"), ["123456789012345678"])
                self.assertEqual(reloaded.get("text_chat_context_limit"), 20)

            self.assertEqual(clamp_context_limit(-5), 0)
            self.assertEqual(clamp_context_limit(99), 20)
            self.assertEqual(normalize_channel_id_list(["11111111111111111", "bad", "11111111111111111"]), ["11111111111111111"])

            bot_config.update(
                {
                    "text_chat_enabled": True,
                    "text_chat_channel_ids": ["555555555555555555"],
                    "text_chat_reply_followup": True,
                    "text_chat_context_limit": 12,
                }
            )
            direct_ch = types.SimpleNamespace(id=555555555555555555, parent_id=None)
            thread_ch = types.SimpleNamespace(id=666666666666666666, parent_id=555555555555555555)
            other_ch = types.SimpleNamespace(id=777777777777777777, parent_id=None)
            self.assertEqual(tc.is_channel_allowed(direct_ch), (True, "555555555555555555"))
            self.assertEqual(tc.is_channel_allowed(thread_ch), (True, "555555555555555555"))
            self.assertEqual(tc.is_channel_allowed(other_ch), (False, None))

            added, ch_list = tc.allow_text_chat_channel("888888888888888888", actor="Mod", channel_name="general")
            self.assertTrue(added)
            self.assertIn("888888888888888888", ch_list)
            removed, ch_list = tc.disallow_text_chat_channel("888888888888888888", actor="Mod")
            self.assertTrue(removed)
            self.assertNotIn("888888888888888888", ch_list)
            cleared = tc.clear_text_chat_channels(actor="Mod")
            self.assertEqual(cleared, 1)
            self.assertEqual(tc.get_allowed_channel_ids(), [])
        finally:
            if bot_config_ref is not None and orig_cfg is not None:
                bot_config_ref.config = orig_cfg
                bot_config_ref.save()
            self._restore_stubs(saved)

    def test_trigger_detection_wake_aliases_reply_and_reply_chunking(self) -> None:
        saved, hub, tc = self._install_stubs()
        try:
            bot_user = types.SimpleNamespace(id=999)
            human = types.SimpleNamespace(id=101, bot=False, display_name="Alex", name="alex")
            other_bot = types.SimpleNamespace(id=888, bot=True, display_name="OtherBot", name="otherbot")
            guild = types.SimpleNamespace(id=10)

            def _make_msg(content: str, *, author=human, mentions=None, reference=None, webhook_id=None, msg_guild=guild):
                return types.SimpleNamespace(
                    id=5001,
                    content=content,
                    author=author,
                    mentions=mentions or [],
                    reference=reference,
                    webhook_id=webhook_id,
                    guild=msg_guild,
                )

            # 1. Direct @Res mention
            m_tag = _make_msg("<@999> search when the next Path of Exile league starts", mentions=[bot_user])
            self.assertEqual(
                tc.detect_text_chat_trigger(m_tag, bot_user),
                ("mention", "search when the next Path of Exile league starts"),
            )

            # 2. Natural-language wake phrases ("hey res", "hey rez", "hey Res", active character)
            m_hey_res = _make_msg("hey res, search when the next Path of Exile league starts")
            self.assertEqual(
                tc.detect_text_chat_trigger(m_hey_res, bot_user),
                ("wake", "search when the next Path of Exile league starts"),
            )
            m_hey_rez = _make_msg("Hey Rez leave a message for Casey about Friday raids")
            self.assertEqual(
                tc.detect_text_chat_trigger(m_hey_rez, bot_user),
                ("wake", "leave a message for Casey about Friday raids"),
            )
            m_char_wake = _make_msg(
                "Hey Coral! tell a pirate joke",
            )
            self.assertEqual(
                tc.detect_text_chat_trigger(
                    m_char_wake,
                    bot_user,
                    characters=hub.characters,
                    active_character_id=hub.active_character_id,
                ),
                ("wake", "tell a pirate joke"),
            )

            # 3. Reply follow-up to bot message
            bot_reply_msg = _make_msg("Next league starts soon.", author=bot_user)
            m_followup = _make_msg("can you double check the date?", reference=types.SimpleNamespace(resolved=bot_reply_msg))
            self.assertEqual(
                tc.detect_text_chat_trigger(m_followup, bot_user, reply_followup_enabled=True),
                ("reply", "can you double check the date?"),
            )
            self.assertIsNone(
                tc.detect_text_chat_trigger(m_followup, bot_user, reply_followup_enabled=False)
            )

            # 4. Word-boundary & non-trigger guards
            self.assertIsNone(tc.detect_text_chat_trigger(_make_msg("hey reset the router"), bot_user))
            self.assertIsNone(tc.detect_text_chat_trigger(_make_msg("@everyone hello"), bot_user))
            self.assertIsNone(tc.detect_text_chat_trigger(_make_msg("hey res hi", author=other_bot), bot_user))
            self.assertIsNone(tc.detect_text_chat_trigger(_make_msg("hey res hi", author=bot_user), bot_user))
            self.assertIsNone(tc.detect_text_chat_trigger(_make_msg("hey res hi", msg_guild=None), bot_user))
            self.assertIsNone(tc.detect_text_chat_trigger(_make_msg("hey res hi", webhook_id=42), bot_user))

            # 5. Chunked long reply splitting preserves <= 1950 chars per chunk
            long_text = ("This is a long search summary sentence. " * 70).strip()
            chunks = tc.split_discord_reply(long_text, limit=1950)
            self.assertGreaterEqual(len(chunks), 2)
            self.assertTrue(all(len(c) <= 1950 for c in chunks))
        finally:
            self._restore_stubs(saved)

    async def test_text_chat_manager_end_to_end_and_options_payload(self) -> None:
        saved, hub, tc = self._install_stubs()
        from bot_app.settings import bot_config

        orig_cfg = dict(bot_config.config)
        try:
            bot_config.update(
                {
                    "text_chat_enabled": True,
                    "text_chat_channel_ids": ["200200200200200200"],
                    "text_chat_reply_followup": True,
                    "text_chat_context_limit": 5,
                }
            )

            bot_user = types.SimpleNamespace(id=999, bot=True)
            casey_user = types.SimpleNamespace(
                id=101,
                bot=False,
                display_name="c453y",
                global_name="Casey",
                name="c453y99",
                nick="c453y",
            )
            alex_user = types.SimpleNamespace(
                id=102,
                bot=False,
                display_name="Alex",
                global_name="Alex",
                name="alex",
                nick="",
            )

            class _FakeTyping:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

            async def _history_iter(items):
                for item in items:
                    yield item

            class _FakeChannel:
                def __init__(self, cid: int, name: str, guild) -> None:
                    self.id = cid
                    self.name = name
                    self.guild = guild
                    self.parent_id = None
                    self.position = 0
                    self.category = types.SimpleNamespace(name="General")
                    self.typing_count = 0
                    self.history_items = [
                        types.SimpleNamespace(
                            author=alex_user,
                            content="talking about Path of Exile 2",
                            mentions=[],
                        )
                    ]

                def permissions_for(self, _me):
                    return types.SimpleNamespace(
                        administrator=False,
                        view_channel=True,
                        send_messages=True,
                        read_message_history=True,
                    )

                def typing(self):
                    self.typing_count += 1
                    return _FakeTyping()

                def history(self, limit: int = 10, before=None):
                    return _history_iter(self.history_items[:limit])

            guild = types.SimpleNamespace(id=10, name="Test Guild", me=bot_user, text_channels=[])
            allowed_ch = _FakeChannel(200200200200200200, "bot-chat", guild)
            blocked_ch = _FakeChannel(300300300300300300, "general", guild)
            guild.text_channels = [allowed_ch, blocked_ch]
            vc_channel = types.SimpleNamespace(id=400, name="Chat", members=[casey_user])
            vc_obj = types.SimpleNamespace(channel=vc_channel)

            fake_bot = types.SimpleNamespace(
                user=bot_user,
                guilds=[guild],
                is_ready=lambda: True,
                message_content_intent_enabled=lambda: True,
                get_connected_vc=lambda: vc_obj,
            )

            # Options payload for Bot UI
            opts = tc.build_text_chat_options_payload(fake_bot)
            self.assertTrue(opts["botReady"])
            self.assertTrue(opts["vcConnected"])
            self.assertEqual(opts["vcChannelName"], "Chat")
            self.assertTrue(opts["channels"][0]["allowed"])
            self.assertFalse(opts["channels"][1]["allowed"])

            replies = []

            class _FakeMsg:
                def __init__(self, mid: int, ch, content: str, mentions=None) -> None:
                    self.id = mid
                    self.channel = ch
                    self.guild = guild
                    self.author = alex_user
                    self.content = content
                    self.mentions = mentions or []
                    self.reference = None
                    self.webhook_id = None
                    self.jump_url = f"https://discord.com/channels/10/{ch.id}/{mid}"

                async def reply(self, text: str, mention_author: bool = False, allowed_mentions=None):
                    replies.append((text, mention_author, allowed_mentions))

            mgr = tc.TextChatManager()
            mgr.bind_bot(fake_bot)

            # Disallowed channel stays silent
            ignored = await mgr.handle_message(
                _FakeMsg(7001, blocked_ch, "hey res search POE league")
            )
            self.assertIsNone(ignored)
            self.assertEqual(hub.control_requests, [])

            # Allowed channel with @mention + tagged friend -> sends cmd.discord_text_turn + direct reply
            hub.next_response = {"ok": True, "reply": "Queued your greeting for Casey!"}
            out = await mgr.handle_message(
                _FakeMsg(
                    7002,
                    allowed_ch,
                    "<@999> leave a voice greeting for <@101> saying hop on POE",
                    mentions=[bot_user, casey_user],
                )
            )
            self.assertEqual(out, "Queued your greeting for Casey!")
            self.assertEqual(allowed_ch.typing_count, 1)
            self.assertEqual(len(hub.control_requests), 1)
            msg_type, payload, timeout = hub.control_requests[0]
            self.assertEqual(msg_type, "cmd.discord_text_turn")
            self.assertEqual(timeout, 45.0)
            self.assertEqual(payload["prompt"], "leave a voice greeting for @c453y saying hop on POE")
            self.assertEqual(payload["mentionedUsers"][0]["userId"], "101")
            self.assertTrue(payload["mentionedUsers"][0]["inSameVc"])
            self.assertTrue(payload["vcConnected"])
            self.assertEqual(payload["vcChannelName"], "Chat")
            self.assertEqual(payload["vcMembers"][0]["userId"], "101")
            self.assertEqual(len(payload["recentMessages"]), 1)
            self.assertEqual(len(replies), 1)
            self.assertEqual(replies[0][0], "Queued your greeting for Casey!")
            self.assertFalse(replies[0][1])  # mention_author=False
            self.assertFalse(replies[0][2].everyone)
            self.assertFalse(replies[0][2].roles)
            self.assertFalse(replies[0][2].users)
            self.assertTrue(replies[0][2].replied_user)

            # Dedup skips duplicate message ID
            dup = await mgr.handle_message(
                _FakeMsg(7002, allowed_ch, "hey res duplicate", mentions=[])
            )
            self.assertIsNone(dup)
            self.assertEqual(len(hub.control_requests), 1)

            # Offline agent gives polite reply in allowed channel when triggered
            hub.clients_present = False
            await mgr.handle_message(_FakeMsg(7003, allowed_ch, "hey res you there?"))
            self.assertEqual(len(replies), 2)
            self.assertIn("offline", replies[1][0].lower())
        finally:
            bot_config.config = orig_cfg
            bot_config.save()
            self._restore_stubs(saved)

    async def test_urgent_slash_command_payload_and_ephemeral_response(self) -> None:
        stub_names = (
            "discord",
            "discord.app_commands",
            "discord.ext",
            "discord.ext.voice_recv",
            "httpx",
            "bot_app.audio",
            "bot_app.dave_patch",
            "bot_app.reminders_ui",
            "bot_app.soundboard_panel",
            "bot_app.vc_control",
            "bot_app.vc_listener",
            "bot_app.vc_stats",
            "bot_app.text_chat",
            "bot_app.commands",
        )
        saved = {name: sys.modules.get(name) for name in stub_names}
        try:
            try:
                if importlib.util.find_spec("httpx") is None:
                    sys.modules["httpx"] = types.SimpleNamespace(__spec__=None, AsyncClient=object)
            except ValueError:
                pass

            if not HAS_DISCORD:
                class _FakeEmbed:
                    def __init__(self, **kwargs) -> None:
                        self.kwargs = kwargs
                        self.fields = []

                    def add_field(self, **kwargs) -> None:
                        self.fields.append(kwargs)

                    def set_footer(self, **kwargs) -> None:
                        self.footer = kwargs

                class _FakeColor:
                    def __init__(self, value: int) -> None:
                        self.value = value

                class _FakeAppCommands:
                    @staticmethod
                    def describe(**_kwargs):
                        return lambda fn: fn

                    @staticmethod
                    def choices(**_kwargs):
                        return lambda fn: fn

                    class Choice:
                        def __init__(self, name: str, value: str) -> None:
                            self.name = name
                            self.value = value

                        @classmethod
                        def __class_getitem__(cls, _item):
                            return cls

                fake_app_commands = _FakeAppCommands()
                fake_discord = types.ModuleType("discord")
                fake_discord.__spec__ = None
                fake_discord.app_commands = fake_app_commands
                fake_discord.Member = type("Member", (), {})
                fake_discord.TextChannel = type("TextChannel", (), {})
                fake_discord.Message = type("Message", (), {})
                fake_discord.Interaction = type("Interaction", (), {})
                fake_discord.Embed = _FakeEmbed
                fake_discord.Color = _FakeColor
                fake_discord.AllowedMentions = type("AllowedMentions", (), {"__init__": lambda self, **kw: None})

                fake_ext = types.ModuleType("discord.ext")
                fake_ext.__spec__ = None
                fake_voice_recv = types.ModuleType("discord.ext.voice_recv")
                fake_voice_recv.__spec__ = None
                fake_voice_recv.VoiceRecvClient = type("VoiceRecvClient", (), {})
                fake_ext.voice_recv = fake_voice_recv

                sys.modules["discord"] = fake_discord
                sys.modules["discord.app_commands"] = fake_app_commands
                sys.modules["discord.ext"] = fake_ext
                sys.modules["discord.ext.voice_recv"] = fake_voice_recv

            class _FakeAudioHub:
                def __init__(self) -> None:
                    self.clients_present = True
                    self.agent_transcription_muted = False
                    self.control_requests = []
                    self.next_response = {"ok": True, "delivered": True, "status": "delivered", "reply": "Message sent to Morgan."}

                def has_clients(self) -> bool:
                    return self.clients_present

                def get_cached_characters(self):
                    return [], ""

                async def request_control(self, msg_type: str, data: dict, timeout: float = 30.0):
                    self.control_requests.append((msg_type, data, timeout))
                    return dict(self.next_response)

            fake_hub = _FakeAudioHub()
            fake_audio = types.ModuleType("bot_app.audio")
            fake_audio.audio_hub = fake_hub
            fake_audio.mixer = types.SimpleNamespace(active_count=lambda: 0)
            fake_audio.store = types.SimpleNamespace(manifest={})
            sys.modules["bot_app.audio"] = fake_audio

            fake_dave = types.ModuleType("bot_app.dave_patch")
            fake_dave.get_vc_diag_snapshot = lambda _vc: {}
            sys.modules["bot_app.dave_patch"] = fake_dave

            fake_rem = types.ModuleType("bot_app.reminders_ui")
            fake_rem.RemindAboutModal = type("RemindAboutModal", (), {})
            sys.modules["bot_app.reminders_ui"] = fake_rem

            fake_sb = types.ModuleType("bot_app.soundboard_panel")
            fake_sb.SoundboardPanelError = Exception
            fake_sb.soundboard_panel_manager = types.SimpleNamespace()
            sys.modules["bot_app.soundboard_panel"] = fake_sb

            fake_vc_ctrl = types.ModuleType("bot_app.vc_control")
            fake_vc_ctrl.VcControlError = Exception
            fake_vc_ctrl.get_channel_missing_permissions = lambda _c: []
            fake_vc_ctrl.join_voice_channel = lambda *a, **kw: None
            fake_vc_ctrl.leave_voice_channel = lambda *a, **kw: None
            sys.modules["bot_app.vc_control"] = fake_vc_ctrl

            fake_vc_list = types.ModuleType("bot_app.vc_listener")
            fake_vc_list.ensure_listening = lambda _vc: None
            sys.modules["bot_app.vc_listener"] = fake_vc_list

            fake_vc_stats = types.ModuleType("bot_app.vc_stats")
            fake_vc_stats.vc_rx_stats = types.SimpleNamespace(snapshot=lambda: {})
            sys.modules["bot_app.vc_stats"] = fake_vc_stats

            sys.modules.pop("bot_app.text_chat", None)
            sys.modules.pop("bot_app.commands", None)
            import bot_app.commands as commands_mod

            morgan = types.SimpleNamespace(id=201201201201201201, bot=False, display_name="Morgan", global_name="Morgan", name="morgan", nick="Morgan")
            absent = types.SimpleNamespace(id=301301301301301301, bot=False, display_name="Alex", global_name="Alex", name="alex", nick="")
            bot_m = types.SimpleNamespace(id=999999999999999999, bot=True, display_name="Res", global_name="Res", name="res", nick="")

            class _FakeGuild:
                id = 10

                def get_member(self, uid: int):
                    return {morgan.id: morgan, absent.id: absent}.get(uid)

            guild = _FakeGuild()
            vc_obj = types.SimpleNamespace(channel=types.SimpleNamespace(id=400, name="Lobby", members=[morgan, bot_m]))

            # 1. Payload helper excludes bots and marks inSameVc accurately on mentioned IDs
            payload = commands_mod.build_urgent_control_payload(
                request_text=f"tell <@{morgan.id}> and <@{absent.id}> I'll be 5 mins",
                user_id="101",
                user_name="Casey",
                guild=guild,
                vc=vc_obj,
            )
            self.assertEqual(payload["request"], "tell @Morgan and @Alex I'll be 5 mins")
            self.assertTrue(payload["vcConnected"])
            self.assertEqual(payload["vcChannelName"], "Lobby")
            self.assertEqual([m["userId"] for m in payload["vcMembers"]], [str(morgan.id)])
            self.assertEqual({m["userId"]: m["inSameVc"] for m in payload["mentionedUsers"]}, {str(morgan.id): True, str(absent.id): False})

            # 2. Register /urgent command & execute it ephemerally
            registered_cmds = {}

            class _FakeTree:
                def command(self, name: str, description: str = ""):
                    def _deco(fn):
                        fn.autocomplete = lambda _param: (lambda ac_fn: ac_fn)
                        registered_cmds[name] = fn
                        return fn

                    return _deco

                def context_menu(self, name: str):
                    def _deco(fn):
                        return fn

                    return _deco

            fake_bot = types.SimpleNamespace(
                tree=_FakeTree(),
                get_connected_vc=lambda: vc_obj,
                cache_vc_member=lambda _m: None,
            )
            commands_mod.register_commands(fake_bot)
            self.assertIn("urgent", registered_cmds)
            cmd_urgent = registered_cmds["urgent"]

            class _FakeResponse:
                def __init__(self) -> None:
                    self.defers = []
                    self.messages = []

                async def defer(self, ephemeral: bool = False) -> None:
                    self.defers.append(ephemeral)

                async def send_message(self, content=None, ephemeral: bool = False, **_kw) -> None:
                    self.messages.append((content, ephemeral))

            class _FakeFollowup:
                def __init__(self) -> None:
                    self.messages = []

                async def send(self, content: str, ephemeral: bool = False) -> None:
                    self.messages.append((content, ephemeral))

            def _make_inter(uid: int = 101, uname: str = "Casey"):
                return types.SimpleNamespace(
                    guild=guild,
                    user=types.SimpleNamespace(id=uid, display_name=uname),
                    response=_FakeResponse(),
                    followup=_FakeFollowup(),
                )

            inter_ok = _make_inter()
            await cmd_urgent(inter_ok, "tell morgan that i'll be in in 5 mins")
            self.assertEqual(inter_ok.response.defers, [True])
            self.assertEqual(inter_ok.followup.messages, [("Message sent to Morgan.", True)])
            self.assertEqual(fake_hub.control_requests[0][0], "cmd.urgent")
            self.assertEqual(fake_hub.control_requests[0][2], 30.0)

            # Empty request sends ephemeral hint without contacting agent
            inter_empty = _make_inter()
            await cmd_urgent(inter_empty, "   ")
            self.assertEqual(len(inter_empty.response.messages), 1)
            self.assertTrue(inter_empty.response.messages[0][1])

            # Offline agent sends ephemeral notice
            fake_hub.clients_present = False
            inter_off = _make_inter()
            await cmd_urgent(inter_off, "tell morgan hi")
            self.assertEqual(len(inter_off.response.messages), 1)
            self.assertTrue(inter_off.response.messages[0][1])
            self.assertIn("offline", inter_off.response.messages[0][0].lower())
        finally:
            self._restore_stubs(saved)



