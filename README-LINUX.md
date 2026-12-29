# 1401 for Linux (fork)

Native Linux edition of the 1401 Assistant, built on the same bundled Python engine as the Windows app.
It scans real hardware (sysfs / ACPI), builds the OpenCore EFI with the same rules and validator, writes the
BIOS install guide, and writes a macOS installer USB stick — without Windows, Wine or a VM.

The interface and the generated install guide are available in **English** and **Русский** (see [Languages](#languages--языки)).

> Community fork of [nullmoth/1401](https://github.com/nullmoth/1401) by [Edqsws](https://github.com/Edqsws),
> branch `linux-port`. It is not an official NullMoth release.

---

## English

### Requirements

- Linux x86_64 with UEFI
- Python 3.10+ with Tkinter, and Pillow (`PIL`) for the app icon (optional)
- `pkexec` with a running polkit agent (KDE/GNOME ask for the administrator password in a system dialog)
- `lsblk` (util-linux), `parted`, `mkfs.vfat` (dosfstools), `mount`/`umount` (util-linux)
- Internet access to download OpenCore, kexts and the macOS recovery image from Apple
- A USB stick of 4 GB or more that may be erased (clearly not your Ventoy/backup stick)

Install packages on Debian/Ubuntu:

```sh
sudo apt install python3-tk python3-pil pkexec parted dosfstools util-linux
```

Fedora:

```sh
sudo dnf install python3-tkinter python3-pillow polkit parted dosfstools util-linux
```

Arch:

```sh
sudo pacman -S tk python-pillow polkit parted dosfstools util-linux
```

### Run

From this checkout:

```sh
./1401-linux
```

Optional desktop shortcut (writes `~/.local/share/applications/1401.desktop` using the checkout path):

```sh
./tools/install-linux-desktop.sh
```

Builds, scans and downloaded files live under `~/.local/share/1401/` and `~/.cache/1401/`.

### What the wizard does

1. **Check this PC** — scans processor, board, graphics, network, storage and ACPI tables. `pkexec` asks for
   administrator authorisation because reading ACPI tables needs root.
2. **Build the Mac setup** — picks the newest supported macOS, downloads OpenCore and kexts once, builds the EFI,
   runs OpenCore validation. `Save EFI as zip…` exports `EFI/` only.
3. **Your BIOS steps** — a guide for this exact PC (BitLocker/RAID/Legacy warnings, required BIOS settings, boot keys,
   installation steps, NVIDIA driver steps). `Open illustrated guide in browser` writes `guide.html` beside the build.
4. **Create the macOS stick** — asks for the USB stick, then erases and writes the stick through the root helper:
   recovery image, EFI, NullMoth driver when needed, and the 1401 Mac app when bundled. The stick is unmounted when done.
   The GUI itself runs as your normal user and never formats or erases disks; the root helper re-validates the target disk
   before formatting and refuses system disks.
5. **Done** — next boot steps.

If `osrecovery.apple.com` still answers `403` on your network (the keep-alive session-pinning fix resolves the
intermittent Apple 403 error on most networks), tick
`Use a macOS recovery image I downloaded (BaseSystem.dmg + .chunklist)`, point it at a folder containing both files
(e.g. obtained on another network with a recovery-image tool) and write the stick offline.

### Languages / Языки

- Choose **English** or **Русский** in the bottom-right selector. The choice is saved to
  `~/.config/1401/settings.json`, survives restarts, rebuilds every screen and the BIOS guide in the chosen language,
  and keeps the current scan/build/stick state.
- The language can also be forced with `A1401_LANG=ru` (or `A1401_LANG=en`); otherwise the desktop locale is used,
  falling back to English.
- The generated `guide.html` sets `<html lang="ru">` / `lang="en"` accordingly.
- Untranslated strings safely fall back to English.

### Safety notes

- Do not erase an existing Ventoy or backup USB stick. The app lists USB disks; confirm the device, model and size
  in the warning dialog before pressing **Erase and create**.
- Hidden/Large USB drives over 256 GiB require an explicit checkbox.
- The Linux port was verified for hardware scanning, EFI build + validation, guide generation (English/Russian),
  GUI language switching and mocked stick-write orchestration on a Gigabyte B450 AORUS ELITE / Ryzen 5 5600X /
  RTX 3060 Ti. The real USB format/write path is implemented; test it on a spare stick first.
- Changing Secure Boot, CSM or storage mode can affect an existing Windows install (BitLocker recovery key!) or
  a Linux bootloader. The guide explains this; nothing in firmware or BitLocker is changed automatically.

### License

1401 is free of charge under the **PolyForm Noncommercial License 1.0.0** (`LICENSE`). Third-party components keep
their own licenses (`NOTICE.md`). The NullMoth name and moth logo belong to NullMoth Systems.

---

## Русский

Нативная версия помощника 1401 для Linux на том же встроенном движке Python, что и в Windows-приложении.
Она сканирует реальное железо (sysfs / ACPI), собирает EFI OpenCore по тем же правилам и с тем же валидатором,
создаёт руководство по настройке BIOS и записывает установочную USB-флешку macOS — без Windows, Wine и виртуальных машин.

Интерфейс и руководство по установке доступны на **английском** и **русском** языках.

> Неофициальный форк [nullmoth/1401](https://github.com/nullmoth/1401) от [Edqsws](https://github.com/Edqsws),
> ветка `linux-port`.

### Что нужно

- Linux x86_64 с UEFI
- Python 3.10+ с Tkinter и Pillow (`PIL`) для иконки (необязательно)
- `pkexec` и работающий агент polkit (KDE/GNOME показывают системный запрос пароля администратора)
- `lsblk` (util-linux), `parted`, `mkfs.vfat` (dosfstools), `mount`/`umount` (util-linux)
- Интернет для загрузки OpenCore, кекстов и recovery-образа macOS с серверов Apple
- USB-флешка от 4 ГБ, которую можно стереть (точно не ваша флешка Ventoy или резервная копия)

Установка пакетов в Debian/Ubuntu:

```sh
sudo apt install python3-tk python3-pil pkexec parted dosfstools util-linux
```

Fedora:

```sh
sudo dnf install python3-tkinter python3-pillow polkit parted dosfstools util-linux
```

Arch:

```sh
sudo pacman -S tk python-pillow polkit parted dosfstools util-linux
```

### Запуск

Из папки репозитория:

```sh
./1401-linux
```

Ярлык на рабочем столе (создаёт `~/.local/share/applications/1401.desktop` с путём к этой папке):

```sh
./tools/install-linux-desktop.sh
```

Сканирования, сборки и загрузки хранятся в `~/.local/share/1401/` и `~/.cache/1401/`.

### Что делает мастер

1. **Проверить этот ПК** — сканирует процессор, плату, графику, сеть, накопители и таблицы ACPI. `pkexec` запросит
   права администратора: для чтения таблиц ACPI нужен root.
2. **Сборка установочных файлов** — выбирает новейшую поддерживаемую macOS, один раз скачивает OpenCore и кексты,
   собирает EFI и проверяет его валидатором OpenCore. Кнопка «Сохранить EFI в zip…» экспортирует только `EFI/`.
3. **Ваши шаги в BIOS** — руководство именно для этого ПК (предупреждения о BitLocker/RAID/Legacy, нужные параметры
   BIOS, клавиши загрузки, установка macOS, шаги для драйвера NVIDIA). Кнопка «Открыть иллюстрированное руководство
   в браузере» сохраняет `guide.html` рядом со сборкой.
4. **Создание macOS-флешки** — выберите USB-флешку; стирание и запись выполняет root-помощник через `pkexec`:
   recovery-образ, EFI, драйвер NullMoth при необходимости и приложение 1401 для Mac, если оно есть в комплекте.
   По завершении флешка размонтируется. Сам интерфейс работает от обычного пользователя и никогда не форматирует
   диски; root-помощник повторно проверяет целевой диск перед форматированием и отклоняет системные диски.
5. **Готово** — что делать при следующей загрузке.

Если `osrecovery.apple.com` всё же отвечает `403` в вашей сети (фикс keep-alive устраняет случайную ошибку 403
на стороне Apple на большинстве сетей), включите
«Использовать скачанный мной recovery-образ macOS (BaseSystem.dmg + .chunklist)», укажите папку с обоими файлами
(например, полученными в другой сети через утилиту загрузки recovery-образа) и запишите флешку локально.

### Выбор языка

- Выберите **English** или **Русский** в списке справа внизу. Выбор сохраняется в `~/.config/1401/settings.json`,
  действует после перезапуска, перестраивает все экраны и руководство по BIOS на выбранном языке и сохраняет текущее
  состояние сканирования/сборки/флешки.
- Язык также можно задать переменной `A1401_LANG=ru` (или `A1401_LANG=en`); иначе используется локаль системы,
  а при отсутствии перевода — английский.
- В создаваемом `guide.html` выставляется `<html lang="ru">` / `lang="en"`.
- Строки без перевода автоматически показываются на английском.

### Безопасность

- Не стирайте существующую флешку Ventoy или резервную копию. Приложение показывает список USB-дисков; сверьте
  устройство, модель и объём в окне подтверждения перед нажатием «Стереть и создать».
- Для USB-дисков больше 256 GiB нужно отдельно поставить галочку разрешения.
- В Linux-версии проверены сканирование оборудования, сборка и валидация EFI, создание руководства (английский/русский),
  переключение языка в интерфейсе и оркестрация записи флешки на моках (Gigabyte B450 AORUS ELITE / Ryzen 5 5600X /
  RTX 3060 Ti). Реальный путь форматирования и записи USB реализован; сначала проверьте его на запасной флешке.
- Изменение Secure Boot, CSM или режима накопителей может затронуть существующую Windows (ключ восстановления
  BitLocker!) или загрузчик Linux. Руководство об этом предупреждает; прошивка и BitLocker автоматически не меняются.

### Лицензия

1401 бесплатна на условиях **PolyForm Noncommercial License 1.0.0** (`LICENSE`). Сторонние компоненты сохраняют
собственные лицензии (`NOTICE.md`). Название NullMoth и логотип-мотылёк принадлежат NullMoth Systems.
