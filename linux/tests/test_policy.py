#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Автотесты для MAX Web Desktop (не требуют установленного WebKit2GTK).

Запуск: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent


def load_app_module(tmp: Path):
    """Загружает main.py с заглушками gi.repository и временными XDG-путями."""
    data_dir = tmp / "data"
    config_dir = tmp / "config"
    data_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)

    gi = types.ModuleType("gi")
    gi.require_version = lambda *args, **kwargs: None
    repo = types.ModuleType("gi.repository")

    class _Dummy:
        pass

    repo.Gtk = types.SimpleNamespace(
        Application=_Dummy,
        ApplicationWindow=_Dummy,
        Settings=_Dummy,
        CssProvider=_Dummy,
        StyleContext=_Dummy,
        Spinner=_Dummy,
        Overlay=_Dummy,
        Box=_Dummy,
        Label=_Dummy,
        Button=_Dummy,
        Image=_Dummy,
        MessageDialog=_Dummy,
        AccelGroup=_Dummy,
    )
    repo.GLib = types.SimpleNamespace(
        get_user_data_dir=lambda: str(data_dir),
        get_user_config_dir=lambda: str(config_dir),
    )
    repo.Gdk = types.ModuleType("Gdk")
    repo.Gio = types.ModuleType("Gio")
    repo.WebKit2 = types.ModuleType("WebKit2")
    gi.repository = repo
    sys.modules["gi"] = gi
    sys.modules["gi.repository"] = repo

    spec = importlib.util.spec_from_file_location("max_main_under_test",
                                                  PROJECT_DIR / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="max-test-"))
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.m = load_app_module(self._tmp)


class NavigationPolicyTests(BaseCase):
    def test_allowed_hosts(self):
        for uri in (
            "https://web.max.ru/",
            "https://web.max.ru",
            "https://web.max.ru/chats/123?x=1#hash",
            "https://max.ru/",
            "https://www.max.ru/download",
            "https://WEB.MAX.RU/upper",
            "https://web.max.ru:443/",
        ):
            with self.subTest(uri=uri):
                self.assertTrue(self.m.is_allowed_navigation(uri))

    def test_blocked_navigation(self):
        for uri in (
            "http://web.max.ru/",
            "https://web.max.ru.evil.com/",
            "https://evil.web.max.ru/",
            "https://evil.com/",
            "https://web.max.ru:444/",
            "https://user:pass@web.max.ru/",
            "https://web.max.ru@evil.com/",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "ms-msdt:/id PCWDiagnostic",
            "about:blank",
            "blob:https://web.max.ru/123",
            "ftp://web.max.ru/",
            "",
            "not a uri",
            "https://web.max.ru/\nSet-Cookie: x=1",
        ):
            with self.subTest(uri=uri):
                self.assertFalse(self.m.is_allowed_navigation(uri))

    def test_trusted_permission_origin_only_web_max_ru(self):
        self.assertTrue(self.m.is_trusted_permission_origin("https://web.max.ru/"))
        self.assertTrue(self.m.is_trusted_permission_origin("https://web.max.ru/chats"))
        for uri in (
            "https://max.ru/",
            "https://www.max.ru/",
            "http://web.max.ru/",
            "https://web.max.ru.evil.com/",
            "https://web.max.ru:444/",
            "https://user@web.max.ru/",
            "file:///tmp/x",
            "",
        ):
            with self.subTest(uri=uri):
                self.assertFalse(self.m.is_trusted_permission_origin(uri))

    def test_openable_external(self):
        for uri in (
            "https://example.com/",
            "http://example.com/path?q=1",
            "mailto:?subject=Hi",
            "mailto:user@example.com",
            "tel:+123456789",
        ):
            with self.subTest(uri=uri):
                self.assertTrue(self.m.is_openable_external(uri))
        for uri in (
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,x",
            "vbscript:x",
            "ms-msdt:x",
            "about:blank",
            "https://user:pass@example.com/",
            "mailto:",
            "tel:",
            "",
        ):
            with self.subTest(uri=uri):
                self.assertFalse(self.m.is_openable_external(uri))

    def test_open_external_rejects_blocked_scheme(self):
        with mock.patch.object(self.m.subprocess, "Popen") as popen:
            err = self.m.open_external("file:///etc/passwd")
            self.assertIsNotNone(err)
            popen.assert_not_called()

    def test_open_external_requires_xdg_open(self):
        with mock.patch.object(self.m.shutil, "which", return_value=None):
            err = self.m.open_external("https://example.com/")
            self.assertIn("xdg-open", err)

    def test_open_external_launches_xdg_open(self):
        with mock.patch.object(self.m.shutil, "which",
                               return_value="/usr/bin/xdg-open"), \
             mock.patch.object(self.m.subprocess, "Popen") as popen:
            err = self.m.open_external("https://example.com/a?b=1")
            self.assertIsNone(err)
            popen.assert_called_once()
            args, kwargs = popen.call_args
            self.assertEqual(args[0], ["/usr/bin/xdg-open",
                                       "https://example.com/a?b=1"])
            self.assertTrue(kwargs.get("start_new_session"))


class StateAndDesktopTests(BaseCase):
    def test_state_int(self):
        self.assertEqual(self.m._state_int("1200", 10, 100, 2000), 1200)
        self.assertEqual(self.m._state_int(None, 10, 100, 2000), 10)
        self.assertEqual(self.m._state_int("bad", 10, 100, 2000), 10)
        self.assertEqual(self.m._state_int(50, 10, 100, 2000), 100)
        self.assertEqual(self.m._state_int(99999, 10, 100, 2000), 2000)

    def test_desktop_quote(self):
        self.assertEqual(self.m._desktop_quote("a b"), '"a b"')
        self.assertEqual(self.m._desktop_quote('a"b'), '"a\\"b"')

    def test_window_state_roundtrip(self):
        self.m.save_window_state({"x": 10, "y": 20, "width": 1000,
                                  "height": 700, "maximized": False})
        state = self.m.load_window_state()
        self.assertEqual(state, {"x": 10, "y": 20, "width": 1000,
                                 "height": 700, "maximized": False})
        self.m.WINDOW_STATE_FILE.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.m.load_window_state(), {})

    def test_desktop_integration_and_icon(self):
        icon_path = self.m.ensure_desktop_integration()
        self.assertIsNotNone(icon_path)
        self.assertTrue(icon_path.is_file())
        desktop = (self._tmp / "data" / "applications" /
                   "max-web-desktop.desktop")
        self.assertTrue(desktop.is_file())
        self.assertTrue(os.access(desktop, os.X_OK))
        text = desktop.read_text(encoding="utf-8")
        self.assertIn("Categories=Network;Chat;", text)
        self.assertIn(f"Icon={icon_path}", text)
        self.assertIn("main.py", text)
        self.assertIn("Terminal=false", text)

    def test_desktop_integration_uses_appimage_path(self):
        appimage = self._tmp / "MAX-Web-Desktop.AppImage"
        appimage.write_bytes(b"#!/bin/sh\n")
        with mock.patch.dict(os.environ, {"APPIMAGE": str(appimage)}):
            self.m.ensure_desktop_integration()
        desktop = (self._tmp / "data" / "applications" /
                   "max-web-desktop.desktop")
        text = desktop.read_text(encoding="utf-8")
        self.assertIn(f'Exec="{appimage}"', text)
        self.assertNotIn("main.py", text)

    def test_load_error_hints(self):
        err = types.SimpleNamespace(message="Could not resolve host")
        self.assertIn("интернет", self.m.describe_load_error(err))
        err = types.SimpleNamespace(message="TLS certificate problem")
        self.assertIn("сертификат", self.m.describe_load_error(err))


class SourceSanityTests(unittest.TestCase):
    def test_every_connected_handler_exists(self):
        import ast
        source = (PROJECT_DIR / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        cls = next(n for n in tree.body
                   if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
        defined = {n.name for n in ast.walk(cls)
                   if isinstance(n, ast.FunctionDef)}
        for n in ast.walk(cls):
            if (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                    and n.value.id == "self" and n.attr.startswith("_on_")):
                self.assertIn(n.attr, defined, n.attr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
