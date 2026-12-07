# Soundpad

Саундпад для Linux (Arch + Hyprland): сетка кнопок на **GTK4/Wayland**, виртуальный
микрофон для Discord/игр, трей, D-Bus для хоткеев.

![Soundpad 2.0](docs/screenshot.png)

## Что нового в 2.0

- **Бинды клавиш прямо в приложении**: ▶ старт/⏯ toggle и ⏹ стоп для каждого звука,
  плюс отдельная клавиша «стоп всё».
- **Hyprland 0.5x+ с Lua-конфигом** поддерживается автоматически: приложение пишет
  `~/.config/hypr/config/soundpad.lua`, само подключает его к `hyprland.lua`
  и делает `hyprctl reload`.
- **Одна клавиша на вкл/выкл**: одинаковое сочетание в ▶ и ⏹ превращается в один
  toggle-бинд.
- **Клавиатура не блокируется**: бинд без модификатора (SUPER/CTRL/ALT/SHIFT)
  не сохраняется, поэтому случайно нельзя повесить звук на `'` или `;`.
- **Стабильнее виртуальный микрофон**: `--reset` больше не трогает чужие
  loopback-модули, а зависшие loopback’и Soundpad вычищаются при старте.

## Установка

```bash
git clone https://github.com/Frasick/soundpad.git
cd soundpad
chmod +x run.sh pipewire-mic.sh
./run.sh
```

Для `.desktop`-файла и автозапуска скопируй проект в `~/.local/share/soundpad/` —
именно этот путь ожидает `soundpad.desktop.example`.

## Запуск

```bash
chmod +x run.sh pipewire-mic.sh
./run.sh
```

`run.sh` поднимает:

- `pipewire-mic.sh` — виртуальный микрофон (если его ещё нет);
- `soundpad.py` — приложение GTK4 (окно, ffmpeg, D-Bus);
- `tray.py` — иконка в трее (Gtk3 + AppIndicator3, отдельный процесс: Gtk3 и Gtk4
  в одном процессе не живут).

Трей виден, если в баре включён StatusNotifier-host (модуль `tray` в waybar).

## Возможности

- **Добавление звуков**: `+` в шапке, меню «Добавить звуки» или drag & drop в окно.
  Файлы копируются в `~/.local/share/soundpad/sounds/`.
- **Автостоп**: файл доиграл — плитка сама вернулась в ▶ (опрос ffmpeg каждые 400 мс),
  ничего не «залипает».
- **Один звук за раз**: новый останавливает предыдущий, повторный клик — стоп.
- **Глушение своего микрофона**: пока звук идёт в виртуальный микрофон (🔊🎤 или 🎤),
  реальный источник глушится через `pactl set-source-mute`, после конца возвращается
  прежнее состояние (был выключен вручную — останется выключенным).
  Отключается в настройках или меню.
- **Прогресс и перемотка**: внизу полоса `▶ имя  0:07 / 0:31`, после конца —
  `✔ имя — закончился`. Полосу можно тянуть — звук стартует с выбранной позиции.
  Громкость меняется без сброса позиции.
- **▶︎ Play from…** по правому клику на плитке — выбрать начало до запуска.
- **Громкость** до 300% (ползунок в шапке), с лимитером — без клиппинга.
- **Три режима** (кнопки 🔊 / 🔊🎤 / 🎤 в шапке, меню «Куда играть»):
  - 🔊 только динамики — слышишь ты, в микрофон ничего;
  - 🔊🎤 динамики + микрофон;
  - 🎤 только микрофон — слышат другие, у тебя тишина.
- **Тема**: системная / светлая / тёмная (меню → Настройки…).
- **Трей**: список звуков, стоп-всё, показать/скрыть окно, добавить, выход.

## Виртуальный микрофон «Soundpad Mic»

`module-null-sink` создаёт синк `soundpad_mix`, `module-remap-source` превращает его
монитор в нормальный вход — узел **Audio/Source/Virtual** `soundpad_mic`
(«Soundpad Mic»). Именно его видят Discord, OBS и игры; голый `.monitor` они прячут.
В него подмешивается твой голос с выбранного источника.

Синк и микрофон не выгружаются при смене режима и при выходе — устройство не пропадает
из приложений. Виртуальный синк никогда не становится устройством вывода по умолчанию
(иначе получится петля и писк).

```bash
./pipewire-mic.sh            # создать сейчас
./pipewire-mic.sh --reset    # выгрузить старые soundpad-модули и создать заново
```

Автозапуск:
```bash
mkdir -p ~/.config/systemd/user
cp soundpad-mic.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now soundpad-mic
```

`run.sh` и `exec-once` в `hyprland.conf` тоже вызывают скрипт, если микрофона нет.

## Меню, настройки, бинды

☰ в шапке:

- **Добавить звуки / Папка со звуками / Остановить всё**
- **Куда играть** и **Микрофон (твой голос)** — галочки
- **Бинды клавиш…** — для каждого звука две клавиши: **▶** (старт) и **⏹** (стоп),
  плюс галочка **⏯** «та же клавиша останавливает». Отдельная клавиша
  **⏹ Остановить всё**. Кнопка **⌨** ловит сочетание, «Применить»:
  - пишет `~/.config/hypr/soundpad-binds.conf` (классический конфиг) и,
    если Hyprland работает на Lua-конфиге (0.5x+), ещё
    `~/.config/hypr/config/soundpad.lua`;
  - сам подключает Lua-файл к `~/.config/hypr/hyprland.lua` строкой
    `pcall(dofile, ...)` и делает `hyprctl reload` — бинды применяются сразу;
  - на классическом конфиге дополнительно регистрирует бинды живьём через
    `hyprctl keyword bind` — работает даже если `source` не добавлен;
  - повторяющиеся сочетания не даёт сохранить;
  - бинд показывается на плитке.
- **Настройки…** — тема, режим по умолчанию, микрофон, глушение микрофона,
  «поверх всех окон», запись биндов
- **Глушить микрофон во время звука**, **Поверх всех окон**
- **Показать окно**, **Выход**

Для классического (`hyprland.conf`) конфига строка `source` не обязательна:
приложение регистрирует бинды через `hyprctl keyword bind` и они живут до
перезапуска Hyprland. Для постоянства добавь:
```conf
source = ~/.config/hypr/soundpad-binds.conf
```
Файл создаётся при первом запуске приложения. На Lua-конфиге ничего добавлять
не нужно: приложение само вставляет `pcall(dofile, ...)` в `hyprland.lua`.

Что попадает в бинды:

```bash
python3 soundpad.py play <id|имя>    # вкл/выкл (toggle)
python3 soundpad.py start <id|имя>   # только запуск
python3 soundpad.py stop <id|имя>    # только стоп этого звука
python3 soundpad.py stop             # стоп всего
``` Правила окна и хоткеи — в `hyprland.conf`
этого репозитория.

## Управление извне (D-Bus / CLI)

Сервис `com.example.Soundpad`:

```bash
python3 soundpad.py list                       # id и названия звуков
python3 soundpad.py play <id|имя>              # вкл/выкл (toggle)
python3 soundpad.py start <id|имя>             # только запуск
python3 soundpad.py stop <id|имя>              # только стоп этого звука
python3 soundpad.py play <id|имя> speakers     # разово: только динамики
python3 soundpad.py play <id|имя> both         # разово: динамики + микрофон
python3 soundpad.py play <id|имя> mic          # разово: только микрофон
python3 soundpad.py mode speakers|both|mic     # переключить режим
python3 soundpad.py show
python3 soundpad.py toggle
python3 soundpad.py stop                       # остановить всё
python3 soundpad.py add /path/to/sound.mp3
python3 soundpad.py quit
```

`<id|имя>` — id, имя плитки или имя файла без расширения, регистр не важен.

## Discord: звук пищит / искажается

Это обработка голоса в Discord, а не саундпад. *User Settings → Voice & Video*:

- Шумоподавление (Noise Suppression) → **Нет** (не Krisp)
- Эхоподавление (Echo Cancellation) → **выкл**
- Автоматическая регулировка усиления (AGC) → **выкл**
- Автоматически определять чувствительность ввода → **выкл**, порог в максимум
- Режим рации (push-to-talk) → **выкл**
- Output Device → динамики/наушники, **не** Soundpad Sink
- Input Device → **Soundpad Mic**

Играй в режиме 🎤: в 🔊🎤 тот же звук идёт в динамики, и эхоподавление пытается его
вычесть — получается мусор. После смены настроек Discord закрыть полностью и открыть.

Если остались лишние устройства от старых скриптов — `./pipewire-mic.sh --reset`.

## Зависимости

`gtk4`, `python-gobject`, `ffmpeg` (ffmpeg + ffprobe), `pactl` (pipewire-pulse),
`libappindicator` для трея. FFmpeg читает mp3/wav/ogg/flac/opus/m4a/aac без плагинов.

Arch:

```bash
sudo pacman -S --needed gtk4 python-gobject ffmpeg libappindicator-gtk3 pipewire-pulse
```

## Файлы

- `~/.local/share/soundpad/config.json` — настройки, список звуков, бинды;
- `~/.local/share/soundpad/sounds/` — скопированные аудиофайлы;
- `~/.config/hypr/soundpad-binds.conf` — сгенерированные бинды (классический конфиг);
- `~/.config/hypr/config/soundpad.lua` — сгенерированные бинды для Hyprland с Lua-конфигом;
- `pipewire-mic.sh` — создание `soundpad_mix` + `soundpad_mic` (Audio/Source/Virtual);
- `soundpad-mic.service` — автозапуск виртуального микрофона (systemd --user);
- `hyprland.conf` — правила окна и хоткеи для Hyprland.

## Ключевые слова

soundboard, soundpad, linux soundboard, hyprland soundboard, wayland soundboard,
gtk4, pipewire, virtual microphone, discord soundboard, obs soundboard,
arch linux, python, hotkeys, keybinds, linux audio, gaming.
