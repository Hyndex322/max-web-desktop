# MAX Web Desktop для Linux

Неофициальный клиент [https://web.max.ru](https://web.max.ru) для Linux — порт
[Windows-версии](https://github.com/Hyndex322/max-web-desktop) на Python 3 +
PyGObject (GTK 3) + WebKit2GTK 4.1.

Проект не связан с MAX/VK; название и логотип MAX принадлежат их правообладателям.
Приложение лишь открывает официальный сайт `web.max.ru` в отдельном окне.

## Быстрый запуск через AppImage

```bash
chmod +x MAX-Web-Desktop-1.0.0-x86_64.AppImage
./MAX-Web-Desktop-1.0.0-x86_64.AppImage
```

Всё необходимое (Python, PyGObject, GTK 3, WebKit2GTK 4.1, GStreamer-плагины,
иконки) уже внутри. Нужны только FUSE (для монтирования AppImage) и включённые
непривилегированные user namespaces (стандартно в Ubuntu, Fedora, Arch и др.).
Поддерживаются дистрибутивы с glibc 2.39+ (Ubuntu 24.04+, Debian 13, Fedora 40+,
Arch Linux и производные).

При первом запуске приложение само создаёт ярлык
`~/.local/share/applications/max-web-desktop.desktop` с командой запуска,
указывающей на путь к `.AppImage`, и устанавливает иконку.

Если в системе запрещены user namespaces, запустите `main.py` напрямую с
системным WebKit2GTK (см. ниже).

## Запуск из исходников

Зависимости (Arch / CachyOS):

```bash
sudo pacman -S python-gobject webkit2gtk-4.1 xdg-utils
# в старых репозиториях/дистрибутивах может понадобиться именно API 4.0:
# AUR: yay -S webkit2gtk
```

`main.py` поддерживает и WebKit2GTK 4.0, и 4.1 (выбирает автоматически).

```bash
python3 main.py
```

Приложение само установит иконку и `.desktop`-файл в
`~/.local/share/applications/max-web-desktop.desktop`.

## Возможности

- Окно только с содержимым сайта: без адресной строки, вкладок и меню браузера.
- Постоянный профиль в `~/.local/share/max-web-desktop/webview2-data`
  (cookies в SQLite, localStorage, service workers) — сессия сохраняется между
  запусками.
- Навигация разрешена только на `https://web.max.ru`, `https://max.ru`,
  `https://www.max.ru`.
- Внешние ссылки открываются в системном браузере через `xdg-open` только по
  явному клику пользователя; автоматические переходы и редиректы блокируются.
- Заблокированы схемы `file:`, `javascript:`, `data:`, `vbscript:`, `about:`,
  `blob:`, `ms-*`; из внешних разрешены только `http(s):`, `mailto:`, `tel:`.
- Камера/микрофон, уведомления и буфер обмена запрашиваются только для
  `https://web.max.ru` через диалог GTK. Геолокация, MIDI, датчики, автоплей и
  прочие разрешения отклоняются.
- Горячие клавиши: `F5`/`Ctrl+R`, `F11` (и `Esc` для выхода), `Alt+←/→`,
  `Ctrl++`, `Ctrl+-`, `Ctrl+0`. DevTools (`F12`, `Ctrl+Shift+I/J/C`) отключены.
- Тёмная тема по умолчанию.
- Один экземпляр: повторный запуск поднимает уже открытое окно.
- Запоминает размер, положение и максимизацию окна
  (`~/.config/max-web-desktop/window.json`).
- Экран ошибки загрузки с кнопкой «Повторить» и кнопкой открытия журнала
  (`~/.local/share/max-web-desktop/logs/app.log`).

## Проверено

Arch Linux (CachyOS, ядро 7.3.9-1-cachyos, x86_64), Xfce 4 / Xfwm4,
AMD Ryzen 5 3600, AMD Radeon RX 6500 XT (Navi 24), 16 ГБ ОЗУ:

- запуск AppImage и загрузка страницы входа `web.max.ru`;
- создание профиля `~/.local/share/max-web-desktop/webview2-data`;
- создание ярлыка `~/.local/share/applications/max-web-desktop.desktop`
  с командой запуска, указывающей на `.AppImage`;
- повторный запуск активирует уже открытое окно (один экземпляр);
- автотесты `python3 -m unittest discover -s tests -v` — 14 тестов, все прошли.

Другие дистрибутивы и архитектуры отдельно не проверялись. Вход в аккаунт,
звонки и медиа требуют отдельной ручной проверки.

## Тесты

```bash
python3 -m unittest discover -s tests -v
```

## Сборка AppImage

```bash
./build-appimage.sh
```

Результат: `dist/MAX-Web-Desktop-1.0.0-x86_64.AppImage` (~145 МБ).

Скрипту нужны `bash`, `python3`, `curl`, `tar` с поддержкой zstd, `unshare`
(util-linux) и интернет; root не требуется. Бандл собирается из снимка
репозиториев Arch Linux (`2024-06-01`): Python 3.12, PyGObject 3.48,
GTK 3.24.42, WebKit2GTK 4.1 (2.44.2), GStreamer 1.24, glibc 2.39. Поэтому
AppImage работает на Ubuntu 24.04+, Debian 13, Fedora 40+, Arch и новее.

Особенности сборки:

- GPU/EGL/DRM-библиотеки и glibc не бандлятся — используются системные (чтобы
  не конфликтовать с драйверами видеокарты).
- В release-сборках WebKitGTK ищет helper-процессы
  (`WebKitWebProcess`, `WebKitNetworkProcess`) по зашитому пути
  `/usr/lib/webkit2gtk-4.1`. Поэтому `AppRun` создаёт user+mount namespace и
  через overlayfs подкладывает туда helper-процессы и GStreamer-плагины из
  AppImage.
- `APPIMAGE`-переменная окружения (её выставляет runtime AppImage) используется
  приложением, чтобы ярлык в меню указывал на сам `.AppImage`, а не на
  временный каталог монтирования.

## Структура

```
main.py                     — приложение (один файл)
icon.png                    — иконка
build-appimage.sh           — сборка AppImage
packaging/AppRun            — точка входа AppImage
tests/test_policy.py        — автотесты (unittest, без WebKit)
max-web-desktop.desktop     — пример ярлыка (создаётся автоматически)
dist/                       — готовый AppImage (не коммитится в git)
```
