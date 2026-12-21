#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MAX Web Desktop для Linux.

Неофициальный клиент https://web.max.ru на PyGObject + WebKit2GTK.
Порт Windows-приложения https://github.com/Hyndex322/max-web-desktop
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# Зависимости
# ---------------------------------------------------------------------------

try:
    import gi
except ImportError:  # pragma: no cover
    sys.exit(
        "Не найден PyGObject.\n"
        "Arch/CachyOS: sudo pacman -S python-gobject\n"
        "Debian/Ubuntu: sudo apt install python3-gi gir1.2-webkit2-4.1"
    )

# Основная цель — WebKit2GTK 4.0. На современном Arch в official-репозитории
# остался только 4.1 (тот же GTK3-API, но с libsoup3), поэтому поддерживаем оба.
WEBKIT_API = "4.0"
try:
    gi.require_version("WebKit2", "4.0")
except ValueError:
    WEBKIT_API = "4.1"
    try:
        gi.require_version("WebKit2", "4.1")
    except ValueError:
        sys.exit(
            "Не найден WebKit2GTK.\n"
            "Arch/CachyOS: sudo pacman -S webkit2gtk-4.1\n"
            "AUR (именно API 4.0): yay -S webkit2gtk\n"
            "Debian/Ubuntu: sudo apt install gir1.2-webkit2-4.1"
        )

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")

from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2  # noqa: E402

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

APP_ID = "ru.maxweb.desktop"
APP_NAME = "MAX Web Desktop"
APP_SLUG = "max-web-desktop"
START_URL = "https://web.max.ru/"
ALLOWED_HOSTS = frozenset({"web.max.ru", "max.ru", "www.max.ru"})
TRUSTED_PERMISSION_HOSTS = frozenset({"web.max.ru"})
BROWSER_SCHEMES = frozenset({"http", "https"})
SPECIAL_SCHEMES = frozenset({"mailto", "tel"})
BLOCKED_SCHEMES = frozenset(
    {"file", "javascript", "data", "vbscript", "about", "blob", "filesystem"}
)

DATA_HOME = Path(GLib.get_user_data_dir())
CONFIG_HOME = Path(GLib.get_user_config_dir())
APP_DATA_DIR = DATA_HOME / APP_SLUG
WEBVIEW_DATA_DIR = APP_DATA_DIR / "webview2-data"
WEBVIEW_CACHE_DIR = WEBVIEW_DATA_DIR / "cache"
COOKIE_DB = WEBVIEW_DATA_DIR / "cookies.sqlite"
LOG_DIR = APP_DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"
CONFIG_DIR = CONFIG_HOME / APP_SLUG
WINDOW_STATE_FILE = CONFIG_DIR / "window.json"

MIN_WIDTH, MIN_HEIGHT = 720, 520
DEFAULT_WIDTH, DEFAULT_HEIGHT = 1180, 780
ZOOM_MIN, ZOOM_MAX, ZOOM_STEP = 0.5, 3.0, 0.1

ICON_SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#2f6bff"/>
      <stop offset="1" stop-color="#8b5cf6"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="120" fill="url(#g)"/>
  <path d="M136 150c0-19.9 16.1-36 36-36h168c19.9 0 36 16.1 36 36v132c0
           19.9-16.1 36-36 36H236l-64 56c-6.6 5.8-16.9 1.1-16.9-7.7V318c-11.4
           -5.2-19.1-16.7-19.1-30V150z" fill="#fff"/>
  <text x="256" y="255" font-family="Arial, Helvetica, sans-serif"
        font-size="112" font-weight="700" fill="#2f6bff"
        text-anchor="middle">M</text>
</svg>
"""

# JS выполняется после каждой полной загрузки страницы. В WebKitGTK нет
# встроенного менеджера паролей, но дополнительно гасим autocomplete.
PAGE_JS = r"""
(function () {
  try { document.documentElement.style.colorScheme = 'dark'; } catch (e) {}
  try {
    document.querySelectorAll('form, input').forEach(function (el) {
      var t = (el.getAttribute('type') || '').toLowerCase();
      if (el.tagName === 'FORM' || t === 'password' || t === 'text' ||
          t === 'email' || t === 'tel') {
        el.setAttribute('autocomplete', 'off');
      }
    });
  } catch (e) {}
})();
"""

log = logging.getLogger(APP_SLUG)


# ---------------------------------------------------------------------------
# Логирование и мелкие утилиты
# ---------------------------------------------------------------------------

def setup_logging() -> None:
    log.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(formatter)
        log.addHandler(handler)
    except OSError:
        pass
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    log.addHandler(stream)


def _split_uri(uri: str) -> Optional[urllib.parse.SplitResult]:
    if not uri or any(ord(ch) < 32 for ch in uri):
        return None
    try:
        parsed = urllib.parse.urlsplit(uri)
    except ValueError:
        return None
    if not parsed.scheme:
        return None
    return parsed


def _origin(uri: str) -> Optional[str]:
    parsed = _split_uri(uri)
    if parsed is None or parsed.scheme.lower() not in BROWSER_SCHEMES:
        return None
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and port not in (80, 443):
        host = f"{host}:{port}"
    return f"{parsed.scheme.lower()}://{host}"


def safe_origin(uri: str) -> str:
    parsed = _split_uri(uri)
    if parsed is None:
        return "<invalid-uri>"
    scheme = parsed.scheme.lower()
    if scheme in BROWSER_SCHEMES:
        return f"{scheme}://{(parsed.hostname or '').lower()}"
    return f"{scheme}:<redacted>"


def _has_userinfo(parsed: urllib.parse.SplitResult) -> bool:
    return bool(parsed.username or parsed.password)


def _default_port(parsed: urllib.parse.SplitResult) -> bool:
    try:
        return parsed.port in (None, 443)
    except ValueError:
        return False


def is_allowed_navigation(uri: str) -> bool:
    """Разрешена ли загрузка URI в самом окне приложения."""
    parsed = _split_uri(uri)
    if parsed is None:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if _has_userinfo(parsed) or not _default_port(parsed):
        return False
    return (parsed.hostname or "").lower() in ALLOWED_HOSTS


def is_trusted_permission_origin(uri: str) -> bool:
    parsed = _split_uri(uri)
    if parsed is None:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if _has_userinfo(parsed) or not _default_port(parsed):
        return False
    return (parsed.hostname or "").lower() in TRUSTED_PERMISSION_HOSTS


def is_openable_external(uri: str) -> bool:
    """Можно ли передать ссылку системному браузеру/обработчику."""
    parsed = _split_uri(uri)
    if parsed is None:
        return False
    scheme = parsed.scheme.lower()
    if scheme in BROWSER_SCHEMES:
        return bool(parsed.hostname) and not _has_userinfo(parsed)
    if scheme in SPECIAL_SCHEMES:
        return bool(parsed.path or parsed.query or parsed.netloc)
    return False


def open_external(uri: str) -> Optional[str]:
    """Открывает ссылку через xdg-open. Возвращает текст ошибки или None."""
    if not is_openable_external(uri):
        return "Ссылка заблокирована политикой безопасности."
    opener = shutil.which("xdg-open")
    if opener is None:
        return "В системе не найден xdg-open (пакет xdg-utils)."
    try:
        subprocess.Popen(
            [opener, uri],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        log.warning("xdg-open failed: %s", exc)
        return "Не удалось открыть ссылку в системном браузере."
    log.info("Opened external link: %s", safe_origin(uri))
    return None


# ---------------------------------------------------------------------------
# Состояние окна
# ---------------------------------------------------------------------------

def load_window_state() -> dict:
    try:
        data = json.loads(WINDOW_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return data
    except (OSError, ValueError):
        return {}


def save_window_state(data: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = WINDOW_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, WINDOW_STATE_FILE)
    except OSError as exc:
        log.warning("Cannot save window state: %s", exc)


# ---------------------------------------------------------------------------
# Интеграция с рабочим столом (.desktop + иконка)
# ---------------------------------------------------------------------------

def _desktop_quote(value: str) -> str:
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    value = value.replace("`", "\\`").replace("$", "\\$")
    return f'"{value}"'


def ensure_desktop_integration() -> Optional[Path]:
    """Создаёт иконку и .desktop-файл. Возвращает путь к иконке."""
    script = Path(__file__).resolve()
    icon_src = script.parent / "icon.png"
    icon_dir = DATA_HOME / "icons" / "hicolor" / "256x256" / "apps"
    icon_dst = icon_dir / "max-web-desktop.png"
    icon_value: str

    try:
        if icon_src.is_file():
            icon_dir.mkdir(parents=True, exist_ok=True)
            source_bytes = icon_src.read_bytes()
            if (not icon_dst.is_file()
                    or icon_dst.read_bytes() != source_bytes):
                icon_dst.write_bytes(source_bytes)
            icon_value = str(icon_dst)
        else:
            svg_dir = DATA_HOME / "icons" / "hicolor" / "scalable" / "apps"
            svg_dir.mkdir(parents=True, exist_ok=True)
            svg_path = svg_dir / "max-web-desktop.svg"
            svg_path.write_text(ICON_SVG, encoding="utf-8")
            icon_value = str(svg_path)
    except OSError as exc:
        log.warning("Cannot install icon: %s", exc)
        icon_value = "web-browser"

    # В AppImage ярлык должен указывать на сам .AppImage: путь внутри
    # временного монтирования /tmp/.mount_* после выхода недействителен.
    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage and Path(appimage).is_file():
        exec_line = _desktop_quote(appimage)
    else:
        exec_line = f"{_desktop_quote(sys.executable)} {_desktop_quote(str(script))}"
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=MAX Web Desktop\n"
        "GenericName=MAX Messenger\n"
        "Comment=Unofficial MAX web client for Linux\n"
        "Comment[ru]=Неофициальный клиент MAX для Linux\n"
        f"Exec={exec_line}\n"
        f"Icon={icon_value}\n"
        "Terminal=false\n"
        "Categories=Network;Chat;\n"
        "Keywords=max;messenger;chat;мессенджер;\n"
        "StartupNotify=true\n"
        "StartupWMClass=max-web-desktop\n"
    )

    try:
        apps_dir = DATA_HOME / "applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        desktop_path = apps_dir / "max-web-desktop.desktop"
        old = None
        if desktop_path.is_file():
            old = desktop_path.read_text(encoding="utf-8")
        if old != content:
            desktop_path.write_text(content, encoding="utf-8")
            desktop_path.chmod(0o755)
            updater = shutil.which("update-desktop-database")
            if updater:
                subprocess.run(
                    [updater, str(apps_dir)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            icon_cache = shutil.which("gtk-update-icon-cache")
            if icon_cache:
                subprocess.run(
                    [icon_cache, "-f", "-t", str(DATA_HOME / "icons" / "hicolor")],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
    except OSError as exc:
        log.warning("Cannot install .desktop file: %s", exc)

    return Path(icon_value) if icon_value.startswith("/") else None


# ---------------------------------------------------------------------------
# Настройки WebKit
# ---------------------------------------------------------------------------

def set_setting(settings, name: str, value) -> None:
    """Устойчиво выставляет настройку в разных версиях WebKitGTK."""
    setter = getattr(settings, f"set_{name}", None)
    if setter is not None:
        try:
            setter(value)
            return
        except (TypeError, RuntimeError):
            pass
    try:
        settings.set_property(name.replace("_", "-"), value)
    except (TypeError, RuntimeError):
        log.debug("WebKit setting is unavailable: %s", name)


def describe_load_error(error: GError) -> str:
    message = (error.message or "").strip()
    low = message.lower()
    if any(word in low for word in ("tls", "certificate", "ssl")):
        hint = ("Проблема с сертификатом безопасности. "
                "Проверьте дату и время на компьютере.")
    elif any(word in low for word in
             ("resolve", "name", "network", "connection", "connect", "host")):
        hint = ("Похоже, нет подключения к интернету. "
                "Проверьте сеть и нажмите «Повторить».")
    else:
        hint = ("Не удалось открыть страницу. "
                "Проверьте подключение и нажмите «Повторить».")
    return f"{hint}\n\n{message}" if message else hint


# ---------------------------------------------------------------------------
# Главное окно
# ---------------------------------------------------------------------------

class MainWindow:
    def __init__(self, app: Gtk.Application, icon_path: Optional[Path]):
        self.app = app
        self.icon_path = icon_path
        self.webview: Optional[WebKit2.WebView] = None
        self.context: Optional[WebKit2.WebContext] = None
        self._fullscreen = False
        self._page_fullscreen = False
        self._maximized = False
        self._renderer_restarts = 0
        self._loading_uri = START_URL
        self._permission_dialogs = 0

        self.window = Gtk.ApplicationWindow(application=app, title=APP_NAME)
        self.window.set_default_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)
        self.window.set_size_request(MIN_WIDTH, MIN_HEIGHT)
        if icon_path and icon_path.is_file():
            try:
                self.window.set_icon_from_file(str(icon_path))
            except Exception:
                log.debug("Cannot set window icon", exc_info=True)

        self._restore_window_state()
        self._build_ui()
        self._apply_theme()
        self._install_accelerators()

        self.window.connect("delete-event", self._on_delete_event)
        self.window.connect("configure-event", self._on_configure)
        self.window.connect("window-state-event", self._on_window_state)
        self.window.connect("key-press-event", self._on_key_press)

        initialized = self._init_webview()
        self.window.show_all()
        if initialized:
            self._hide_error()
            self._hide_spinner()
            GLib.idle_add(self._initial_load)

    # -- интерфейс ---------------------------------------------------------

    def _build_ui(self) -> None:
        self.overlay = Gtk.Overlay()
        self.window.add(self.overlay)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content.set_hexpand(True)
        self.content.set_vexpand(True)
        self.content.get_style_context().add_class("content-area")
        self.overlay.add(self.content)

        self.spinner = Gtk.Spinner()
        self.spinner.set_size_request(44, 44)
        self.spinner.set_halign(Gtk.Align.CENTER)
        self.spinner.set_valign(Gtk.Align.CENTER)
        self.spinner.set_no_show_all(True)
        self.overlay.add_overlay(self.spinner)

        self.error_screen = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.error_screen.get_style_context().add_class("error-screen")
        self.error_screen.set_halign(Gtk.Align.FILL)
        self.error_screen.set_valign(Gtk.Align.FILL)
        self.error_screen.set_hexpand(True)
        self.error_screen.set_vexpand(True)
        self.error_screen.set_no_show_all(True)
        self.overlay.add_overlay(self.error_screen)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        inner.set_halign(Gtk.Align.CENTER)
        inner.set_valign(Gtk.Align.CENTER)
        inner.set_margin_start(32)
        inner.set_margin_end(32)
        inner.set_margin_top(24)
        inner.set_margin_bottom(24)

        icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic",
                                            Gtk.IconSize.DIALOG)
        icon.set_pixel_size(72)
        inner.pack_start(icon, False, False, 0)

        self.error_title = Gtk.Label(label="Не удалось загрузить MAX")
        self.error_title.set_justify(Gtk.Justification.CENTER)
        self.error_title.set_line_wrap(True)
        self.error_title.set_max_width_chars(48)
        self.error_title.get_style_context().add_class("error-title")
        inner.pack_start(self.error_title, False, False, 0)

        self.error_details = Gtk.Label()
        self.error_details.set_justify(Gtk.Justification.CENTER)
        self.error_details.set_line_wrap(True)
        self.error_details.set_max_width_chars(64)
        self.error_details.set_selectable(True)
        self.error_details.get_style_context().add_class("error-details")
        inner.pack_start(self.error_details, False, False, 0)

        self.retry_button = Gtk.Button(label="Повторить")
        self.retry_button.get_style_context().add_class("suggested-action")
        self.retry_button.set_halign(Gtk.Align.CENTER)
        self.retry_button.set_size_request(160, 38)
        self.retry_button.connect("clicked", self._on_retry_clicked)
        inner.pack_start(self.retry_button, False, False, 4)

        log_button = Gtk.Button(label="Открыть журнал")
        log_button.set_halign(Gtk.Align.CENTER)
        log_button.connect("clicked", self._open_log)
        inner.pack_start(log_button, False, False, 0)

        self.error_screen.pack_start(inner, True, True, 0)

    def _apply_theme(self) -> None:
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-application-prefer-dark-theme", True)
        css = b"""
        window, .content-area { background-color: #17171c; }
        .error-screen { background-color: #17171c; }
        .error-title { color: #ffffff; font-size: 22px; font-weight: bold; }
        .error-details { color: #b9b9c8; font-size: 13px; }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    # -- WebKit ------------------------------------------------------------

    def _init_webview(self) -> bool:
        if self.webview is not None:
            return True
        try:
            WEBVIEW_DATA_DIR.mkdir(parents=True, exist_ok=True)
            WEBVIEW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            data_manager = WebKit2.WebsiteDataManager(
                base_data_directory=str(WEBVIEW_DATA_DIR),
                base_cache_directory=str(WEBVIEW_CACHE_DIR),
            )
            context = WebKit2.WebContext.new_with_website_data_manager(data_manager)
            self.context = context

            try:
                cookie_manager = context.get_cookie_manager()
                cookie_manager.set_persistent_storage(
                    str(COOKIE_DB),
                    WebKit2.CookiePersistentStorage.SQLITE,
                )
                cookie_manager.set_accept_policy(
                    WebKit2.CookieAcceptPolicy.NO_THIRD_PARTY
                )
            except Exception:
                log.exception("Cannot configure persistent cookies")

            try:
                context.set_preferred_languages(["ru-RU", "ru", "en-US", "en"])
                context.set_automation_allowed(False)
            except Exception:
                log.debug("Context options are unavailable", exc_info=True)

            webview = WebKit2.WebView.new_with_context(context)
            webview.set_hexpand(True)
            webview.set_vexpand(True)
            webview.set_zoom_level(1.0)
            try:
                background = Gdk.RGBA()
                background.parse("#17171c")
                webview.set_background_color(background)
            except Exception:
                pass

            self._configure_settings(webview.get_settings())
            self._connect_webview(webview)
            self.webview = webview
            self.content.pack_start(webview, True, True, 0)
            webview.show()
            log.info("WebKit profile: %s (API %s)", WEBVIEW_DATA_DIR, WEBKIT_API)
            return True
        except Exception as exc:
            self.webview = None
            self.context = None
            log.exception("Cannot create WebKit view")
            self._show_error(
                "Не удалось запустить MAX",
                f"Не удалось инициализировать WebKitGTK.\n\n{exc}",
            )
            return False

    def _configure_settings(self, settings) -> None:
        values = {
            "enable_developer_extras": False,
            "enable_write_console_messages_to_stdout": False,
            "enable_javascript": True,
            "enable_media": True,
            "enable_media_stream": True,
            "enable_webrtc": True,
            "enable_mediasource": True,
            "enable_webaudio": True,
            "enable_webgl": True,
            "enable_fullscreen": True,
            "enable_encrypted_media": True,
            "enable_media_capabilities": True,
            "enable_mock_capture_devices": False,
            "enable_page_cache": True,
            "enable_smooth_scrolling": True,
            "enable_back_forward_navigation_gestures": True,
            "enable_site_specific_quirks": True,
            "media_playback_requires_user_gesture": True,
            "media_playback_allows_inline": True,
            "javascript_can_open_windows_automatically": False,
            "javascript_can_access_clipboard": False,
            "allow_modal_dialogs": False,
            "allow_top_navigation_to_data_urls": False,
            "allow_file_access_from_file_urls": False,
            "allow_universal_access_from_file_urls": False,
            "disable_web_security": False,
            "zoom_text_only": False,
        }
        for name, value in values.items():
            set_setting(settings, name, value)

    def _connect_webview(self, webview: WebKit2.WebView) -> None:
        webview.connect("decide-policy", self._on_decide_policy)
        webview.connect("permission-request", self._on_permission_request)
        webview.connect("load-changed", self._on_load_changed)
        webview.connect("load-failed", self._on_load_failed)
        webview.connect("notify::title", self._on_title_changed)
        webview.connect("enter-fullscreen", self._on_enter_fullscreen)
        webview.connect("leave-fullscreen", self._on_leave_fullscreen)
        webview.connect("create", self._on_create)
        webview.connect("close", lambda *_args: True)
        try:
            webview.connect("web-process-terminated",
                            self._on_web_process_terminated)
        except TypeError:
            pass
        try:
            webview.connect("load-failed-with-tls-errors", self._on_tls_error)
        except TypeError:
            pass

    # -- состояние окна ----------------------------------------------------

    def _restore_window_state(self) -> None:
        state = load_window_state()
        width = _state_int(state.get("width"), DEFAULT_WIDTH, MIN_WIDTH, 12000)
        height = _state_int(state.get("height"), DEFAULT_HEIGHT, MIN_HEIGHT, 12000)
        x = _state_int(state.get("x"), None, -100000, 100000)
        y = _state_int(state.get("y"), None, -100000, 100000)
        self._normal_bounds = (x, y, width, height)
        self._maximized = bool(state.get("maximized", False))

        self.window.set_default_size(width, height)
        if x is not None and y is not None and self._bounds_visible(x, y, width, height):
            self.window.move(x, y)
        else:
            self.window.set_position(Gtk.WindowPosition.CENTER)
        if self._maximized:
            self.window.maximize()

    @staticmethod
    def _bounds_visible(x: int, y: int, width: int, height: int) -> bool:
        display = Gdk.Display.get_default()
        if display is None:
            return False
        for index in range(display.get_n_monitors()):
            area = display.get_monitor(index).get_workarea()
            ix = max(0, min(x + width, area.x + area.width) - max(x, area.x))
            iy = max(0, min(y + height, area.y + area.height) - max(y, area.y))
            if ix >= 200 and iy >= 100:
                return True
        return False

    def _on_configure(self, *_args) -> bool:
        if self._fullscreen or self.window.is_maximized():
            return False
        try:
            x, y = self.window.get_position()
            width, height = self.window.get_size()
            if width >= MIN_WIDTH and height >= MIN_HEIGHT:
                self._normal_bounds = (x, y, width, height)
        except Exception:
            pass
        return False

    def _on_window_state(self, _window, event) -> bool:
        if event.changed_mask & Gdk.WindowState.FULLSCREEN:
            self._fullscreen = bool(
                event.new_window_state & Gdk.WindowState.FULLSCREEN
            )
        if (not self._fullscreen
                and event.changed_mask & Gdk.WindowState.MAXIMIZED):
            self._maximized = bool(
                event.new_window_state & Gdk.WindowState.MAXIMIZED
            )
        return False

    def _save_window_state(self) -> None:
        try:
            if not self._fullscreen:
                if not self.window.is_maximized():
                    x, y = self.window.get_position()
                    width, height = self.window.get_size()
                    if width >= MIN_WIDTH and height >= MIN_HEIGHT:
                        self._normal_bounds = (x, y, width, height)
                self._maximized = self.window.is_maximized()
        except Exception:
            log.debug("Cannot read window geometry", exc_info=True)

        x, y, width, height = self._normal_bounds
        save_window_state({
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "maximized": bool(self._maximized),
        })

    def _on_delete_event(self, *_args) -> bool:
        self._save_window_state()
        return False

    # -- горячие клавиши ---------------------------------------------------

    def _install_accelerators(self) -> None:
        group = Gtk.AccelGroup()
        self.window.add_accel_group(group)

        def action(callback: Callable[[], None]):
            def handler(*_args):
                callback()
                return True
            return handler

        def add(keyval: int, modifiers: Gdk.ModifierType, callback) -> None:
            try:
                group.connect(
                    keyval, modifiers, Gtk.AccelFlags.VISIBLE,
                    action(callback),
                )
            except (TypeError, RuntimeError):
                log.debug("Cannot add accelerator %s", keyval)

        ctrl = Gdk.ModifierType.CONTROL_MASK
        shift = Gdk.ModifierType.SHIFT_MASK
        alt = Gdk.ModifierType.MOD1_MASK

        add(Gdk.KEY_F5, 0, self._reload)
        add(Gdk.KEY_r, ctrl, self._reload)
        add(Gdk.KEY_F11, 0, self._toggle_fullscreen)
        add(Gdk.KEY_Left, alt, self._go_back)
        add(Gdk.KEY_Right, alt, self._go_forward)
        add(Gdk.KEY_0, ctrl, self._zoom_reset)
        add(Gdk.KEY_KP_0, ctrl, self._zoom_reset)
        for key in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            add(key, ctrl, self._zoom_in)
            add(key, ctrl | shift, self._zoom_in)
        for key in (Gdk.KEY_minus, Gdk.KEY_underscore, Gdk.KEY_KP_Subtract):
            add(key, ctrl, self._zoom_out)
            add(key, ctrl | shift, self._zoom_out)

        # DevTools отключены: не даём открыть инспектор и не показываем меню.
        add(Gdk.KEY_F12, 0, lambda: None)
        add(Gdk.KEY_I, ctrl | shift, lambda: None)
        add(Gdk.KEY_J, ctrl | shift, lambda: None)
        add(Gdk.KEY_C, ctrl | shift, lambda: None)

    def _on_key_press(self, _window, event) -> bool:
        if event.keyval == Gdk.KEY_Escape and self._fullscreen:
            self._page_fullscreen = False
            self._set_fullscreen(False)
            return True
        return False

    def _reload(self) -> None:
        if self.webview is None:
            return
        self._hide_error()
        self.webview.reload()
        self.webview.grab_focus()

    def _go_back(self) -> None:
        if self.webview is not None and self.webview.can_go_back():
            self.webview.go_back()

    def _go_forward(self) -> None:
        if self.webview is not None and self.webview.can_go_forward():
            self.webview.go_forward()

    def _zoom_in(self) -> None:
        self._zoom_by(ZOOM_STEP)

    def _zoom_out(self) -> None:
        self._zoom_by(-ZOOM_STEP)

    def _zoom_reset(self) -> None:
        if self.webview is not None:
            self.webview.set_zoom_level(1.0)

    def _zoom_by(self, delta: float) -> None:
        if self.webview is None:
            return
        level = max(ZOOM_MIN, min(ZOOM_MAX,
                                 self.webview.get_zoom_level() + delta))
        self.webview.set_zoom_level(level)

    def _toggle_fullscreen(self) -> None:
        self._page_fullscreen = False
        self._set_fullscreen(not self._fullscreen)

    def _set_fullscreen(self, enabled: bool) -> None:
        if enabled == self._fullscreen:
            return
        self._fullscreen = enabled
        if enabled:
            self.window.fullscreen()
        else:
            self.window.unfullscreen()

    # HTML5-фуллскрин (видео, презентации): страница просит WebKit, а окно
    # переводим в полноэкранный режим сами, чтобы не было двух состояний.
    def _on_enter_fullscreen(self, _webview) -> bool:
        self._page_fullscreen = True
        self._set_fullscreen(True)
        return True

    def _on_leave_fullscreen(self, _webview) -> bool:
        self._page_fullscreen = False
        self._set_fullscreen(False)
        return True

    # -- загрузка страницы -------------------------------------------------

    def _initial_load(self) -> bool:
        if self.webview is not None:
            self._loading_uri = START_URL
            self.webview.load_uri(START_URL)
            self.webview.grab_focus()
            log.info("Navigating to start page")
        return False

    def _on_retry_clicked(self, _button) -> None:
        self._hide_error()
        self._show_spinner()
        self._renderer_restarts = 0
        if self.webview is None:
            if not self._init_webview():
                return
        if self.webview is not None:
            self._loading_uri = START_URL
            self.webview.load_uri(START_URL)
            self.webview.grab_focus()

    def _on_load_changed(self, webview, event) -> None:
        if event == WebKit2.LoadEvent.STARTED:
            self._hide_error()
            self._show_spinner()
            self._loading_uri = webview.get_uri() or START_URL
        elif event == WebKit2.LoadEvent.FINISHED:
            self._hide_spinner()
            self._renderer_restarts = 0
            self._update_title()
            self._run_page_js()

    def _run_page_js(self) -> None:
        if self.webview is None:
            return
        try:
            evaluate = getattr(self.webview, "evaluate_javascript", None)
            if evaluate is not None:
                evaluate(PAGE_JS, -1, None, None, None, None, None)
            else:
                self.webview.run_javascript(PAGE_JS, None, None, None)
        except Exception:
            log.debug("Cannot run page script", exc_info=True)

    def _update_title(self) -> None:
        title = None
        if self.webview is not None:
            title = self.webview.get_title()
        self.window.set_title(title.strip() if title and title.strip() else APP_NAME)

    def _on_title_changed(self, _webview, _param) -> None:
        self._update_title()

    def _on_load_failed(self, webview, _event, failing_uri, error) -> bool:
        domain = getattr(error, "domain", "")
        cancelled = getattr(WebKit2.NetworkError, "CANCELLED", None)
        if domain == "WebKitPolicyError" or (
                cancelled is not None and error.code == cancelled):
            log.info("Navigation cancelled: %s", safe_origin(failing_uri))
            self._hide_spinner()
            return True
        self._hide_spinner()
        log.error("Page load failed: %s (%s: %s)",
                  safe_origin(failing_uri), domain, error.message)
        self._show_error("Не удалось загрузить MAX", describe_load_error(error))
        return True

    def _on_tls_error(self, _webview, failing_uri, _certificate, _errors) -> bool:
        log.error("TLS error: %s", safe_origin(failing_uri))
        return False

    def _on_web_process_terminated(self, _webview, reason) -> None:
        log.error("Web process terminated: %s", reason)
        if self._renderer_restarts < 2:
            self._renderer_restarts += 1
            GLib.timeout_add(500, self._reload_after_crash)
            return
        self._show_error(
            "Работа MAX была прервана",
            "Внутренний процесс страницы завершился. "
            "Нажмите «Повторить» или перезапустите приложение.",
        )

    def _reload_after_crash(self) -> bool:
        if self.webview is not None:
            self.webview.reload()
        return False

    def _on_create(self, _webview, _action):
        # Новые окна не создаём: решение принимается в decide-policy.
        return None

    # -- экран ошибки ------------------------------------------------------

    def _show_error(self, title: str, details: str) -> None:
        self._hide_spinner()
        self.error_title.set_text(title)
        self.error_details.set_text(details)
        self.error_screen.set_no_show_all(False)
        self.error_screen.show_all()
        self.retry_button.grab_focus()

    def _hide_error(self) -> None:
        self.error_screen.hide()
        self.error_screen.set_no_show_all(True)

    def _show_spinner(self) -> None:
        self.spinner.set_no_show_all(False)
        self.spinner.show()
        self.spinner.start()

    def _hide_spinner(self) -> None:
        self.spinner.stop()
        self.spinner.hide()
        self.spinner.set_no_show_all(True)

    def _open_log(self, _button=None) -> None:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            Gtk.show_uri_on_window(self.window, LOG_DIR.as_uri(), Gdk.CURRENT_TIME)
        except Exception:
            log.exception("Cannot open log folder")

    def _show_warning(self, title: str, text: str) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.set_modal(True)
        dialog.format_secondary_text(text)
        dialog.run()
        dialog.destroy()

    # -- навигация ---------------------------------------------------------

    def _on_decide_policy(self, _webview, decision, decision_type) -> bool:
        navigation_types = (
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
        )
        if decision_type in navigation_types:
            try:
                action = decision.get_navigation_action()
                uri = action.get_request().get_uri()
            except Exception:
                decision.ignore()
                log.debug("Malformed navigation decision", exc_info=True)
                return True

            if is_allowed_navigation(uri):
                if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
                    decision.ignore()
                    self._load_in_main(uri)
                else:
                    decision.use()
                return True

            user_gesture = bool(action.is_user_gesture())
            redirected = bool(action.is_redirect())
            if user_gesture and not redirected and is_openable_external(uri):
                decision.ignore()
                self._open_external(uri)
                return True

            decision.ignore()
            log.info(
                "Blocked navigation: %s%s",
                safe_origin(uri),
                " (redirect)" if redirected else "",
            )
            return True

        # Ресурсы (картинки, скрипты, шрифты) не фильтруем: основной документ
        # уже проверен, а блокировка подресурсов ломает сайт.
        return False

    def _load_in_main(self, uri: str) -> None:
        if is_allowed_navigation(uri):
            GLib.idle_add(self._load_uri_idle, uri)

    def _load_uri_idle(self, uri: str) -> bool:
        if self.webview is not None and is_allowed_navigation(uri):
            self._loading_uri = uri
            self.webview.load_uri(uri)
        return False

    def _open_external(self, uri: str) -> None:
        error = open_external(uri)
        if error:
            GLib.idle_add(self._warn_idle, error)

    def _warn_idle(self, text: str) -> bool:
        self._show_warning("Не удалось открыть ссылку", text)
        return False

    # -- разрешения --------------------------------------------------------

    def _permission_origin(self, request) -> str:
        # В WebKitGTK 4.0/4.1 у PermissionRequest нет публичного get_origin().
        # В новых сборках он может появиться — используем его, если доступен.
        get_origin = getattr(request, "get_origin", None)
        if callable(get_origin):
            try:
                origin = get_origin()
                if origin is not None:
                    if hasattr(origin, "to_string"):
                        return origin.to_string()
                    return str(origin)
            except Exception:
                pass
        if self.webview is not None:
            return self.webview.get_uri() or ""
        return ""

    def _on_permission_request(self, _webview, request) -> bool:
        origin = self._permission_origin(request)
        if not is_trusted_permission_origin(origin):
            request.deny()
            log.info("Denied %s for untrusted origin %s",
                     type(request).__name__, safe_origin(origin))
            return True

        if isinstance(request, WebKit2.UserMediaPermissionRequest):
            audio = bool(request.get_property("is-for-audio-device"))
            video = bool(request.get_property("is-for-video-device"))
            if audio and video:
                title = "Доступ к камере и микрофону"
                question = "Разрешить использование камеры и микрофона?"
            elif video:
                title = "Доступ к камере"
                question = "Разрешить использование камеры?"
            elif audio:
                title = "Доступ к микрофону"
                question = "Разрешить использование микрофона?"
            else:
                title = "Доступ к медиаустройствам"
                question = "Разрешить доступ к устройствам?"
            self._ask_permission(request, origin, title, question)
            return True

        if isinstance(request, WebKit2.NotificationPermissionRequest):
            self._ask_permission(
                request, origin,
                "Показ уведомлений",
                "Разрешить показывать уведомления MAX?",
            )
            return True

        clipboard_cls = getattr(WebKit2, "ClipboardPermissionRequest", None)
        if clipboard_cls is not None and isinstance(request, clipboard_cls):
            self._ask_permission(
                request, origin,
                "Доступ к буферу обмена",
                "Разрешить чтение буфера обмена для вставки кода?",
            )
            return True

        # Геолокация, датчики, MIDI, указатель, DRM, сторонние данные и всё
        # остальное приложению MAX не требуется.
        request.deny()
        log.info("Denied permission: %s", type(request).__name__)
        return True

    def _ask_permission(self, request, origin: str, title: str,
                        question: str) -> None:
        host = urllib.parse.urlsplit(origin).hostname or safe_origin(origin)
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=title,
        )
        dialog.set_modal(True)
        dialog.set_keep_above(True)
        dialog.format_secondary_text(f"Источник: {host}\n\n{question}")
        dialog.add_button("Запретить", Gtk.ResponseType.NO)
        allow_button = dialog.add_button("Разрешить", Gtk.ResponseType.YES)
        allow_button.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.YES)

        def on_response(dlg, response) -> None:
            allowed = response == Gtk.ResponseType.YES
            dlg.destroy()
            self._finish_permission(request, allowed)

        dialog.connect("response", on_response)
        self._permission_dialogs += 1
        dialog.show()

    def _finish_permission(self, request, allowed: bool) -> None:
        self._permission_dialogs = max(0, self._permission_dialogs - 1)
        try:
            if allowed:
                request.allow()
                log.info("Allowed permission: %s", type(request).__name__)
            else:
                request.deny()
                log.info("Denied permission: %s", type(request).__name__)
        except Exception:
            log.exception("Cannot finish permission request")


# ---------------------------------------------------------------------------
# Вспомогательные функции состояния
# ---------------------------------------------------------------------------

def _state_int(value, default, minimum: int, maximum: int):
    if value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


# ---------------------------------------------------------------------------
# Приложение
# ---------------------------------------------------------------------------

class MaxApplication(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self.main_window: Optional[MainWindow] = None
        self.icon_path: Optional[Path] = None

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-application-prefer-dark-theme", True)
        self.icon_path = ensure_desktop_integration()

    def do_activate(self) -> None:
        if self.main_window is None:
            self.main_window = MainWindow(self, self.icon_path)
        else:
            window = self.main_window.window
            window.deiconify()
            window.present_with_time(Gdk.CURRENT_TIME)

    def do_shutdown(self) -> None:
        if self.main_window is not None:
            self.main_window._save_window_state()
        Gtk.Application.do_shutdown(self)


def main() -> int:
    setup_logging()
    GLib.set_prgname(APP_SLUG)
    GLib.set_application_name(APP_NAME)
    log.info("Starting %s (WebKit2 API %s)", APP_NAME, WEBKIT_API)
    app = MaxApplication()
    try:
        return app.run(sys.argv)
    except KeyboardInterrupt:
        return 130
    except Exception:
        log.exception("Fatal application error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
