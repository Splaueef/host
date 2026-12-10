"""Regression tests for VideoDownloader's cookie/session helpers."""

import importlib.util
import os
import pathlib
import sqlite3
import sys

_REPO = pathlib.Path(__file__).parents[1]
sys.path[:] = [entry for entry in sys.path if entry not in ("", str(_REPO))]

import asyncio
import tempfile
import time
import types
import unittest
import unittest.mock


def _load_module():
    package = types.ModuleType("testhost")
    package.__path__ = []
    modules = types.ModuleType("testhost.modules")
    modules.__path__ = []
    loader = types.ModuleType("testhost.loader")
    utils = types.ModuleType("testhost.utils")
    loader.Module = object
    loader.tds = lambda value: value
    loader.command = lambda *args, **kwargs: (lambda value: value)
    loader.watcher = lambda *args, **kwargs: (lambda value: value)
    package.loader = loader
    package.utils = utils

    telethon = types.ModuleType("telethon")
    telethon_tl = types.ModuleType("telethon.tl")
    telethon_types = types.ModuleType("telethon.tl.types")
    telethon_messages = types.ModuleType("telethon.tl.functions.messages")
    telethon_types.InputMessagesFilterMusic = object
    class DocumentAttributeVideo:
        def __init__(self, duration, w, h, supports_streaming=False):
            self.duration = duration
            self.w = w
            self.h = h
            self.supports_streaming = supports_streaming
    telethon_types.DocumentAttributeVideo = DocumentAttributeVideo
    telethon_messages.CheckChatInviteRequest = object
    sys.modules.update({
        "testhost": package,
        "testhost.modules": modules,
        "testhost.loader": loader,
        "testhost.utils": utils,
        "telethon": telethon,
        "telethon.tl": telethon_tl,
        "telethon.tl.types": telethon_types,
        "telethon.tl.functions": types.ModuleType("telethon.tl.functions"),
        "telethon.tl.functions.messages": telethon_messages,
    })
    spec = importlib.util.spec_from_file_location("testhost.modules.vdlt", _REPO / "vdlt.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vdlt = _load_module()


class CookieManagerTests(unittest.TestCase):
    def test_deployment_path_falls_back_to_data_mount(self):
        original_exists = vdlt.os.path.exists
        try:
            vdlt.os.path.exists = lambda path: path == "/data/home/rkbot/URKbot/cookies.txt"
            self.assertEqual(
                vdlt._deployment_path("/home/rkbot/URKbot/cookies.txt"),
                "/data/home/rkbot/URKbot/cookies.txt",
            )
            self.assertEqual(
                vdlt._deployment_path("/custom/cookies.txt"),
                "/custom/cookies.txt",
            )
        finally:
            vdlt.os.path.exists = original_exists

    def test_file_for_requires_matching_domain(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cookies.txt")
            pathlib.Path(path).write_text(
                "# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tvalue\n",
                encoding="utf-8",
            )
            manager = vdlt.CookieManager(path, directory)
            self.assertEqual(manager.file_for("https://instagram.com/reel/1"), path)
            self.assertIsNone(manager.file_for("https://youtube.com/watch?v=1"))

    def test_firefox_profile_checks_cookie_database_and_domain(self):
        with tempfile.TemporaryDirectory() as directory:
            db = os.path.join(directory, "cookies.sqlite")
            connection = sqlite3.connect(db)
            connection.execute("CREATE TABLE moz_cookies (host TEXT)")
            connection.execute("INSERT INTO moz_cookies VALUES (?)", (".youtube.com",))
            connection.commit()
            connection.close()

            manager = vdlt.CookieManager("", directory)
            self.assertTrue(manager.firefox_profile_valid())
            self.assertTrue(manager.firefox_has_url("https://www.youtube.com/watch?v=1"))
            self.assertFalse(manager.firefox_has_url("https://instagram.com/reel/1"))

    def test_help_version_has_single_source_of_truth(self):
        self.assertEqual(vdlt.VERSION, ".".join(map(str, vdlt.__version__)))
        self.assertIn(f"VideoDownloader v{vdlt.VERSION}", vdlt.VideoDownloaderMod.strings["help_text"])


class VideoFormatTests(unittest.TestCase):
    def test_diagnostics_use_the_supported_ytdlp_cli_prefix(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module.config = {"cobalt_api_url": "", "ffmpeg_path": ""}
        module._ytdlp_cli_prefix = lambda: ["python", "-m", "yt_dlp"]
        module._find_executable = lambda configured, names: None
        manager = types.SimpleNamespace(
            cookies_file="/missing/cookies.txt",
            firefox_profile="",
            browser_user="",
            firefox_profile_valid=lambda: False,
        )
        module._cookie_manager = lambda: manager
        answers = []
        original_answer = getattr(vdlt.utils, "answer", None)
        original_escape_html = getattr(vdlt.utils, "escape_html", None)

        async def answer(message, text):
            answers.append(text)

        try:
            vdlt.utils.answer = answer
            vdlt.utils.escape_html = lambda value: value
            asyncio.run(module.vdldiag(types.SimpleNamespace()))
        finally:
            if original_answer is None:
                del vdlt.utils.answer
            else:
                vdlt.utils.answer = original_answer
            if original_escape_html is None:
                del vdlt.utils.escape_html
            else:
                vdlt.utils.escape_html = original_escape_html

        self.assertIn("CLI: ✅ <code>python -m yt_dlp</code>", answers[0])

    def test_fast_options_use_bounded_configured_fragment_concurrency(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module.config = {"fragment_workers": 12}
        self.assertEqual(module._fast_ytdlp_opts()["concurrent_fragment_downloads"], 12)
        module.config["fragment_workers"] = 100
        self.assertEqual(module._fast_ytdlp_opts()["concurrent_fragment_downloads"], 16)
        module.config["fragment_workers"] = "invalid"
        self.assertEqual(module._fast_ytdlp_opts()["concurrent_fragment_downloads"], 8)

    def test_cli_parallelizes_fragments_without_forced_transcode(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module.config = {
            "fragment_workers": 6, "quality": "720", "max_size": 500,
            "task_timeout": 60, "audio_format": "mp3", "force_ipv4": False,
            "yt_browser_cookies": "", "cookies_file": "",
            "ffmpeg_path": "", "yt_dlp_path": "",
        }
        module._js_runtime = None
        module._ytdlp_cli_prefix = lambda: ["yt-dlp"]
        module._youtube_cookie_candidates = lambda url: [(None, False, "none")]
        module._ffmpeg_location = lambda: None
        module._yt_browser_cookies_value = lambda: ""
        info = {
            "id": "clip", "width": 1280, "height": 720,
            "formats": [{
                "format_id": "v1", "width": 1280, "height": 720,
                "vcodec": "avc1", "acodec": "aac", "ext": "mp4",
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "clip.mp4")
            pathlib.Path(output).write_bytes(b"video")
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                if "--dump-json" in command:
                    return types.SimpleNamespace(returncode=0, stdout=__import__("json").dumps(info), stderr="")
                return types.SimpleNamespace(returncode=0, stdout=output + "\n", stderr="")

            original_run = vdlt.subprocess.run
            try:
                vdlt.subprocess.run = fake_run
                result = module._run_ytdlp_cli_sync("https://youtube.com/watch?v=clip", os.path.join(directory, "base"), False)
            finally:
                vdlt.subprocess.run = original_run

        self.assertEqual(result, [output])
        self.assertEqual(len(calls), 1)
        download_command = calls[0]
        self.assertNotIn("--dump-json", download_command)
        self.assertIn("--concurrent-fragments", download_command)
        self.assertEqual(download_command[download_command.index("--concurrent-fragments") + 1], "6")
        self.assertIn("--merge-output-format", download_command)
        self.assertNotIn("--recode-video", download_command)
        self.assertEqual(download_command[-2:], ["--", "https://youtube.com/watch?v=clip"])

    def test_media_shape_keeps_square_separate_from_landscape(self):
        self.assertEqual(vdlt._media_shape(1080, 1080), "square")
        self.assertEqual(vdlt._media_shape(1080, 1920), "portrait")
        self.assertEqual(vdlt._media_shape(1920, 1080), "landscape")
        self.assertEqual(vdlt._media_shape(1088, 1080), "square")

    def test_cli_selector_preserves_square_source_aspect(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module.config = {"quality": "best"}
        info = {
            "width": 1080,
            "height": 1080,
            "formats": [
                {"format_id": "landscape", "width": 1920, "height": 1080,
                 "vcodec": "avc1", "acodec": "aac", "ext": "mp4", "tbr": 5000},
                {"format_id": "square", "width": 1080, "height": 1080,
                 "vcodec": "vp9", "acodec": "opus", "ext": "webm", "tbr": 2500},
            ],
        }
        selected, _ = module._tuitube_format_value(info, False)
        self.assertEqual(selected, "square")

    def test_actual_requested_dimensions_take_priority(self):
        info = {
            "width": 1080,
            "height": 1080,
            "requested_formats": [
                {"width": 1920, "height": 1080, "vcodec": "avc1"},
                {"vcodec": "none", "acodec": "aac"},
            ],
        }
        self.assertEqual(vdlt._media_dimensions_from_info(info), (1920, 1080))

    def test_final_file_dimensions_are_used_for_telegram(self):
        stream = {
            "codec_type": "video", "width": 1920, "height": 1080,
            "duration": "4.6",
            "side_data_list": [
                {"side_data_type": "Display Matrix", "rotation": -90},
            ],
        }
        completed = types.SimpleNamespace(
            returncode=0,
            stdout=__import__("json").dumps({"streams": [stream], "format": {}}),
        )
        original_which = vdlt.shutil.which
        original_run = vdlt.subprocess.run
        original_file_type = vdlt._file_type
        try:
            vdlt.shutil.which = lambda executable: "/usr/bin/ffprobe"
            vdlt.subprocess.run = lambda *args, **kwargs: completed
            vdlt._file_type = lambda path: "video"
            attribute = vdlt._telegram_video_attribute("downloaded.mp4")
        finally:
            vdlt.shutil.which = original_which
            vdlt.subprocess.run = original_run
            vdlt._file_type = original_file_type
        self.assertEqual((attribute.w, attribute.h), (1080, 1920))
        self.assertEqual(attribute.duration, 5)
        self.assertTrue(attribute.supports_streaming)


class _Storage:
    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


def _module(**config):
    """A VideoDownloaderMod without Hikka: dict config, in-memory storage."""
    module = object.__new__(vdlt.VideoDownloaderMod)
    storage = _Storage()
    module.get = storage.get
    module.set = storage.set
    module.storage = storage
    module.strings = lambda key, *args: vdlt.VideoDownloaderMod.strings[key]
    module.get_prefix = lambda: "."
    module.config = {
        "cooldown": 0, "daily_limit": 0, "queue_max": 5, "queue_workers": 2,
        "auto_delete": 0, "cache_hours": 72, "quality": "720", "max_links": 3,
        "enabled": True, "group_whitelist": [-1], "private_whitelist": [],
        "user_blacklist": [], "allow_any_url": False, "audio_mode": False,
        "playlist_enabled": False, "notify_dm": False, "retries": 1,
        "task_timeout": 60,
    }
    module.config.update(config)
    module._stats = vdlt._empty_stats()
    module._last_dl = 0.0
    module._last_dl_by = {}
    module._queue = None
    module._worker_task = None
    module._worker_tasks = []
    module._busy_workers = set()
    module._retire_workers = 0
    module._client = None
    return module


def _install_utils():
    async def run_sync(func, *args, **kwargs):
        return func(*args, **kwargs)

    vdlt.utils.escape_html = lambda value: (
        str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    vdlt.utils.answer = unittest.mock.AsyncMock()
    vdlt.utils.run_sync = run_sync
    vdlt.utils.get_args_raw = lambda message: message.args


class UrlRoutingTests(unittest.TestCase):
    def test_hosts_are_matched_by_domain_not_substring(self):
        self.assertEqual(vdlt._platform_name("https://www.dropbox.com/s/x.mp4"), "Other")
        self.assertEqual(vdlt._platform_name("https://m.youtube.com/watch?v=1"), "YouTube")
        self.assertEqual(vdlt._platform_name("https://vm.tiktok.com/abc"), "TikTok")
        self.assertEqual(vdlt._platform_name("https://example.com/?u=tiktok.com"), "Other")
        self.assertFalse(vdlt._is_supported_url("https://notyoutube.com/watch"))
        self.assertTrue(vdlt._is_supported_url("https://www.instagram.com/reel/abc"))
        self.assertTrue(vdlt._is_youtube_url("https://youtu.be/xyz"))

    def test_instagram_share_params_are_dropped(self):
        module = _module()
        self.assertEqual(
            module._normalize("https://www.instagram.com/reel/DfVTJTgoVSS?gwpx=OGtt&igsh=abc"),
            "https://www.instagram.com/reel/DfVTJTgoVSS",
        )
        self.assertEqual(
            module._normalize("https://www.instagram.com/reels/abc/?utm_source=x"),
            "https://www.instagram.com/reel/abc",
        )

    def test_instagram_embed_media_url_is_unescaped(self):
        page = r'x \"video_url\":\"https:\\\/\\\/cdn.ig\\\/v.mp4?a=1\\u0026b=2\" y'
        self.assertEqual(
            vdlt._ig_embed_media_url(page), ("https://cdn.ig/v.mp4?a=1&b=2", ".mp4")
        )
        image = '<img class="EmbeddedMediaImage" src="https://cdn.ig/p.jpg?a=1&amp;b=2">'
        self.assertEqual(
            vdlt._ig_embed_media_url(image), ("https://cdn.ig/p.jpg?a=1&b=2", ".jpg")
        )
        self.assertEqual(vdlt._ig_embed_media_url("<html></html>"), (None, ""))

    def test_www_prefix_is_removed_as_a_label(self):
        self.assertEqual(vdlt._strip_www("www.youtube.com"), "youtube.com")
        # str.lstrip("www.") used to turn this into "eb.whatsapp.com".
        self.assertEqual(vdlt._strip_www("web.whatsapp.com"), "web.whatsapp.com")

    def test_multiple_links_are_extracted_once_with_limit(self):
        module = _module()
        text = "see https://youtu.be/a, https://youtu.be/a and www.tiktok.com/@x/video/1 https://x.com/a"
        self.assertEqual(
            module._extract_urls(text, 2),
            ["https://youtu.be/a", "https://www.tiktok.com/@x/video/1"],
        )
        self.assertEqual(module._extract_url(text), "https://youtu.be/a")


class QueueAndSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _install_utils()

    async def test_shrinking_workers_never_cancels_a_running_download(self):
        module = _module(queue_workers=2)
        module._queue = asyncio.Queue()
        started = asyncio.Event()
        release = asyncio.Event()
        finished = []

        async def process(url, message, status, audio_override=False):
            started.set()
            await release.wait()
            finished.append(url)

        module._process = process
        module._start_queue_workers()
        self.assertTrue(module._enqueue("https://youtu.be/1", None, None))
        await started.wait()

        module.config["queue_workers"] = 1
        module._start_queue_workers()
        await asyncio.sleep(0)
        release.set()
        await module._queue.join()

        self.assertEqual(finished, ["https://youtu.be/1"])
        await asyncio.sleep(0)
        self.assertEqual(len([t for t in module._worker_tasks if not t.done()]), 1)
        for task in module._worker_tasks:
            task.cancel()

    async def test_worker_runs_the_real_process_signature(self):
        module = _module(queue_workers=1)
        module._queue = asyncio.Queue()
        calls = []

        async def download(url, base, status, audio):
            calls.append((url, status, audio))
            return None

        module._download = download
        module._try_direct = unittest.mock.AsyncMock(return_value=None)
        status = types.SimpleNamespace(
            edit=unittest.mock.AsyncMock(), delete=unittest.mock.AsyncMock()
        )
        message = types.SimpleNamespace(chat_id=-1, id=1, client=None)
        module._start_queue_workers()
        with tempfile.TemporaryDirectory() as directory:
            original_cwd = os.getcwd()
            os.chdir(directory)
            try:
                with unittest.mock.patch.object(vdlt.asyncio, "sleep", unittest.mock.AsyncMock()):
                    module._enqueue("https://soundcloud.com/a/b", message, status)
                    await module._queue.join()
            finally:
                os.chdir(original_cwd)
        for task in module._worker_tasks:
            task.cancel()

        # Music links are always audio; the status message reaches _download.
        self.assertEqual(calls, [("https://soundcloud.com/a/b", status, True)])
        self.assertEqual(module._stats["err"], 1)

    async def test_queue_limit_and_cancel(self):
        module = _module(queue_max=2)
        module._queue = asyncio.Queue()
        statuses = [types.SimpleNamespace(edit=unittest.mock.AsyncMock()) for _ in range(3)]
        self.assertTrue(module._enqueue("u1", None, statuses[0]))
        self.assertTrue(module._enqueue("u2", None, statuses[1]))
        self.assertFalse(module._enqueue("u3", None, statuses[2]))

        dropped = await module._drain_queue("cancelled")

        self.assertEqual(dropped, 2)
        statuses[0].edit.assert_awaited_once_with("cancelled")
        self.assertTrue(module._queue.empty())

    async def test_invalid_setting_is_rejected_before_it_is_stored(self):
        module = _module()
        await module.vdlset(types.SimpleNamespace(args="queue_max 0"))
        self.assertEqual(module.config["queue_max"], 5)
        self.assertIn("допустимо", vdlt.utils.answer.await_args.args[1])

        await module.vdlset(types.SimpleNamespace(args="playlist on"))
        self.assertTrue(module.config["playlist_enabled"])
        await module.vdlset(types.SimpleNamespace(args="links 5"))
        self.assertEqual(module.config["max_links"], 5)

    def test_cooldown_is_tracked_per_sender(self):
        module = _module(cooldown=60)
        module._mark_download(1)
        self.assertGreater(module._cooldown_left(1), 0)
        self.assertEqual(module._cooldown_left(2), 0)

    def test_stats_survive_restart(self):
        module = _module()
        module._stats["ok"] = 4
        module._stats["platforms"]["YouTube"] = 3
        module._save_stats()

        restarted = _module()
        restarted.storage.data = module.storage.data
        restarted._load_stats()

        self.assertEqual(restarted._stats["ok"], 4)
        self.assertEqual(restarted._stats["platforms"]["YouTube"], 3)
        restarted._stats["platforms"]["New"] += 1  # still a defaultdict

    async def test_forced_ytdlp_update_is_rate_limited(self):
        module = _module()
        calls = []
        module._pip_install_sync = lambda packages, upgrade: calls.append(packages) or (True, "ok")

        self.assertTrue((await module._auto_update_ytdlp(force=True))[0])
        self.assertFalse((await module._auto_update_ytdlp(force=True))[0])
        self.assertTrue((await module._auto_update_ytdlp(force=True, manual=True))[0])
        self.assertEqual(len(calls), 2)
        self.assertEqual((await module._auto_update_ytdlp())[1], "recent")


class MediaCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _install_utils()

    def _message(self, client):
        return types.SimpleNamespace(client=client, chat_id=-1, id=10)

    async def test_repeated_link_is_resent_from_telegram_without_download(self):
        module = _module()
        stored = [types.SimpleNamespace(id=5, media="video-media")]
        client = types.SimpleNamespace(
            get_messages=unittest.mock.AsyncMock(return_value=stored),
            send_file=unittest.mock.AsyncMock(return_value=types.SimpleNamespace(id=6)),
        )
        module._cache_put("https://youtu.be/a", False, -1, stored, "cap")

        self.assertTrue(await module._send_cached(self._message(client), "https://youtu.be/a", False))
        client.send_file.assert_awaited_once()
        self.assertEqual(client.send_file.await_args.args[1], "video-media")
        # Audio mode and a different quality are separate cache entries.
        self.assertFalse(await module._send_cached(self._message(client), "https://youtu.be/a", True))

    async def test_deleted_cached_media_falls_back_and_is_forgotten(self):
        module = _module()
        module._cache_put("u", False, -1, [types.SimpleNamespace(id=5)], "cap")
        client = types.SimpleNamespace(
            get_messages=unittest.mock.AsyncMock(return_value=[None]),
            send_file=unittest.mock.AsyncMock(),
        )

        self.assertFalse(await module._send_cached(self._message(client), "u", False))
        self.assertEqual(module.get("media_cache"), {})

    def test_cache_is_disabled_with_auto_delete_and_expires(self):
        module = _module(auto_delete=30)
        module._cache_put("u", False, -1, [types.SimpleNamespace(id=5)], "cap")
        self.assertIsNone(module.get("media_cache"))

        module = _module(cache_hours=1)
        module._cache_put("u", False, -1, [types.SimpleNamespace(id=5)], "cap")
        entry = module.get("media_cache")[module._cache_key("u", False)]
        entry["ts"] -= 7200
        self.assertIsNone(module._cache_get("u", False))


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _install_utils()

    async def test_process_downloads_into_a_private_workdir_and_removes_it(self):
        module = _module()
        with tempfile.TemporaryDirectory() as directory:
            original_cwd = os.getcwd()
            os.chdir(directory)
            try:
                seen = {}

                async def download(url, base, status, audio):
                    seen["base"] = base
                    path = base + ".jpg"
                    pathlib.Path(path).write_bytes(b"x")
                    return [path]

                async def send_album(message, paths, caption):
                    return [types.SimpleNamespace(id=7)]

                module._download = download
                module._send_album = send_album
                module._notify = unittest.mock.AsyncMock()
                status = types.SimpleNamespace(
                    edit=unittest.mock.AsyncMock(), delete=unittest.mock.AsyncMock()
                )
                message = types.SimpleNamespace(chat_id=-1, id=1, client=None)

                await module._process("https://x.com/a/status/1", message, status)

                workdir = os.path.dirname(seen["base"])
                self.assertEqual(
                    os.path.dirname(workdir), os.path.join(directory, vdlt.WORK_DIR_NAME)
                )
                self.assertFalse(os.path.exists(workdir))
                self.assertEqual(module._stats["ok"], 1)
                self.assertEqual(module._stats["photos"], 1)
                self.assertEqual(module.get("stats")["ok"], 1)
                self.assertIn(module._cache_key("https://x.com/a/status/1", False),
                              module.get("media_cache"))
            finally:
                os.chdir(original_cwd)

    async def test_transcript_text_is_escaped(self):
        module = _module()
        module._get_transcript = unittest.mock.AsyncMock(return_value=("A & B", "1 <b>2</b>"))
        status = types.SimpleNamespace(edit=unittest.mock.AsyncMock())
        vdlt.utils.answer = unittest.mock.AsyncMock(return_value=status)
        module._normalize = lambda url: url

        await module.vdlt(types.SimpleNamespace(args="https://youtu.be/a"))

        rendered = status.edit.await_args.args[0]
        self.assertIn("A &amp; B", rendered)
        self.assertIn("1 &lt;b&gt;2&lt;/b&gt;", rendered)


class InstagramChainTests(unittest.IsolatedAsyncioTestCase):
    async def test_rate_limited_instagram_falls_through_to_embed(self):
        module = _module()
        calls = []

        def step(name, value=None):
            async def run(*args, **kwargs):
                calls.append(name)
                return value
            return run

        module._dl_instagram_ytdlp = step("ytdlp")
        module._dl_instagram_instaloader = step("instaloader")
        module._dl_instagram_embed = step("embed", ["clip.mp4"])
        module._dl_gallery_dl = step("gallery")
        module._dl_cobalt = step("cobalt")

        result = await module._download(
            "https://www.instagram.com/reel/abc", "b", None, False
        )
        self.assertEqual(result, ["clip.mp4"])
        # Public posts come from the embed page without touching the session.
        self.assertEqual(calls, ["embed"])

    async def test_logged_in_tools_follow_a_failed_embed(self):
        module = _module()
        calls = []

        def step(name, value=None):
            async def run(*args, **kwargs):
                calls.append(name)
                return value
            return run

        module._dl_instagram_embed = step("embed")
        module._dl_instagram_ytdlp = step("ytdlp", ["clip.mp4"])
        module._dl_instagram_instaloader = step("instaloader")
        result = await module._download(
            "https://www.instagram.com/reel/abc", "b", None, False
        )
        self.assertEqual(result, ["clip.mp4"])
        self.assertEqual(calls, ["embed", "ytdlp"])

    async def test_cobalt_is_the_last_instagram_fallback(self):
        module = _module()
        for name in ("_dl_instagram_ytdlp", "_dl_instagram_instaloader",
                     "_dl_instagram_embed", "_dl_gallery_dl"):
            setattr(module, name, unittest.mock.AsyncMock(return_value=None))
        module._dl_cobalt = unittest.mock.AsyncMock(return_value=["c.mp4"])
        result = await module._download(
            "https://www.instagram.com/reel/abc", "b", None, False
        )
        self.assertEqual(result, ["c.mp4"])


class InstagramAuthTests(unittest.IsolatedAsyncioTestCase):
    def test_refusals_are_classified_as_auth(self):
        for message in (
            'JSON Query to graphql/query: Expecting value: line 1 column 1 (char 0)',
            '401 Unauthorized - "Please wait a few minutes before you try again."',
            '[instagram][error] HTTP redirect to home page (https://www.instagram.com/)',
        ):
            self.assertTrue(vdlt._is_instagram_auth_error(message), message)
        self.assertFalse(vdlt._is_instagram_auth_error("ffmpeg not found"))

    async def test_refused_instagram_reports_auth_required(self):
        module = _module()

        async def refused(*args):
            args[-1].append("x")
            return None

        module._dl_instagram_ytdlp = refused
        module._dl_instagram_instaloader = refused
        module._dl_instagram_embed = refused
        module._dl_gallery_dl = refused
        module._dl_cobalt = unittest.mock.AsyncMock(return_value=None)
        result = await module._download(
            "https://www.instagram.com/reel/abc", "b", None, False
        )
        self.assertEqual(result, "AUTH_REQUIRED")
        self.assertIn("cookies", vdlt.VideoDownloaderMod.strings["err_instagram_auth"])


class InstagramSessionTests(unittest.TestCase):
    def _write(self, folder, *lines):
        path = os.path.join(folder, "cookies.txt")
        with open(path, "w") as f:
            f.write("# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n")
        return path

    def test_session_cookie_is_detected(self):
        future = str(int(time.time()) + 86400)
        with tempfile.TemporaryDirectory() as folder:
            ok = self._write(folder, f"#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t{future}\tsessionid\t1%3Aabc")
            self.assertEqual(vdlt._ig_session_status(ok), "ok")
            missing = self._write(folder, f".instagram.com\tTRUE\t/\tTRUE\t{future}\tcsrftoken\tx")
            self.assertEqual(vdlt._ig_session_status(missing), "missing")
            old = self._write(folder, ".instagram.com\tTRUE\t/\tTRUE\t1000\tsessionid\tx")
            self.assertEqual(vdlt._ig_session_status(old), "expired")

    def test_private_copy_protects_shared_file(self):
        with tempfile.TemporaryDirectory() as folder:
            shared = self._write(folder, ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tx")
            copy = vdlt._private_cookie_copy(shared, os.path.join(folder, "task"))
            self.assertNotEqual(copy, shared)
            with open(copy, "w") as f:
                f.write("")
            self.assertEqual(vdlt._ig_session_status(shared), "ok")


class InstagramStealthTests(unittest.IsolatedAsyncioTestCase):
    LINE = "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t{exp}\t{name}\t{value}"

    def _cookies(self, folder, name, **values):
        exp = int(time.time()) + 86400
        lines = ["# Netscape HTTP Cookie File", ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tyt"]
        lines += [self.LINE.format(exp=exp, name=k, value=v) for k, v in values.items()]
        path = os.path.join(folder, name)
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path

    def test_user_agent_follows_firefox_profile(self):
        with tempfile.TemporaryDirectory() as profile:
            with open(os.path.join(profile, "compatibility.ini"), "w") as f:
                f.write("[Compatibility]\nLastVersion=146.0.1_20261201/20261201\n"
                        "LastPlatformDir=/usr/lib/firefox\n")
            self.assertEqual(
                vdlt._firefox_user_agent(profile),
                "Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0",
            )
            module = _module(firefox_profile=profile)
            self.assertIn("Firefox/146.0", module._ig_user_agent())
            module.config["browser_user_agent"] = "Custom/1.0"
            self.assertEqual(module._ig_user_agent(), "Custom/1.0")
        self.assertIsNone(vdlt._firefox_user_agent("/nonexistent"))

    def test_refused_session_rests_without_cookies(self):
        with tempfile.TemporaryDirectory() as folder:
            shared = self._cookies(folder, "cookies.txt", sessionid="s1")
            module = _module(cookies_file=shared, session_cooldown=30)
            base = os.path.join(folder, "task", "b")
            self.assertIsNotNone(module._instagram_cookies("https://www.instagram.com/reel/x", base))
            module._ig_session_refused("yt-dlp")
            self.assertGreater(module._ig_cooldown_left(), 29 * 60)
            self.assertIsNone(module._instagram_cookies("https://www.instagram.com/reel/x", base))
            module.config["session_cooldown"] = 0
            module._session_cooldowns = {}
            module._ig_session_refused("yt-dlp")
            self.assertEqual(module._ig_cooldown_left(), 0)

    def test_refreshed_cookies_are_saved_but_logout_is_not(self):
        with tempfile.TemporaryDirectory() as folder:
            shared = self._cookies(folder, "cookies.txt", sessionid="s1", rur="old")
            copy = self._cookies(folder, "copy.txt", sessionid="s2", rur="new", csrftoken="c")
            self.assertTrue(vdlt._ig_merge_cookies_back(copy, shared))
            text = open(shared).read()
            self.assertIn("\tsessionid\ts2", text)
            self.assertIn("\trur\tnew", text)
            self.assertIn("\tcsrftoken\tc", text)
            self.assertIn("\tSID\tyt", text)
            self.assertNotIn("\trur\told", text)
            logged_out = self._cookies(folder, "out.txt", rur="x")
            self.assertFalse(vdlt._ig_merge_cookies_back(logged_out, shared))
            self.assertIn("\tsessionid\ts2", open(shared).read())

    async def test_requests_are_spaced_out(self):
        module = _module(ig_min_interval=5)
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        with unittest.mock.patch.object(vdlt.asyncio, "sleep", fake_sleep):
            await module._ig_pace()
            await module._ig_pace()
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 4.5)


class SessionGuardTests(unittest.IsolatedAsyncioTestCase):
    def _cookies(self, folder, **values):
        exp = int(time.time()) + 86400
        lines = ["# Netscape HTTP Cookie File", ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tyt"]
        lines += [f".x.com\tTRUE\t/\tTRUE\t{exp}\t{k}\t{v}" for k, v in values.items()]
        path = os.path.join(folder, "cookies.txt")
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path

    def _module(self, folder, **config):
        module = _module(cookies_file=self._cookies(folder, auth_token="a", ct0="old"), **config)
        module._work_root = lambda: folder
        return module

    def test_refreshed_x_cookies_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            module = self._module(folder)
            shared = module.config["cookies_file"]
            copy = module._session_cookies("https://x.com/a/status/1")
            self.assertNotEqual(copy, shared)
            with open(copy) as f:
                text = f.read().replace("ct0\told", "ct0\tnew")
            with open(copy, "w") as f:
                f.write(text)
            module._session_done(copy)
            self.assertFalse(os.path.exists(copy))
            self.assertIn("ct0\tnew", open(shared).read())

    def test_logout_answer_does_not_wipe_shared_cookies(self):
        with tempfile.TemporaryDirectory() as folder:
            module = self._module(folder)
            shared = module.config["cookies_file"]
            copy = module._session_cookies("https://x.com/a/status/1")
            with open(copy, "w") as f:
                f.write("# Netscape HTTP Cookie File\n")
            module._session_done(copy)
            self.assertIn("auth_token\ta", open(shared).read())

    def test_block_rests_the_session_of_that_site_only(self):
        with tempfile.TemporaryDirectory() as folder:
            module = self._module(folder, session_cooldown=30)
            copy = module._session_cookies("https://x.com/a/status/1")
            module._session_done(copy, "HTTP Error 429: Too Many Requests", "yt-dlp")
            self.assertIsNone(module._session_cookies("https://x.com/a/status/2"))
            self.assertGreater(module._session_rest_left("X/Twitter"), 0)
            self.assertEqual(module._session_rest_left("Reddit"), 0)
            module._session_refused("YouTube", "yt-dlp")
            self.assertEqual(module._session_rest_left("YouTube"), 0)

    def test_browser_headers_skip_youtube_and_anonymous(self):
        with tempfile.TemporaryDirectory() as folder:
            module = self._module(folder, browser_user_agent="UA/1")
            self.assertEqual(module._session_headers("https://x.com/a", "c"), {"User-Agent": "UA/1"})
            self.assertEqual(module._session_headers("https://x.com/a", None), {})
            self.assertEqual(module._session_headers("https://youtu.be/a", "c"), {})

    def test_session_block_markers(self):
        self.assertTrue(vdlt._is_session_block("HTTP Error 429: Too Many Requests"))
        self.assertTrue(vdlt._is_session_block("Could not authenticate you"))
        self.assertFalse(vdlt._is_session_block("ffmpeg exited with code 1"))


class MediaInfoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _install_utils()

    def test_info_text_is_escaped_and_lists_qualities(self):
        module = _module()
        text = module._media_info_text("https://youtu.be/a", {
            "title": "<Live> & more", "uploader": "Me", "duration": 3725,
            "view_count": 1234567,
            "formats": [
                {"height": 360, "vcodec": "avc1", "filesize": 10 * 1024 * 1024},
                {"height": 1080, "vcodec": "avc1", "filesize_approx": 200 * 1024 * 1024},
                {"height": None, "vcodec": "none"},
            ],
        })
        self.assertIn("&lt;Live&gt; &amp; more", text)
        self.assertIn("1:02:05", text)
        self.assertIn("360p, 1080p", text)
        self.assertIn("200 МБ", text)
        self.assertIn("1 234 567", text)

    def test_source_link_is_optional_and_escaped(self):
        module = _module()
        self.assertEqual(module._source_suffix("https://x.com/a?b=1&c=2", "X/Twitter"), "")
        module.config["source_link"] = True
        suffix = module._source_suffix("https://x.com/a?b=1&c=2", "X/Twitter")
        self.assertIn('href="https://x.com/a?b=1&amp;c=2"', suffix)
        self.assertIn("X/Twitter", suffix)


class _FakeBrowser:
    """The part of VoiceChat's BrowserSession that VideoDownloader uses."""

    def __init__(self, cookie_file, logged_in=True, age=3600):
        self.cookie_file = cookie_file
        self.configured = True
        self.lock = asyncio.Lock()
        self.logged_in = logged_in
        self._age = age
        self.refreshes = 0

    def has_session(self):
        return self.logged_in and os.path.isfile(self.cookie_file)

    def age(self):
        return self._age

    async def refresh(self):
        self.refreshes += 1
        self._age = 0

    def record_error(self, error):
        pass


def _voicechat(browser, enabled=True):
    return types.SimpleNamespace(_browser=browser, _browser_enabled=lambda: enabled)


class VoiceChatSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _install_utils()
        self.directory = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.directory.name)
        self.session = os.path.join(self.directory.name, "vc_cookies.txt")
        pathlib.Path(self.session).write_text(
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tv\n"
        )
        self.own = os.path.join(self.directory.name, "own.txt")
        pathlib.Path(self.own).write_text(
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tmine\n"
            ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tig\n"
        )

    def tearDown(self):
        os.chdir(self.cwd)
        self.directory.cleanup()

    def _module(self, voicechat=None):
        module = _module(cookies_file=self.own, firefox_profile="", browser_user="")
        module.lookup = lambda name: voicechat if name == "VoiceChat" else None
        return module

    def test_youtube_uses_a_copy_of_the_voicechat_session(self):
        module = self._module(_voicechat(_FakeBrowser(self.session)))
        first = module._download_cookies("https://youtu.be/x")
        second = module._download_cookies("https://youtu.be/x")
        self.assertNotIn(first, (self.session, self.own))
        self.assertNotEqual(first, second)
        self.assertEqual(pathlib.Path(first).read_text(), pathlib.Path(self.session).read_text())
        # Other sites and VoiceChat's own lookup keep the module's file.
        self.assertEqual(module._download_cookies("https://instagram.com/p/x"), self.own)
        self.assertEqual(module._cookies_for("https://youtu.be/x"), self.own)

    def test_own_cookies_without_a_voicechat_session(self):
        for voicechat in (
            None,
            _voicechat(_FakeBrowser(self.session), enabled=False),
            _voicechat(_FakeBrowser(self.session, logged_in=False)),
        ):
            module = self._module(voicechat)
            self.assertEqual(module._download_cookies("https://youtu.be/x"), self.own)

    def test_old_session_copies_are_removed(self):
        module = self._module(_voicechat(_FakeBrowser(self.session)))
        old = module._download_cookies("https://youtu.be/x")
        stale = time.time() - vdlt.VOICECHAT_COOKIE_TTL - 10
        os.utime(old, (stale, stale))
        module._download_cookies("https://youtu.be/x")
        self.assertFalse(os.path.exists(old))

    async def test_bot_check_renews_voicechat_session_instead_of_firefox(self):
        browser = _FakeBrowser(self.session)
        module = self._module(_voicechat(browser))
        module._refresh_firefox_cookies_sync = unittest.mock.Mock(return_value=True)
        seen = []

        def cli(url, base, audio, browser_retry=False):
            seen.append((module._youtube_cookie_candidates(url)[0][0], browser_retry))
            return ["video.mp4"]

        module._run_ytdlp_cli_sync = cli
        result = await module._dl_with_refreshed_browser("https://youtu.be/x", "b", False)

        self.assertEqual(result, ["video.mp4"])
        self.assertEqual(browser.refreshes, 1)
        module._refresh_firefox_cookies_sync.assert_not_called()
        cookies, browser_retry = seen[0]
        self.assertFalse(browser_retry)
        self.assertIn("voicechat_cookies", cookies)

    async def test_fresh_session_is_not_renewed_again(self):
        browser = _FakeBrowser(self.session, age=10)
        module = self._module(_voicechat(browser))
        module._run_ytdlp_cli_sync = unittest.mock.Mock()
        self.assertIsNone(
            await module._dl_with_refreshed_browser("https://youtu.be/x", "b", False)
        )
        self.assertEqual(browser.refreshes, 0)
        module._run_ytdlp_cli_sync.assert_not_called()

    async def test_running_refresh_is_awaited_not_repeated(self):
        browser = _FakeBrowser(self.session)
        module = self._module(_voicechat(browser))
        await browser.lock.acquire()
        waiting = asyncio.ensure_future(module._refresh_voicechat_session(browser))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        browser.lock.release()
        self.assertTrue(await waiting)
        self.assertEqual(browser.refreshes, 0)

    def _accounts(self, module, *others):
        """Put ``module`` on account 1 and the given VoiceChats on 2, 3…"""
        own = types.SimpleNamespace()
        clients = [types.SimpleNamespace(tg_id=1, loader=own)]
        for number, voicechat in enumerate(others, 2):
            loader = types.SimpleNamespace(
                lookup=lambda name, vc=voicechat: vc if name == "VoiceChat" else False
            )
            clients.append(types.SimpleNamespace(tg_id=number, loader=loader))
        own.allclients = clients
        module.allmodules = own

    def test_voicechat_on_another_account_is_used(self):
        browser = _FakeBrowser(self.session)
        module = self._module()
        self._accounts(module, None, _voicechat(browser))
        self.assertIs(module._voicechat_browser(), browser)
        cookies = module._download_cookies("https://youtu.be/x")
        self.assertIn("voicechat_cookies", cookies)
        self.assertIn("<code>3</code>", module._voicechat_status())

    def test_this_account_and_logged_in_sessions_win(self):
        local = _FakeBrowser(self.session)
        other = _FakeBrowser(self.session)
        module = self._module(_voicechat(local))
        self._accounts(module, _voicechat(other))
        self.assertIs(module._voicechat_browser(), local)
        self.assertNotIn("<code>", module._voicechat_status())

        local.logged_in = False
        self.assertIs(module._voicechat_browser(), other)

    async def test_other_sites_still_use_firefox(self):
        module = self._module(_voicechat(_FakeBrowser(self.session)))
        module._refresh_firefox_cookies_sync = unittest.mock.Mock(return_value=False)
        result = await module._dl_with_refreshed_browser(
            "https://instagram.com/p/x", "b", False
        )
        self.assertIsNone(result)
        module._refresh_firefox_cookies_sync.assert_called_once()


SPOTIFY_PAGE = """<html><head>
<title>Never Gonna Give You Up - song and lyrics by Rick Astley | Spotify</title>
<meta property="og:title" content="Never Gonna Give You Up"/>
<meta property="og:description" content="Listen to Never Gonna Give You Up on Spotify. Song \u00b7 Rick Astley \u00b7 1987"/>
<meta name="music:duration" content="213"/>
<meta name="music:musician_description" content="Rick Astley"/>
</head></html>"""


class SpotifyTests(unittest.IsolatedAsyncioTestCase):
    def test_track_info_reads_artist_and_duration(self):
        self.assertEqual(
            vdlt._spotify_track_info(SPOTIFY_PAGE),
            {"title": "Never Gonna Give You Up", "artist": "Rick Astley", "duration": 213},
        )

    def test_artist_from_current_description_format(self):
        page = (
            '<meta property="og:title" content="Track"/>'
            '<meta property="og:description" content="Listen to Track on Spotify. Song \u00b7 Some Band \u00b7 2021"/>'
        )
        self.assertEqual(vdlt._spotify_track_metadata(page), ("Track", "Some Band"))
        legacy = (
            '<meta property="og:title" content="Track"/>'
            '<meta property="og:description" content="Some Band \u00b7 Song \u00b7 2021"/>'
        )
        self.assertEqual(vdlt._spotify_track_metadata(legacy), ("Track", "Some Band"))

    def test_youtube_search_gets_youtube_cookies(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module.config = {"yt_cookies_mode": "auto"}
        module._voicechat_cookies = lambda: "/vc/cookies.txt"
        module._cookies_for = lambda url: None
        self.assertTrue(vdlt._is_youtube_search("ytsearch8:a - b"))
        self.assertFalse(vdlt._is_youtube_search("https://example.com/ytsearch1:x"))
        self.assertEqual(
            module._youtube_cookie_candidates("ytsearch1:artist - title"),
            [("/vc/cookies.txt", False, "cookies")],
        )
        module._voicechat_cookies = lambda: None
        seen = []
        module._cookies_for = lambda url: seen.append(url) or "/c.txt"
        self.assertEqual(module._download_cookies("ytsearch1:x"), "/c.txt")
        self.assertEqual(seen, ["https://www.youtube.com/"])

    def test_track_search_filters_by_duration_then_falls_back(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module._spotify_public_info_sync = lambda url: {
            "title": "Song", "artist": "Band", "duration": 200,
        }
        calls = []

        def cli(query, base, audio, extra_args=None):
            calls.append((query, extra_args))
            return None if len(calls) == 1 else ["/out.mp3"]

        module._run_ytdlp_cli_sync = cli
        result = module._run_spotify_track_search_sync("https://open.spotify.com/track/x", "/w/b")
        self.assertEqual(result, ["/out.mp3"])
        self.assertEqual(calls[0][0], "ytsearch8:Band - Song")
        self.assertIn("duration >= 190 & duration <= 210", calls[0][1])
        self.assertEqual(calls[1], ("ytsearch1:Band - Song audio", None))

    async def test_bot_check_renews_voicechat_session_and_retries(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        module.config = {"yt_cookies_mode": "auto"}
        module.strings = lambda key: key
        status = types.SimpleNamespace(edit=unittest.mock.AsyncMock())

        async def run_sync(func, *args):
            return func(*args)

        vdlt.utils.run_sync = run_sync
        module._run_songlink_music_sync = lambda url, base: None
        results = iter(["AUTH_REQUIRED", ["/ok.mp3"]])
        module._run_spotify_track_search_sync = lambda url, base: next(results)
        module._run_spotdl_sync = unittest.mock.Mock()
        browser = object()
        module._voicechat_browser = lambda: browser
        module._refresh_voicechat_session = unittest.mock.AsyncMock(return_value=True)

        result = await module._dl_spotify(
            "https://open.spotify.com/track/x", "/w/b", status
        )
        self.assertEqual(result, ["/ok.mp3"])
        module._refresh_voicechat_session.assert_awaited_once_with(browser)
        module._run_spotdl_sync.assert_not_called()


class MusicDetectionTests(unittest.TestCase):
    def test_youtube_music_link_keeps_its_host(self):
        url = vdlt._normalize_youtube_url(
            "https://music.youtube.com/watch?v=lSem5UCAkDc&si=abc"
        )
        self.assertEqual(url, "https://music.youtube.com/watch?v=lSem5UCAkDc")
        self.assertTrue(vdlt._is_music_url(url))
        self.assertTrue(vdlt._is_youtube_url(url))
        self.assertEqual(
            vdlt._normalize_youtube_url("https://youtube.com/watch?v=x&si=1"),
            "https://www.youtube.com/watch?v=x",
        )

    def test_clean_audio_tags(self):
        self.assertEqual(
            vdlt._clean_audio_tags("Song - Remastered", "QARPA - Topic", "Album"),
            ("Song - Remastered", "QARPA"),
        )
        self.assertEqual(
            vdlt._clean_audio_tags("Rick Astley - Never Gonna Give You Up (Official Music Video)", "RickAstleyVEVO"),
            ("Never Gonna Give You Up", "Rick Astley"),
        )
        self.assertEqual(vdlt._clean_audio_tags("Just a title", "Channel"), ("Just a title", "Channel"))

    def test_topic_channel_is_detected_as_music(self):
        module = object.__new__(vdlt.VideoDownloaderMod)
        responses = {"QARPA - Topic": True, "Some Vlogger": False}
        for author, expected in responses.items():
            module._music_probe_cache = {}
            fake = types.SimpleNamespace(
                status_code=200, json=lambda author=author: {"author_name": author}
            )
            with unittest.mock.patch.object(vdlt, "_safe_requests_get", return_value=fake):
                self.assertEqual(
                    module._is_youtube_music_track_sync("https://www.youtube.com/watch?v=x"),
                    expected,
                )
        with unittest.mock.patch.object(vdlt, "_safe_requests_get") as probe:
            self.assertFalse(module._is_youtube_music_track_sync("https://vimeo.com/1"))
            self.assertFalse(module._is_youtube_music_track_sync(
                "https://www.youtube.com/watch?v=x&list=PL1"
            ))
            probe.assert_not_called()

    def test_audio_attribute_prefers_known_tags(self):
        class Attr:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        vdlt.sys.modules["telethon.tl.types"].DocumentAttributeAudio = Attr
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "media_cli_abc.mp3")
            pathlib.Path(path).write_bytes(b"x")
            with unittest.mock.patch.object(vdlt.shutil, "which", return_value=None):
                attr = vdlt._telegram_audio_attribute(path, "Never Gonna", "Rick Astley")
                self.assertEqual((attr.title, attr.performer), ("Never Gonna", "Rick Astley"))
                module = object.__new__(vdlt.VideoDownloaderMod)
                module._tag_audio([path], "T", "P")
                self.assertEqual(module._audio_tags[os.path.abspath(path)], ("T", "P"))


if __name__ == "__main__":
    unittest.main()
