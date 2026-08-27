"""
monitor.py — режим фонового мониторинга каналов взаимодействия.

Периодически проверяет каналы (channels entity type) пользователя:
группы, чаты, inbox, ленты — группируя по ресурсам для
эффективного использования браузерных сессий.

Для каждого канала:
1. Навигация по channel_url (браузер)
2. extract_feed() → извлечение ленты
3. Diff с last_item_id → определение новых элементов
4. Обновление last_check, unread_count
5. Уведомление в зависимости от notify_level (realtime → toast, digest → накопление)
"""

from datetime import datetime
from typing import Dict, List
from collections import defaultdict
import time

from logger import log

try:
    from rc_login_graph import record_resource_access as _record_access_to_graph
except Exception:  # pragma: no cover
    _record_access_to_graph = None  # type: ignore[assignment]


class MonitorMixin:
    """Mixin: режим фонового мониторинга каналов."""

    def _do_monitor(self):
        """Основная точка входа для режима мониторинга.

        1. Читает channels с monitor_enabled=True
        2. Фильтрует по monitor_interval_min (пропускает недавно проверенные)
        3. Группирует по resource_domain (одна сессия браузера на ресурс)
        4. Для каждой группы: check → navigate → extract_feed → diff → notify
        5. Обновляет last_check, unread_count
        """
        em = getattr(self, '_entity_manager', None)
        if not em:
            log.warn("monitor", "EntityManager недоступен")
            return

        # ── 0. Проверить неизученные устройства ──
        self._monitor_unexplored_devices(em)

        if not em.has_type("channels"):
            log.data("monitor", "entity", "Тип 'channels' не создан, пропускаем")
            return

        # ── 1. Загрузить активные каналы ──
        result = em.list_entries("channels", limit=200, fields=["*"])
        all_channels = result.get("items", [])
        if not all_channels:
            log.data("monitor", "channels", "Нет каналов для мониторинга")
            return

        # ── 2. Фильтрация: enabled + active + интервал истёк ──
        now = datetime.now()
        due_channels = []
        for ch in all_channels:
            d = ch.get("data", {})
            if not d.get("monitor_enabled", True):
                continue
            if d.get("status", "active") != "active":
                continue

            # Проверить интервал
            interval_min = d.get("monitor_interval_min", 15)
            last_check_str = d.get("last_check", "")
            if last_check_str:
                try:
                    last_check = datetime.fromisoformat(last_check_str)
                    elapsed_min = (now - last_check).total_seconds() / 60
                    if elapsed_min < interval_min:
                        continue  # Ещё рано проверять
                except (ValueError, TypeError):
                    pass  # Невалидная дата — проверяем

            due_channels.append(ch)

        if not due_channels:
            log.data("monitor", "channels",
                     f"Все {len(all_channels)} каналов проверены недавно, пропуск")
            return

        # ── 3. Группировка по resource_domain ──
        by_domain: Dict[str, List[dict]] = defaultdict(list)
        for ch in due_channels:
            domain = ch.get("data", {}).get("resource_domain", "unknown")
            by_domain[domain].append(ch)

        log.action("monitor",
                   f"📡 Мониторинг: {len(due_channels)} каналов "
                   f"в {len(by_domain)} ресурсах")

        # ── 4. Проверка каждой группы ──
        total_new = 0
        checked = 0

        for domain, channels in by_domain.items():
            if self._interrupted():
                break

            try:
                new_count = self._monitor_domain_channels(domain, channels)
                total_new += new_count
                checked += len(channels)
            except Exception as e:
                log.warn("monitor", f"Ошибка мониторинга {domain}: {e}")
                # Пометить каналы как error
                for ch in channels:
                    try:
                        em.update_entry("channels", ch["id"],
                                        data={"status": "error",
                                              "last_check": now.isoformat()})
                    except Exception:
                        pass

        log.ok("monitor",
               f"📡 Мониторинг завершён: проверено {checked}/{len(due_channels)} каналов, "
               f"найдено {total_new} новых элементов")

        # Feed-запись о результатах
        if total_new > 0 and hasattr(self, '_push_feed'):
            self._push_feed(
                "monitor_complete",
                f"📡 Мониторинг: {total_new} новых элементов",
                f"Проверено {checked} каналов в {len(by_domain)} ресурсах. "
                f"Найдено {total_new} новых элементов.",
                {"checked": checked, "new_items": total_new,
                 "domains": list(by_domain.keys())},
                source="background",
            )

    def _monitor_domain_channels(self, domain: str, channels: List[dict]) -> int:
        """Проверить все каналы одного ресурса (одна браузерная сессия).

        Args:
            domain: домен ресурса (vk.com, mail.ru, ...)
            channels: список channel entries для этого домена

        Returns:
            Количество найденных новых элементов.
        """
        em = getattr(self, '_entity_manager', None)
        tm = getattr(self, '_tools_manager', None)
        if not em or not tm:
            return 0

        now_iso = datetime.now().isoformat()
        total_new = 0

        # Проверяем resource_connect для домена (если нужна авторизация)
        rc = getattr(self, '_resource_connector', None)
        if rc:
            # Ищем ресурс по домену
            try:
                resources = rc.list_resources(enabled_only=True)
                resource = next(
                    (r for r in resources if r.get("domain") == domain), None)
                if resource and resource.get("requires_auth", True):
                    # Проверяем доступность ресурса
                    check_result = rc.check(resource)
                    if check_result and not check_result.ok:
                        log.warn("monitor",
                                 f"Ресурс {domain} недоступен: {check_result.status}")
                        return 0
            except Exception as e:
                log.warn("monitor", f"Ошибка проверки ресурса {domain}: {e}")

        for ch in channels:
            if self._interrupted():
                break

            ch_id = ch["id"]
            d = ch.get("data", {})
            channel_url = d.get("channel_url", "")
            channel_name = d.get("channel_name", d.get("channel_type", f"#{ch_id}"))

            if not channel_url:
                continue

            try:
                # Открыть страницу и извлечь ленту
                feed_result = tm.call(
                    "plugin:web_browser",
                    action="extract_feed",
                    url=channel_url,
                    headless="true",
                )

                if not feed_result.get("success"):
                    log.warn("monitor",
                             f"  ✗ {channel_name}: {feed_result.get('error', '?')[:60]}")
                    em.update_entry("channels", ch_id,
                                    data={"last_check": now_iso})
                    if _record_access_to_graph is not None:
                        try:
                            _record_access_to_graph(
                                em, url=channel_url, kind="monitor",
                                success=False, label=channel_name)
                        except Exception:
                            pass
                    continue

                # Получить items из ленты
                items = feed_result.get("items", [])
                _feed_text = feed_result.get("text", "")

                # Diff: определить новые элементы
                last_item_id = d.get("last_item_id", "")
                new_items = self._monitor_diff_items(items, last_item_id)
                new_count = len(new_items) if new_items else 0

                # Обновить канал
                update_data = {
                    "last_check": now_iso,
                    "status": "active",
                }
                if items:
                    # Сохраняем ID первого элемента (самого нового)
                    first_id = (items[0].get("id")
                                or items[0].get("title", "")[:50]
                                or items[0].get("url", "")[:50])
                    if first_id:
                        update_data["last_item_id"] = str(first_id)

                if new_count > 0:
                    update_data["unread_count"] = (
                        d.get("unread_count", 0) + new_count)
                    total_new += new_count

                em.update_entry("channels", ch_id, data=update_data)

                if _record_access_to_graph is not None:
                    try:
                        _record_access_to_graph(
                            em, url=channel_url, kind="monitor",
                            success=True, label=channel_name)
                    except Exception:
                        pass

                # Уведомление
                notify_level = d.get("notify_level", "digest")
                if new_count > 0 and notify_level == "realtime":
                    self._monitor_notify_realtime(
                        ch, new_items, channel_name, domain)

                status = f"✓ +{new_count}" if new_count > 0 else "✓ 0 new"
                log.data("monitor", "check",
                         f"  {status} {channel_name} ({domain})")

            except Exception as e:
                log.warn("monitor",
                         f"  ✗ {channel_name}: {str(e)[:60]}")
                try:
                    em.update_entry("channels", ch_id,
                                    data={"last_check": now_iso})
                except Exception:
                    pass
                if _record_access_to_graph is not None:
                    try:
                        _record_access_to_graph(
                            em, url=channel_url, kind="monitor",
                            success=False, label=channel_name,
                            note=f"exception: {str(e)[:60]}")
                    except Exception:
                        pass

        # Закрыть браузер
        try:
            tm.call("plugin:web_browser", action="close")
        except Exception:
            pass

        return total_new

    def _monitor_diff_items(self, items: list, last_item_id: str) -> list:
        """Определить новые элементы с момента last_item_id.

        Args:
            items: элементы ленты (от нового к старому)
            last_item_id: ID/hash последнего известного элемента

        Returns:
            Список новых элементов (до last_item_id).
        """
        if not last_item_id or not items:
            return []  # Первая проверка — не считаем всё новым

        new = []
        for item in items:
            item_id = (item.get("id")
                       or item.get("title", "")[:50]
                       or item.get("url", "")[:50])
            if str(item_id) == str(last_item_id):
                break
            new.append(item)

        return new

    def _monitor_notify_realtime(self, channel: dict, new_items: list,
                                  channel_name: str, domain: str):
        """Отправить real-time уведомление о новых элементах."""
        tm = getattr(self, '_tools_manager', None)
        count = len(new_items)

        # Toast уведомление
        if tm:
            try:
                summary_parts = []
                for item in new_items[:3]:
                    title = item.get("title", item.get("text", ""))[:60]
                    if title:
                        summary_parts.append(title)
                summary = "\n".join(summary_parts) if summary_parts else f"{count} элементов"

                tm.call("gui_toast",
                        message=f"📡 {channel_name}: +{count}\n{summary}",
                        level="info")
            except Exception:
                pass

        # Feed-запись
        if hasattr(self, '_push_feed'):
            self._push_feed(
                "monitor_alert",
                f"📡 {channel_name} ({domain}): +{count} новых",
                "\n".join(
                    f"• {i.get('title', i.get('text', '?'))[:80]}"
                    for i in new_items[:5]
                ),
                {"channel_id": channel["id"],
                 "channel_name": channel_name,
                 "domain": domain,
                 "new_count": count},
                source="background",
            )

    # ── Device exploration ──────────────────────────────

    def _monitor_unexplored_devices(self, em):
        """Проверить satellite_device без device_knowledge → создать задачу explore."""
        if not em.has_type("satellite_device"):
            return

        devices = em.list_entries("satellite_device", limit=50, fields=["*"])
        device_items = devices.get("items", [])
        if not device_items:
            return

        # Собрать уже изученные device_hint / device_name
        known_hints = set()
        if em.has_type("device_knowledge"):
            knowledge = em.list_entries("device_knowledge", limit=50, fields=["*"])
            for k in knowledge.get("items", []):
                kd = k.get("data", {})
                known_hints.add((kd.get("device_hint") or "").lower())
                known_hints.add((kd.get("device_name") or "").lower())
                known_hints.add((k.get("title") or "").lower())

        known_hints.discard("")

        # Найти устройства без карты знаний
        unexplored = []
        for dev in device_items:
            dd = dev.get("data", {})
            dev_name = (dd.get("device_name") or dev.get("title") or "").lower()
            dev_hint = (dd.get("device_hint") or "").lower()
            if dev_name in known_hints or dev_hint in known_hints:
                continue
            unexplored.append(dev)

        if not unexplored:
            return

        # Проверяем: нет ли уже задачи на изучение
        ts = getattr(self, '_task_stack', None)
        if not ts:
            return

        for dev in unexplored:
            dd = dev.get("data", {})
            dev_name = dd.get("device_name") or dev.get("title") or "устройство"
            dev_hint = dd.get("device_hint") or dev_name

            task_title = f"Изучить устройство: {dev_name}"

            # Дубли блокируем по pending. После fail разрешаем повтор,
            # но не чаще чем раз в 30 минут — иначе при системной причине
            # (lockscreen без PIN) генерим десятки failed-задач за минуты,
            # что триггерит Tool Gap Detector ложными провалами.
            try:
                pending_tasks = ts.list_items(status="pending") \
                    if hasattr(ts, 'list_items') else []
            except Exception:
                pending_tasks = []
            needle = task_title.lower()
            already_pending = any(
                needle in (t.get("title") or "").lower()
                for t in pending_tasks
            )
            if already_pending:
                continue

            # Cooldown по последнему провалу
            try:
                failed_tasks = ts.list_items(status="failed") \
                    if hasattr(ts, 'list_items') else []
            except Exception:
                failed_tasks = []
            now_ts = time.time()
            recent_fail = False
            for t in failed_tasks:
                if needle not in (t.get("title") or "").lower():
                    continue
                ts_str = t.get("completed_at") or ""
                try:
                    fail_ts = time.mktime(time.strptime(
                        ts_str, "%Y-%m-%d %H:%M:%S"))
                except Exception:
                    continue
                if now_ts - fail_ts < 1800:  # 30 мин
                    recent_fail = True
                    break
            if recent_fail:
                continue

            ts.add(
                title=task_title,
                description=(
                    f"Новое устройство подключено: {dev_name}.\n"
                    f"Запусти satellite_explore action=explore device_hint=\"{dev_hint}\" "
                    f"для систематического изучения экранов и построения карты приложений.\n"
                    f"После изучения сохрани свойства через satellite_explore action=update_map."
                ),
                source="monitor",
                priority="normal",
            )

            log.action("monitor",
                       f"📱 Создана задача: изучить устройство «{dev_name}»")

            if hasattr(self, '_push_feed'):
                self._push_feed(
                    "device_explore_scheduled",
                    f"📱 Запланировано изучение: {dev_name}",
                    "Обнаружено неизученное устройство. Задача на изучение создана.",
                    {"device_name": dev_name, "device_hint": dev_hint},
                    source="background",
                )
