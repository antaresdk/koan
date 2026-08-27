"""
CredentialResourceToolsMixin — Credential store, resource connector, user profile tools.

Extracted from tools/__init__.py to reduce file size.
Mixed into ToolsManager via MRO.
"""

from logger import log
from rc_vision_login import _norm_bool


class CredentialResourceToolsMixin:
    """Credential, resource, and user profile tools."""

    # ─── Credential Store ───

    # --- Credential service auto-fix tables ---
    # Алиасы email-провайдеров: короткое/локализованное имя → каноничный домен
    _EMAIL_ALIASES = {
        # English short names
        "gmail": "gmail.com", "google": "gmail.com", "google mail": "gmail.com",
        "googlemail": "gmail.com",
        "outlook": "outlook.com", "microsoft": "outlook.com",
        "hotmail": "hotmail.com", "live": "live.com",
        "yahoo": "yahoo.com", "yahoo mail": "yahoo.com",
        "yandex": "yandex.ru", "yandex mail": "yandex.ru",
        "mail": "mail.ru", "mailru": "mail.ru", "mail ru": "mail.ru",
        "proton": "protonmail.com", "proton mail": "protonmail.com",
        "protonmail": "protonmail.com",
        "icloud": "icloud.com", "apple": "icloud.com", "apple mail": "icloud.com",
        "rambler": "rambler.ru", "aol": "aol.com",
        "zoho": "zoho.com", "zoho mail": "zoho.com",
        "tutanota": "tutanota.com", "tuta": "tutanota.com",
        "fastmail": "fastmail.com", "gmx": "gmx.com",
        # Russian / localized
        "яндекс": "yandex.ru", "яндекс почта": "yandex.ru",
        "яндекс.почта": "yandex.ru",
        "мейл": "mail.ru", "мэйл": "mail.ru", "мейл.ру": "mail.ru",
        "мейлру": "mail.ru", "мэйлру": "mail.ru", "мейл ру": "mail.ru",
        "рамблер": "rambler.ru",
    }
    # Общие слова для «почта» → всегда брать домен из email
    _GENERIC_EMAIL_TERMS = frozenset({
        "почта", "email", "e-mail", "mailbox", "mail box",
        "электронная почта", "емейл", "имейл", "эмейл",
        "inbox", "почтовый ящик", "рабочая почта", "личная почта",
        "корпоративная почта", "work email", "personal email",
    })
    # Домены известных email-провайдеров (для отлова service="gmail.com" при user@mail.ru)
    _EMAIL_PROVIDER_DOMAINS = frozenset({
        "gmail.com", "googlemail.com",
        "outlook.com", "hotmail.com", "live.com", "msn.com",
        "yahoo.com", "yahoo.co.uk", "yahoo.co.jp",
        "yandex.ru", "yandex.com", "ya.ru",
        "mail.ru", "inbox.ru", "list.ru", "bk.ru",
        "protonmail.com", "proton.me", "pm.me",
        "icloud.com", "me.com", "mac.com",
        "rambler.ru", "aol.com",
        "zoho.com", "tutanota.com", "tuta.io",
        "fastmail.com", "gmx.com", "gmx.de", "ukr.net",
    })
    # Webmail URL resolver: email domain → webmail inbox URL
    _WEBMAIL_URLS: dict[str, str] = {
        # Mail.ru group
        "mail.ru": "https://e.mail.ru/inbox/",
        "inbox.ru": "https://e.mail.ru/inbox/",
        "list.ru": "https://e.mail.ru/inbox/",
        "bk.ru": "https://e.mail.ru/inbox/",
        # Google
        "gmail.com": "https://mail.google.com/",
        "googlemail.com": "https://mail.google.com/",
        # Yandex
        "yandex.ru": "https://mail.yandex.ru/",
        "yandex.com": "https://mail.yandex.ru/",
        "ya.ru": "https://mail.yandex.ru/",
        # Microsoft
        "outlook.com": "https://outlook.live.com/",
        "hotmail.com": "https://outlook.live.com/",
        "live.com": "https://outlook.live.com/",
        "msn.com": "https://outlook.live.com/",
        # Others
        "yahoo.com": "https://mail.yahoo.com/",
        "rambler.ru": "https://mail.rambler.ru/",
        "protonmail.com": "https://mail.proton.me/",
        "proton.me": "https://mail.proton.me/",
        "pm.me": "https://mail.proton.me/",
        "icloud.com": "https://www.icloud.com/mail/",
        "me.com": "https://www.icloud.com/mail/",
        "zoho.com": "https://mail.zoho.com/",
        "tutanota.com": "https://app.tuta.com/",
        "tuta.io": "https://app.tuta.com/",
        "aol.com": "https://mail.aol.com/",
        "ukr.net": "https://mail.ukr.net/",
        "gmx.com": "https://www.gmx.com/mail/",
        "gmx.de": "https://www.gmx.net/mail/",
        "fastmail.com": "https://app.fastmail.com/",
    }

    @classmethod
    def _resolve_webmail_url(cls, service_or_email: str) -> str:
        """Resolve email domain/address → webmail URL. Returns '' if unknown."""
        s = service_or_email.lower().strip()
        # Extract domain from email address
        if "@" in s:
            s = s.split("@", 1)[1].strip()
        # Resolve alias first
        s = cls._EMAIL_ALIASES.get(s, s)
        return cls._WEBMAIL_URLS.get(s, "")

    def _credential_save(self, **kwargs):
        """Сохранить credential (пароль/токен/ключ).

        Параметры: service (обязателен), username, password, extra (dict).
        """
        cs = self.credential_store
        if cs is None:
            return {"success": False, "error": "CredentialStore не инициализирован"}
        service = kwargs.get("service", "")
        if not service:
            return {"success": False, "error": "Укажите service"}
        username = kwargs.get("username", "")

        # Auto-fix: если username — email, проверяем что service корректен
        # Три случая когда меняем service на домен из email:
        #   1) service — общее слово ("почта", "email", "рабочая почта")
        #   2) service — алиас email-провайдера, не совпадающий с доменом ("gmail" при user@mail.ru)
        #   3) service — домен email-провайдера, не совпадающий ("gmail.com" при user@mail.ru)
        # НЕ меняем если service — обычный сайт (github.com, vk, netflix и т.д.)
        original_service = service  # для auto_fixed
        if username and "@" in username:
            email_domain = username.split("@", 1)[1].strip().lower()
            # Только реальные домены (с TLD, отсекаем @telegramhandle)
            if "." in email_domain and len(email_domain) >= 4:
                service_lower = service.lower().strip()
                if service_lower != email_domain:
                    should_override = False
                    if service_lower in self._GENERIC_EMAIL_TERMS:
                        # "почта", "email" → всегда берём домен из email
                        should_override = True
                        log.warn("credentials", f"Общее имя '{service}' → домен '{email_domain}'")
                    elif service_lower in self._EMAIL_ALIASES:
                        resolved = self._EMAIL_ALIASES[service_lower]
                        if resolved != email_domain:
                            # Алиас указывает на другой провайдер ("gmail" при user@mail.ru)
                            should_override = True
                            log.warn("credentials",
                                     f"'{service}' (→'{resolved}') ≠ '{email_domain}' → '{email_domain}'")
                        else:
                            # Алиас совпал → нормализуем ("gmail" → "gmail.com" для user@gmail.com)
                            should_override = True
                    elif service_lower in self._EMAIL_PROVIDER_DOMAINS:
                        # Домен email-провайдера, но не тот ("gmail.com" при user@mail.ru)
                        should_override = True
                        log.warn("credentials", f"Email-провайдер '{service}' ≠ '{email_domain}' → '{email_domain}'")
                    # Если service не в трёх списках → это обычный сайт (github, vk, netflix...)
                    # с email как логином — НЕ трогаем
                    if should_override:
                        service = email_domain

        result = cs.save(
            service=service,
            username=username,
            password=kwargs.get("password", ""),
            extra=kwargs.get("extra"),
        )
        # Auto-fixed: сообщить что service был скорректирован
        if service != original_service:
            result["auto_fixed"] = True
            result["original_service"] = original_service
            result["corrected_service"] = service
            result["fix_message"] = f"service='{original_service}' → '{service}' (домен из email)"
        # Enrich response: webmail URL for email domains
        webmail = self._resolve_webmail_url(username or service)
        if webmail:
            result["webmail_url"] = webmail
            result["hint"] = f"Для открытия почты используй web_browser(url='{webmail}')"
        return result

    def _credential_get(self, **kwargs):
        """Получить credential по имени сервиса. Параметры: service."""
        cs = self.credential_store
        if cs is None:
            return {"success": False, "error": "CredentialStore не инициализирован"}
        service = kwargs.get("service", "")
        if not service:
            return {"success": False, "error": "Укажите service"}
        result = cs.get(service)
        # Enrich: webmail URL + username for email services
        if result.get("success"):
            username = result.get("username", "")
            webmail = self._resolve_webmail_url(username or service)
            if webmail:
                result["webmail_url"] = webmail
                result["hint"] = f"Для открытия почты используй web_browser(url='{webmail}')"
        return result

    def _credential_list(self, **kwargs):
        """Список сохранённых сервисов (без паролей). Параметры: нет."""
        cs = self.credential_store
        if cs is None:
            return {"success": False, "error": "CredentialStore не инициализирован"}
        return cs.list_services()

    def _credential_list_by_service(self, **kwargs):
        """Все credentials для домена. Параметры: domain."""
        cs = self.credential_store
        if cs is None:
            return {"success": False, "error": "CredentialStore не инициализирован"}
        domain = kwargs.get("domain", "")
        if not domain:
            return {"success": False, "error": "Укажите domain"}
        return cs.list_by_service(domain)

    def _credential_delete(self, **kwargs):
        """Удалить credential. Параметры: service."""
        cs = self.credential_store
        if cs is None:
            return {"success": False, "error": "CredentialStore не инициализирован"}
        service = kwargs.get("service", "")
        if not service:
            return {"success": False, "error": "Укажите service"}
        return cs.delete(service)

    def _credential_update(self, **kwargs):
        """Обновить credential. Параметры: service (обязателен), password, username, extra."""
        cs = self.credential_store
        if cs is None:
            return {"success": False, "error": "CredentialStore не инициализирован"}
        service = kwargs.get("service", "")
        if not service:
            return {"success": False, "error": "Укажите service"}
        return cs.update(
            service=service,
            password=kwargs.get("password"),
            username=kwargs.get("username"),
            extra=kwargs.get("extra"),
        )

    # ─── Resource Connector (проверка и подключение к ресурсам) ───

    def _resource_status(self, **kwargs):
        """Статус всех ресурсов: credentials, enabled, тип. Без подключения."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        statuses = rc.get_resources_status()
        return {"success": True, "resources": statuses, "count": len(statuses)}

    def _resource_check(self, **kwargs):
        """Проверить доступность URL ресурса headless."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        url = kwargs.get("url", "")
        domain = kwargs.get("domain", "")
        resource_id = kwargs.get("resource_id")
        access_point_id = kwargs.get("access_point_id", "")
        if not any((url, domain, resource_id, access_point_id)):
            return {"success": False, "error": "Укажите url, domain, resource_id или access_point_id"}
        label = kwargs.get("label", url[:50] if url else str(domain or resource_id or access_point_id))
        result = rc.check_resource(
            url=url,
            resource_id=resource_id,
            domain=domain,
            access_point_id=access_point_id,
            label=label,
        )
        out = result.to_dict()
        out["success"] = True
        return out

    def _resource_connect(self, **kwargs):
        """Подключиться к ресурсу (auto_login → vision_login)."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        url = kwargs.get("url", "")
        domain = kwargs.get("domain", "")
        resource_id = kwargs.get("resource_id")
        access_point_id = kwargs.get("access_point_id", "")
        cred_service = kwargs.get("credential_service", "")
        if not any((url, domain, resource_id, access_point_id)):
            return {"success": False, "error": "Укажите url, domain, resource_id или access_point_id"}
        label = kwargs.get("label", url[:50] if url else str(domain or resource_id or access_point_id))
        result = rc.connect_resource(
            url=url,
            resource_id=resource_id,
            domain=domain,
            access_point_id=access_point_id,
            label=label,
            credential_service=cred_service,
        )
        out = result.to_dict()
        out["success"] = result.ok
        return out

    def _resource_fetch(self, **kwargs):
        """Полный цикл: check → connect → fetch."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        url = kwargs.get("url", "")
        domain = kwargs.get("domain", "")
        resource_id = kwargs.get("resource_id")
        access_point_id = kwargs.get("access_point_id", "")
        if not any((url, domain, resource_id, access_point_id)):
            return {"success": False, "error": "Укажите url, domain, resource_id или access_point_id"}
        label = kwargs.get("label", url[:50] if url else str(domain or resource_id or access_point_id))
        cred_service = kwargs.get("credential_service", "")
        requires_auth = kwargs.get("requires_auth", True)
        if isinstance(requires_auth, str):
            requires_auth = requires_auth.lower() not in ("false", "0", "no")
        result = rc.fetch_resource(
            url=url,
            resource_id=resource_id,
            domain=domain,
            access_point_id=access_point_id,
            credential_service=cred_service,
            requires_auth=requires_auth,
            label=label,
        )
        out = result.to_dict()
        out["success"] = result.ok
        out["items"] = result.items
        return out

    def _refresh_session_state(self, **kwargs):
        """Явно обновить session_state для выбранного resource/access point."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        url = kwargs.get("url", "")
        domain = kwargs.get("domain", "")
        resource_id = kwargs.get("resource_id")
        access_point_id = kwargs.get("access_point_id", "")
        if not any((url, domain, resource_id, access_point_id)):
            return {"success": False, "error": "Укажите url, domain, resource_id или access_point_id"}
        label = kwargs.get("label", url[:50] if url else str(domain or resource_id or access_point_id))
        return rc.refresh_session_state(
            url=url,
            resource_id=resource_id,
            domain=domain,
            access_point_id=access_point_id,
            label=label,
            credential_service=kwargs.get("credential_service", ""),
            requires_auth=kwargs.get("requires_auth"),
            account_username=kwargs.get("account_username", ""),
            account_label=kwargs.get("account_label", ""),
        )

    def _capability_list(self, **kwargs):
        """Список встроенных orchestration capabilities для ресурса."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        items = rc.list_capabilities(
            resource_id=kwargs.get("resource_id"),
            domain=kwargs.get("domain", ""),
            access_point_id=kwargs.get("access_point_id", ""),
        )
        return {"success": True, "capabilities": items, "count": len(items)}

    def _recipe_list(self, **kwargs):
        """Список orchestration recipes для ресурса/access point."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        items = rc.list_recipes(
            resource_id=kwargs.get("resource_id"),
            domain=kwargs.get("domain", ""),
            access_point_id=kwargs.get("access_point_id", ""),
            capability_id=kwargs.get("capability_id", ""),
        )
        return {"success": True, "recipes": items, "count": len(items)}

    def _capability_execute(self, **kwargs):
        """Выполнить orchestration capability через current ResourceConnector runtime."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        url = kwargs.get("url", "")
        domain = kwargs.get("domain", "")
        resource_id = kwargs.get("resource_id")
        access_point_id = kwargs.get("access_point_id", "")
        if not any((url, domain, resource_id, access_point_id)):
            return {"success": False, "error": "Укажите url, domain, resource_id или access_point_id"}
        capability_id = kwargs.get("capability_id", "")
        goal = kwargs.get("goal", "")
        if not any((capability_id, goal)):
            return {"success": False, "error": "Укажите capability_id или goal"}
        label = kwargs.get("label", url[:50] if url else str(domain or resource_id or access_point_id))
        return rc.execute_capability(
            url=url,
            resource_id=resource_id,
            domain=domain,
            access_point_id=access_point_id,
            label=label,
            credential_service=kwargs.get("credential_service", ""),
            requires_auth=kwargs.get("requires_auth"),
            account_username=kwargs.get("account_username", ""),
            account_label=kwargs.get("account_label", ""),
            capability_id=capability_id,
            goal=goal,
            input_data=kwargs.get("input_data"),
            dry_run=_norm_bool(kwargs.get("dry_run", False)),
        )

    def _navigator_apply(self, **kwargs):
        """Применить strict navigator decision и сохранить learned transition/recipe draft."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        decision = kwargs.get("decision")
        if not decision:
            return {"success": False, "error": "Укажите decision"}
        return rc.apply_navigation_decision(
            url=kwargs.get("url", ""),
            resource_id=kwargs.get("resource_id"),
            domain=kwargs.get("domain", ""),
            access_point_id=kwargs.get("access_point_id", ""),
            label=kwargs.get("label", ""),
            credential_service=kwargs.get("credential_service", ""),
            requires_auth=kwargs.get("requires_auth"),
            account_username=kwargs.get("account_username", ""),
            account_label=kwargs.get("account_label", ""),
            capability_id=kwargs.get("capability_id", ""),
            goal=kwargs.get("goal", ""),
            observation=kwargs.get("observation"),
            decision=decision,
        )

    def _surface_detect(self, **kwargs):
        """Сделать runtime probe и вернуть detected surface + observation packet."""
        rc = self.resource_connector
        if rc is None:
            return {"success": False, "error": "ResourceConnector не инициализирован"}
        url = kwargs.get("url", "")
        domain = kwargs.get("domain", "")
        resource_id = kwargs.get("resource_id")
        access_point_id = kwargs.get("access_point_id", "")
        if not any((url, domain, resource_id, access_point_id)):
            return {"success": False, "error": "Укажите url, domain, resource_id или access_point_id"}
        label = kwargs.get("label", url[:50] if url else str(domain or resource_id or access_point_id))
        result = rc.check_resource(
            url=url,
            resource_id=resource_id,
            domain=domain,
            access_point_id=access_point_id,
            label=label,
        )
        return {
            "success": result.ok,
            "status": result.status.value,
            "resource": result.resource,
            "surface": result.content.get("surface", {}),
            "observation": result.content.get("observation", {}),
            "recipe": result.content.get("recipe", {}),
            "error": result.error,
        }

    # ─── User Profile (настройки пользователя) ───

    def _user_profile_set(self, **kwargs):
        """Сохранить/обновить настройки профиля пользователя."""
        em = self.entity_manager
        if em is None:
            return {"success": False, "error": "EntityManager не инициализирован"}

        # Ensure type exists
        try:
            types = em.list_types()
            has_type = any(t.get("type_id") == "user_profile"
                          for t in types.get("types", []))
            if not has_type:
                em.create_type(
                    "user_profile", "Профиль пользователя",
                    description_text="Настройки: страна, код, локаль, tz")
        except Exception:
            pass

        # Build data from kwargs
        data = {}
        for key in ("country", "country_code", "locale", "timezone"):
            val = kwargs.get(key, "")
            if val:
                data[key] = val

        if not data:
            return {"success": False,
                    "error": "Укажите хотя бы один параметр: "
                             "country, country_code, locale, timezone"}

        # Upsert: find existing 'default' profile or create
        try:
            result = em.list_entries(
                "user_profile", filter_field="title",
                filter_value="default", fields=["*"], limit=1)
            items = result.get("items", [])
            if items:
                existing = items[0]
                merged = existing.get("data", {})
                merged.update(data)
                em.update_entry("user_profile", existing["id"],
                                data=merged)
                return {"success": True, "result": "Профиль обновлён",
                        "profile": merged}
            else:
                em.add_entry("user_profile", "default", data=data)
                return {"success": True, "result": "Профиль создан",
                        "profile": data}
        except Exception as e:
            return {"success": False, "error": str(e)}
