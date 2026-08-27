"""web_browser.signals — captcha/2FA/verification detection.

Pure functions and signal lists, no dependencies on web_browser globals.
"""

_CAPTCHA_SIGNALS = [
    "captcha", "recaptcha", "hcaptcha", "я не робот", "не робот",
    "i'm not a robot", "i am not a robot", "not a robot",
    "verify you are human", "проверяем, что вы",
    "подтвердите что вы не робот", "проверка безопасности",
    "security check", "challenge", "smartcaptcha",
]

_2FA_SIGNALS = [
    "код подтверждения", "verification code", "двухфакторн",
    "2fa", "two-factor", "authenticator", "одноразовый код",
    "one-time code", "otp", "отправили код", "we sent a code",
    "введите код", "enter the code", "enter code", "код из sms",
    "sms code", "код из приложения",
]

# Сигналы верификации: подтверждение через устройство/камеру/приложение/push.
# Отличаются от captcha и 2FA тем, что пользователь должен подтвердить
# на другом устройстве или в приложении (VK ID, Telegram, Google и др.).
_VERIFICATION_SIGNALS = [
    "подтвердите вход", "confirm login", "confirm sign",
    "verify your identity", "подтвердите, что это вы",
    "наведите камеру", "qr-код", "qr код", "qr code",
    "откройте приложение", "open the app", "open your app",
    "используйте приложение", "use the app",
    "отправили уведомление", "мы отправили", "we sent",
    "подтвердите в приложении", "confirm in app",
    "подтверждение входа", "login confirmation",
    "одобрите вход", "approve the login", "approve sign",
    "проверьте телефон", "check your phone", "check your device",
    "push-уведомлен", "push notification",
    "vk id", "vkid",
    "другим способом", "another way", "try another",
    "получить код", "get a code", "запросить код",
    "отсканируйте", "scan the", "scan qr",
]


def _detect_login_obstacle_in_pw(page):
    """Определить тип препятствия при входе.

    Возвращает dict: {obstacle: 'captcha'|'2fa'|'verification'|'login_page'|None, details: str}
    """
    try:
        text = (page.evaluate("document.body.innerText || ''") or "").lower()
    except Exception:
        return {"obstacle": None, "details": ""}

    text_short = text[:5000]

    # Проверяем captcha
    for signal in _CAPTCHA_SIGNALS:
        if signal in text_short:
            return {"obstacle": "captcha", "details": signal}

    # Проверяем 2FA
    for signal in _2FA_SIGNALS:
        if signal in text_short:
            return {"obstacle": "2fa", "details": signal}

    # Проверяем верификацию через устройство/приложение/камеру
    for signal in _VERIFICATION_SIGNALS:
        if signal in text_short:
            return {"obstacle": "verification", "details": signal}

    # Проверяем наличие формы входа (всё ещё на странице логина)
    has_password = False
    try:
        has_password = page.query_selector(
            'input[type="password"]:not([style*="display:none"])'
        ) is not None
    except Exception:
        pass

    if has_password:
        return {"obstacle": "login_page", "details": "password field still visible"}

    return {"obstacle": None, "details": ""}
