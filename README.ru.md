# 1401 (Linux-издание)

[English](README.md) | **Русский** | [Подробно о Linux-порте](README-LINUX.md)

Установите macOS на свой обычный ПК — это обратный аналог Boot Camp. Данный форк добавляет **нативную поддержку Linux** (без Windows и без Wine), **тёмный интерфейс на Tkinter** с переключением языка **English / Русский** и исправление ошибки `HTTP 403` от `osrecovery.apple.com`.

- **Скачать готовую версию:** [страница релизов форка](https://github.com/Edqsws/1401/releases)
- **Оригинальный проект (Windows):** [nullmoth/1401](https://github.com/nullmoth/1401)
- **1401 для Mac** (установка и обновление драйвера NVIDIA в macOS): [релизы nvidia-macos-driver](https://github.com/nullmoth/nvidia-macos-driver/releases) (`1401-Mac-<version>.dmg`)
- **Документация оригинала:** [CHANGELOG.md](CHANGELOG.md), [устранение проблем](docs/TROUBLESHOOTING.md), [как это работает](docs/HOW-IT-WORKS.md)
- **Руководство OpenCore (ручная установка):** [dortania.github.io/OpenCore-Install-Guide](https://dortania.github.io/OpenCore-Install-Guide/)

## Что нового в Linux-форке

- **Работает нативно на Linux** — без Windows и без Wine. Сканирование железа выполняется через `sysfs`/`ACPI` (запрос прав администратора через `pkexec`).
- **Современный тёмный интерфейс (Tkinter)** — верхняя панель шагов (`1. Проверка › 2. Сборка › 3. BIOS › 4. Флешка › 5. Готово`), карточки, расширенная таблица USB-дисков, красная кнопка для стирания флешки.
- **Живой прогресс записи** — на этапах проверки, копирования `1401.app`, `sync` и размонтирования полоса прогресса переходит в бегущий режим и пишутся явные `STEP`-сообщения, чтобы не казалось, что окно зависло.
- **Язык English / Русский** — переключатель справа внизу окна; выбор сохраняется в `~/.config/1401/settings.json` (также можно задать `A1401_LANG=ru` или `A1401_LANG=en`).
- **Фикс `osrecovery.apple.com` HTTP 403** — `GET /` и `POST /InstallationPayload/RecoveryImage` теперь выполняются в одном keep-alive соединении, чтобы session cookie не попадала на другой серверный узел Apple.

## Быстрый старт (Linux)

### Требования
- Python 3 с `tkinter` (и желательно `Pillow` для иконки окна).
- `pkexec` + запущенный агент PolicyKit (например, `polkit-kde-authentication-agent-1`).
- Системные утилиты: `lsblk`, `parted`, `partprobe`, `wipefs`, `mkfs.vfat`, `mount`/`umount`, `blockdev` (`util-linux`, `parted`, `dosfstools`).

### Запуск
1. Скачайте архив **Source code (tar.gz)** или **Source code (zip)** со [страницы релизов](https://github.com/Edqsws/1401/releases) и распакуйте (либо склонируйте репозиторий):
   ```bash
   git clone https://github.com/Edqsws/1401.git
   cd 1401
   ```
2. Запустите мастер:
   ```bash
   ./1401-linux
   ```
3. По желанию добавьте ярлык в меню приложений:
   ```bash
   ./tools/install-linux-desktop.sh
   ```

## Как пользоваться

1. Нажмите **«Проверить этот ПК»** — программа считает железо и таблицы ACPI (система запросит пароль администратора).
2. Нажмите **«Собрать»** — движок соберёт OpenCore EFI под ваш ПК и проверит его валидатором `ocvalidate`. Готовый EFI можно сохранить в `.zip`.
3. Изучите **«Ваши шаги в BIOS»** (также открывается в браузере как `guide.html`).
4. Подключите **чистую USB-флешку от 4 ГБ** (всё на ней будет стёрто!), выберите её в списке, нажмите **«Стереть и создать»** и дождитесь завершения и размонтирования.
5. Перезагрузите ПК, примените настройки BIOS, загрузитесь с флешки и выберите установщик macOS в меню OpenCore.
6. Если у вас видеокарта NVIDIA (GTX 16 и новее): после запуска macOS откройте папку `NullMoth` на флешке и запустите `1401.app`.

## Важно о безопасности

- Запись **полностью стирает** выбранную USB-флешку. Не выбирайте флешку с важными данными или Ventoy.
- Помощник `pkexec` повторно проверяет, что выбран именно USB-диск без системных разделов (`/`, `/home`, `/boot`, swap), не read-only и не меньше 2 GiB.
- Если `osrecovery.apple.com` всё же недоступен в вашей сети, можно указать локальную папку с `BaseSystem.dmg` и `.chunklist`.
- Перед изменением Secure Boot, CSM или режима SATA/NVMe сохраните ключ восстановления BitLocker (если стоит Windows).

## Проверено вживую

Полный цикл — скан железа, сборка и валидация EFI (`macOS 15 Sequoia`), загрузка recovery-образа от Apple (после keep-alive фикса `403`), запись, проверка и размонтирование USB-флешки — проверен на:
- **Gigabyte B450 AORUS ELITE** · **AMD Ryzen 5 5600X** · **NVIDIA RTX 3060 Ti** · **Realtek ALC897** · **RTL8111**

## Лицензия

Проект распространяется на условиях **PolyForm Noncommercial License 1.0.0** (`LICENSE`). Сторонние компоненты сохраняют собственные лицензии (`NOTICE.md`). Название NullMoth и логотип принадлежат NullMoth Systems.
