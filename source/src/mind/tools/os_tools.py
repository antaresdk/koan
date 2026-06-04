"""
Koan Tools: OS Management

Инструменты сознания для управления операционной систоанй:
- Процессы: список, детали, убить, запустить
- Сервисы: список, статус, старт/стоп
- Сеть: порты, соединения, HTTP-запросы
- Окна: список, фокус, управление (Windows)
- Пакеты: winget/choco/pip list
- Переменные окружения: чтение, установка
- Буфер обмена: чтение, запись
- Планировщик: запланированные задачи
- Мост Koan↔VSCode: файловый обмен данными
"""

import json
import os
import platform
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional


class OsTools:
    """Инструменты для управления ОС."""

    def __init__(self, workspace: Optional[str] = None, data_root: Optional[str] = None):
        self.workspace = Path(workspace) if workspace else Path.cwd()
        self.data_root = Path(data_root) if data_root else self.workspace
        self._bridge_dir = self.data_root / "_bridge"
        self._bridge_dir.mkdir(parents=True, exist_ok=True)
        self._is_windows = platform.system() == "Windows"

    # ═══════════════════════════════════════════════
    #  Процессы
    # ═══════════════════════════════════════════════

    def process_list(self, name: str = "", sort_by: str = "memory", window: str = "") -> Dict[str, Any]:
        """Список процессов. Фильтр по имени/заголовку окна, сортировка по memory/cpu/name."""
        try:
            if self._is_windows:
                cmd = (
                    'powershell -NoProfile -Command "Get-Process | '
                    'Select-Object Id,ProcessName,WorkingSet64,CPU,Path,MainWindowTitle | '
                    'ConvertTo-Json -Compress"'
                )
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
                items = json.loads(r.stdout) if r.stdout.strip() else []
                if not isinstance(items, list):
                    items = [items]
                processes = []
                for p in items:
                    pname = p.get("ProcessName", "")
                    wtitle = p.get("MainWindowTitle") or ""
                    if name and name.lower() not in pname.lower():
                        continue
                    if window and window.lower() not in wtitle.lower():
                        continue
                    entry = {
                        "pid": p.get("Id"),
                        "name": pname,
                        "memory_mb": round((p.get("WorkingSet64") or 0) / 1048576, 1),
                        "cpu_s": round(p.get("CPU") or 0, 1),
                        "path": p.get("Path") or "",
                    }
                    if wtitle:
                        entry["window"] = wtitle
                    processes.append(entry)
            else:
                cmd = "ps aux --no-headers"
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
                processes = []
                for line in r.stdout.strip().split("\n"):
                    parts = line.split(None, 10)
                    if len(parts) < 11:
                        continue
                    pname = parts[10]
                    if name and name.lower() not in pname.lower():
                        continue
                    processes.append({
                        "pid": int(parts[1]),
                        "name": pname,
                        "memory_mb": round(float(parts[5]) / 1024, 1),
                        "cpu_pct": float(parts[2]),
                    })

            # Сортировка
            key_map = {"memory": "memory_mb", "cpu": "cpu_s", "name": "name"}
            sk = key_map.get(sort_by, "memory_mb")
            processes.sort(key=lambda x: x.get(sk, 0), reverse=(sk != "name"))

            return {"success": True, "count": len(processes), "processes": processes[:50]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def process_detail(self, pid: int) -> Dict[str, Any]:
        """Детальная информация о процессе по PID."""
        try:
            pid = int(pid)
            if self._is_windows:
                cmd = (
                    f'powershell -NoProfile -Command "Get-Process -Id {pid} '
                    '-ErrorAction Stop | Select-Object '
                    'Id,ProcessName,WorkingSet64,CPU,StartTime,Path,MainWindowTitle,Threads,Handles | '
                    'ConvertTo-Json -Compress"'
                )
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
                if r.returncode != 0:
                    return {"success": False, "error": f"Процесс {pid} не найден"}
                p = json.loads(r.stdout)
                return {
                    "success": True,
                    "pid": p.get("Id"),
                    "name": p.get("ProcessName"),
                    "memory_mb": round((p.get("WorkingSet64") or 0) / 1048576, 1),
                    "cpu_s": round(p.get("CPU") or 0, 1),
                    "path": p.get("Path") or "",
                    "window": p.get("MainWindowTitle") or "",
                    "threads": len(p.get("Threads") or []),
                    "handles": p.get("Handles") or 0,
                    "started": str(p.get("StartTime") or ""),
                }
            else:
                cmd = f"ps -p {pid} -o pid,comm,rss,pcpu,etime,args --no-headers"
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
                if not r.stdout.strip():
                    return {"success": False, "error": f"Процесс {pid} не найден"}
                parts = r.stdout.strip().split(None, 5)
                return {
                    "success": True, "pid": int(parts[0]),
                    "name": parts[1], "memory_mb": round(int(parts[2]) / 1024, 1),
                    "cpu_pct": float(parts[3]), "elapsed": parts[4],
                    "command": parts[5] if len(parts) > 5 else "",
                }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def process_kill(self, pid: int = 0, name: str = "") -> Dict[str, Any]:
        """Убить процесс по PID или имени."""
        try:
            if pid:
                pid = int(pid)
                if self._is_windows:
                    r = subprocess.run(
                        f"taskkill /PID {pid} /F",
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                else:
                    r = subprocess.run(
                        f"kill -9 {pid}",
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                ok = r.returncode == 0
                return {"success": ok, "pid": pid, "message": r.stdout.strip() or r.stderr.strip()}
            elif name:
                if self._is_windows:
                    r = subprocess.run(
                        f"taskkill /IM {name} /F",
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                else:
                    r = subprocess.run(
                        f"pkill -f {name}",
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                ok = r.returncode == 0
                return {"success": ok, "name": name, "message": r.stdout.strip() or r.stderr.strip()}
            else:
                return {"success": False, "error": "Укажите pid или name"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def process_start(self, command: str, background: bool = True) -> Dict[str, Any]:
        """Запустить приложение/процесс."""
        try:
            if background:
                if self._is_windows:
                    proc = subprocess.Popen(
                        command,
                        shell=True,
                        creationflags=(
                            subprocess.DETACHED_PROCESS
                            | subprocess.CREATE_NEW_PROCESS_GROUP
                        ),
                    )
                else:
                    proc = subprocess.Popen(command, shell=True, start_new_session=True)
                return {"success": True, "pid": proc.pid, "command": command, "background": True}
            else:
                r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=30)
                return {
                    "success": r.returncode == 0,
                    "exit_code": r.returncode,
                    "stdout": r.stdout[:2000],
                    "stderr": r.stderr[:2000],
                }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Сервисы (Windows)
    # ═══════════════════════════════════════════════

    def service_list(self, status: str = "") -> Dict[str, Any]:
        """Список сервисов. status: running, stopped, all (default)."""
        try:
            if not self._is_windows:
                r = subprocess.run(
                    "systemctl list-units --type=service --no-pager --plain",
                    shell=True,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                lines = r.stdout.strip().split("\n")[1:]  # skip header
                services = [
                    {
                        "name": svc.split()[0],
                        "status": svc.split()[3] if len(svc.split()) > 3 else "?",
                    }
                    for svc in lines[:40]
                ]
                return {"success": True, "services": services, "count": len(services)}

            filt = ""
            if status == "running":
                filt = "| Where-Object {$_.Status -eq 'Running'}"
            elif status == "stopped":
                filt = "| Where-Object {$_.Status -eq 'Stopped'}"
            cmd = (
                f'powershell -NoProfile -Command "Get-Service {filt} | '
                'Select-Object Name,DisplayName,Status,StartType | ConvertTo-Json -Compress"'
            )
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
            items = json.loads(r.stdout) if r.stdout.strip() else []
            if not isinstance(items, list):
                items = [items]
            services = [
                {
                    "name": s.get("Name"),
                    "display": s.get("DisplayName"),
                    "status": str(s.get("Status")),
                    "start_type": str(s.get("StartType")),
                }
                for s in items
            ]
            return {"success": True, "services": services[:60], "count": len(services)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def service_control(self, name: str, action: str = "status") -> Dict[str, Any]:
        """Управление сервисом: status, start, stop, restart."""
        try:
            if not self._is_windows:
                cmd = f"systemctl {action} {name}"
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
                return {"success": r.returncode == 0, "output": r.stdout.strip() or r.stderr.strip()}

            if action == "status":
                cmd = (
                    f'powershell -NoProfile -Command "Get-Service -Name \'{name}\' | '
                    'Select-Object Name,DisplayName,Status,StartType | ConvertTo-Json -Compress"'
                )
            elif action == "start":
                cmd = (
                    f'powershell -NoProfile -Command "Start-Service -Name \'{name}\' '
                    '-PassThru | Select-Object Name,Status | ConvertTo-Json -Compress"'
                )
            elif action == "stop":
                cmd = (
                    f'powershell -NoProfile -Command "Stop-Service -Name \'{name}\' '
                    '-Force -PassThru | Select-Object Name,Status | ConvertTo-Json -Compress"'
                )
            elif action == "restart":
                cmd = (
                    f'powershell -NoProfile -Command "Restart-Service -Name \'{name}\' '
                    '-Force -PassThru | Select-Object Name,Status | ConvertTo-Json -Compress"'
                )
            else:
                return {"success": False, "error": f"Неизвестное действие: {action}"}

            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                return {"success": False, "error": r.stderr.strip() or f"Ошибка: код {r.returncode}"}
            data = json.loads(r.stdout) if r.stdout.strip() else {}
            return {"success": True, **data}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Сеть
    # ═══════════════════════════════════════════════

    def net_ports(self, port: int = 0, state: str = "listening") -> Dict[str, Any]:
        """Показать открытые порты / сетевые соединения. state: listening, established, all."""
        try:
            if self._is_windows:
                state_filter = ""
                if state == "listening":
                    state_filter = "| Where-Object {$_.State -eq 'Listen'}"
                elif state == "established":
                    state_filter = "| Where-Object {$_.State -eq 'Established'}"

                cmd = (
                    f'powershell -NoProfile -Command "Get-NetTCPConnection {state_filter} | '
                    'Select-Object '
                    'LocalAddress,LocalPort,RemoteAddress,RemotePort,State,OwningProcess | '
                    'ConvertTo-Json -Compress"'
                )
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
                items = json.loads(r.stdout) if r.stdout.strip() else []
                if not isinstance(items, list):
                    items = [items]

                conns = []
                for c in items:
                    lp = c.get("LocalPort", 0)
                    if port and lp != port:
                        continue
                    conns.append({
                        "local": f"{c.get('LocalAddress')}:{lp}",
                        "remote": f"{c.get('RemoteAddress')}:{c.get('RemotePort')}",
                        "state": str(c.get("State")),
                        "pid": c.get("OwningProcess"),
                    })
            else:
                flag = "-tlnp" if state == "listening" else "-tanp"
                cmd = f"ss {flag}"
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
                conns = []
                for line in r.stdout.strip().split("\n")[1:]:
                    parts = line.split()
                    if len(parts) >= 5:
                        local = parts[3]
                        if port and f":{port}" not in local:
                            continue
                        conns.append({
                            "state": parts[0],
                            "local": local,
                            "remote": parts[4],
                            "process": parts[-1] if len(parts) > 5 else "",
                        })

            return {"success": True, "count": len(conns), "connections": conns[:40]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def net_ping(self, host: str, count: int = 4) -> Dict[str, Any]:
        """Ping хоста."""
        try:
            count = min(int(count), 10)
            flag = "-n" if self._is_windows else "-c"
            cmd = f"ping {flag} {count} {host}"
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
            return {"success": r.returncode == 0, "output": r.stdout.strip()[-1000:]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def net_dns(self, hostname: str) -> Dict[str, Any]:
        """DNS-разрешение хоста."""
        try:
            import socket
            ips = socket.getaddrinfo(hostname, None)
            addrs = list(set(ip[4][0] for ip in ips))
            return {"success": True, "hostname": hostname, "addresses": addrs}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def net_http(self, url: str, method: str = "GET", timeout: int = 10) -> Dict[str, Any]:
        """Простой HTTP-запрос (проверка доступности)."""
        try:
            import urllib.request
            req = urllib.request.Request(url, method=method.upper())
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return {
                    "success": True,
                    "status": resp.status,
                    "headers": dict(resp.headers.items())[:10],
                    "body_preview": resp.read(500).decode("utf-8", errors="replace"),
                }
        except Exception as e:
            return {"success": False, "error": str(e), "url": url}

    # ═══════════════════════════════════════════════
    #  Окна (Windows-only)
    # ═══════════════════════════════════════════════

    def window_list(self) -> Dict[str, Any]:
        """Список видимых окон."""
        try:
            if not self._is_windows:
                return {"success": False, "error": "Управление окнами только для Windows"}
            cmd = (
                'powershell -NoProfile -Command "Get-Process | '
                'Where-Object {$_.MainWindowTitle -ne \'\'} | '
                'Select-Object Id,ProcessName,MainWindowTitle | ConvertTo-Json -Compress"'
            )
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
            items = json.loads(r.stdout) if r.stdout.strip() else []
            if not isinstance(items, list):
                items = [items]
            windows = [
                {
                    "pid": w.get("Id"),
                    "process": w.get("ProcessName"),
                    "title": w.get("MainWindowTitle"),
                }
                for w in items
            ]
            return {"success": True, "count": len(windows), "windows": windows}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def window_focus(self, pid: int = 0, title: str = "") -> Dict[str, Any]:
        """Переключиться на окно по PID или фрагменту заголовка."""
        try:
            if not self._is_windows:
                return {"success": False, "error": "Windows only"}
            if pid:
                cmd = (
                    "powershell -NoProfile -Command \"\n"
                    f"$p = Get-Process -Id {int(pid)} -ErrorAction Stop;\n"
                    "$hwnd = $p.MainWindowHandle;\n"
                    "if ($hwnd -ne 0) { Add-Type "
                    "'[DllImport(\\\"user32.dll\\\")] public static extern bool "
                    "SetForegroundWindow(IntPtr hWnd);' -Name Win32 -Namespace API; "
                    "[API.Win32]::SetForegroundWindow($hwnd) }\n"
                    "else { Write-Error 'No window' }\""
                )
            elif title:
                cmd = (
                    "powershell -NoProfile -Command \"\n"
                    f"$p = Get-Process | Where-Object {{ $_.MainWindowTitle -like '*{title}*' }} | "
                    "Select-Object -First 1;\n"
                    "if ($p) { Add-Type "
                    "'[DllImport(\\\"user32.dll\\\")] public static extern bool "
                    "SetForegroundWindow(IntPtr hWnd);' -Name Win32 -Namespace API; "
                    "[API.Win32]::SetForegroundWindow($p.MainWindowHandle) }\n"
                    "else { Write-Error 'Window not found' }\""
                )
            else:
                return {"success": False, "error": "Укажите pid или title"}
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
            return {"success": r.returncode == 0, "message": r.stdout.strip() or r.stderr.strip() or "OK"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def window_close(self, pid: int) -> Dict[str, Any]:
        """Закрыть окно приложения (graceful)."""
        try:
            pid = int(pid)
            if self._is_windows:
                cmd = f'powershell -NoProfile -Command "(Get-Process -Id {pid}).CloseMainWindow()"'
            else:
                cmd = f"kill -15 {pid}"
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
            return {"success": r.returncode == 0, "pid": pid}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Менеджер пакетов
    # ═══════════════════════════════════════════════

    def package_list(self, manager: str = "winget") -> Dict[str, Any]:
        """Список установленных пакетов. manager: winget, choco, pip, npm."""
        try:
            cmds = {
                "winget": "winget list --disable-interactivity 2>nul",
                "choco": "choco list --local-only 2>nul",
                "pip": "pip list --format=json 2>nul",
                "npm": "npm list -g --json 2>nul",
            }
            cmd = cmds.get(manager)
            if not cmd:
                return {"success": False, "error": f"Неизвестный менеджер: {manager}. Доступны: {', '.join(cmds)}"}
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
            output = r.stdout.strip()
            if manager == "pip" and output:
                packages = json.loads(output)
                return {"success": True, "manager": manager, "count": len(packages), "packages": packages[:80]}
            elif manager == "npm" and output:
                data = json.loads(output)
                deps = data.get("dependencies", {})
                packages = [{"name": k, "version": v.get("version", "?")} for k, v in deps.items()]
                return {"success": True, "manager": manager, "count": len(packages), "packages": packages}
            else:
                lines = output.split("\n")
                return {"success": True, "manager": manager, "count": len(lines), "output": output[:3000]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def package_install(self, name: str, manager: str = "winget") -> Dict[str, Any]:
        """Установить пакет. manager: winget, choco."""
        try:
            cmds = {
                "winget": f"winget install -e --accept-source-agreements --accept-package-agreements {name}",
                "choco": f"choco install {name} -y",
            }
            cmd = cmds.get(manager)
            if not cmd:
                return {"success": False, "error": f"Неизвестный менеджер: {manager}"}
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=120)
            return {"success": r.returncode == 0, "output": (r.stdout + r.stderr).strip()[:2000]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Переменные окружения
    # ═══════════════════════════════════════════════

    def env_get(self, name: str = "") -> Dict[str, Any]:
        """Получить переменную(ые) окружения. Без name — все."""
        if name:
            val = os.environ.get(name)
            return {"success": val is not None, "name": name, "value": val}
        else:
            # Отдаём только полезные, не всё
            important = ["PATH", "USERPROFILE", "HOME", "COMPUTERNAME", "USERNAME",
                         "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "PYTHONPATH",
                         "VIRTUAL_ENV", "CONDA_DEFAULT_ENV", "OLLAMA_HOST",
                         "CUDA_VISIBLE_DEVICES", "GOPATH", "JAVA_HOME", "NODE_PATH"]
            env = {}
            for k in important:
                v = os.environ.get(k)
                if v:
                    env[k] = v
            return {"success": True, "count": len(env), "environment": env}

    def env_set(self, name: str, value: str, persist: bool = False) -> Dict[str, Any]:
        """Установить переменную окружения. persist=True — сохранить для пользователя (Windows)."""
        try:
            os.environ[name] = value
            msg = "Установлена для текущего процесса"
            if persist and self._is_windows:
                cmd = f'setx {name} "{value}"'
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    msg = "Сохранена постоянно (setx)"
            return {"success": True, "name": name, "value": value, "message": msg}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Буфер обмена
    # ═══════════════════════════════════════════════

    def clipboard_read(self) -> Dict[str, Any]:
        """Прочитать текст из буфера обмена."""
        try:
            if self._is_windows:
                cmd = 'powershell -NoProfile -Command "Get-Clipboard"'
            else:
                cmd = "xclip -selection clipboard -o 2>/dev/null || xsel --clipboard --output 2>/dev/null"
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=5)
            text = r.stdout
            return {"success": True, "text": text, "length": len(text)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def clipboard_write(self, text: str) -> Dict[str, Any]:
        """Записать текст в буфер обмена."""
        try:
            if self._is_windows:
                cmd = 'powershell -NoProfile -Command "Set-Clipboard -Value $input"'
                proc = subprocess.run(cmd, shell=True, input=text, capture_output=True, text=True, timeout=5)
            else:
                proc = subprocess.run(
                    "xclip -selection clipboard",
                    shell=True,
                    input=text,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            return {"success": proc.returncode == 0, "length": len(text)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Планировщик задач (Windows)
    # ═══════════════════════════════════════════════

    def scheduled_tasks(self, name: str = "") -> Dict[str, Any]:
        """Список запланированных задач (Windows) или cron (Linux)."""
        try:
            if self._is_windows:
                filt = f" -TaskName '*{name}*'" if name else ""
                cmd = (
                    f'powershell -NoProfile -Command "Get-ScheduledTask{filt} | '
                    'Where-Object {$_.State -ne \'Disabled\'} | '
                    'Select-Object TaskName,State,TaskPath | ConvertTo-Json -Compress"'
                )
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
                items = json.loads(r.stdout) if r.stdout.strip() else []
                if not isinstance(items, list):
                    items = [items]
                tasks = [
                    {
                        "name": t.get("TaskName"),
                        "state": str(t.get("State")),
                        "path": t.get("TaskPath"),
                    }
                    for t in items
                ]
                return {"success": True, "count": len(tasks), "tasks": tasks[:50]}
            else:
                r = subprocess.run("crontab -l 2>/dev/null", shell=True, capture_output=True, text=True, timeout=5)
                lines = [ln for ln in r.stdout.strip().split("\n") if ln and not ln.startswith("#")]
                return {"success": True, "count": len(lines), "tasks": lines}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Системный мониторинг
    # ═══════════════════════════════════════════════

    def sys_resources(self) -> Dict[str, Any]:
        """Текущая загрузка ресурсов: CPU, RAM, диск, GPU."""
        try:
            info = {}
            if self._is_windows:
                # CPU + RAM
                cmd = '''powershell -NoProfile -Command "
$cpu = (Get-CimInstance Win32_Processor).LoadPercentage;
$os = Get-CimInstance Win32_OperatingSystem;
$ram_total = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1);
$ram_free = [math]::Round($os.FreePhysicalMemory / 1MB, 1);
$ram_used = $ram_total - $ram_free;
$disk = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |
    Select-Object DeviceID,
        @{N='FreeGB';E={[math]::Round($_.FreeSpace/1GB,1)}},
        @{N='TotalGB';E={[math]::Round($_.Size/1GB,1)}};
@{
    cpu_pct=$cpu
    ram_total_gb=$ram_total
    ram_used_gb=$ram_used
    ram_free_gb=$ram_free
    disks=$disk
} | ConvertTo-Json -Compress"'''
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
                if r.stdout.strip():
                    info = json.loads(r.stdout)

                # GPU (nvidia-smi)
                gpu_cmd = (
                    'nvidia-smi --query-gpu='
                    'name,memory.used,memory.total,utilization.gpu,temperature.gpu '
                    '--format=csv,noheader,nounits 2>nul'
                )
                rg = subprocess.run(gpu_cmd, shell=True, capture_output=True, text=True, timeout=10)
                if rg.returncode == 0 and rg.stdout.strip():
                    parts = rg.stdout.strip().split(",")
                    if len(parts) >= 5:
                        info["gpu"] = {
                            "name": parts[0].strip(),
                            "vram_used_mb": int(parts[1].strip()),
                            "vram_total_mb": int(parts[2].strip()),
                            "utilization_pct": int(parts[3].strip()),
                            "temp_c": int(parts[4].strip()),
                        }
            else:
                # Linux fallback
                r = subprocess.run("free -m | head -2 | tail -1", shell=True, capture_output=True, text=True, timeout=5)
                parts = r.stdout.split()
                if len(parts) >= 3:
                    info["ram_total_gb"] = round(int(parts[1]) / 1024, 1)
                    info["ram_used_gb"] = round(int(parts[2]) / 1024, 1)
                r2 = subprocess.run("df -h / | tail -1", shell=True, capture_output=True, text=True, timeout=5)
                info["disk_root"] = r2.stdout.strip()

            info["success"] = True
            return info
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Мост Koan ↔ VS Code (файловый обмен)
    # ═══════════════════════════════════════════════

    def bridge_write(self, channel: str, content: str, format: str = "text") -> Dict[str, Any]:
        """Записать данные в мост для передачи в VS Code.

        channel: имя канала (response, code, plan, analysis, etc.)
        content: содержимое
        format: text, json, markdown, code
        """
        try:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            exts = {"text": ".txt", "json": ".json", "markdown": ".md", "code": ".txt"}
            ext = exts.get(format, ".txt")

            # Текущее сообщение — всегда перезаписывается
            current = self._bridge_dir / f"{channel}{ext}"
            current.write_text(content, encoding="utf-8")

            # Архив — для истории
            archive_dir = self._bridge_dir / "history"
            archive_dir.mkdir(exist_ok=True)
            archive = archive_dir / f"{channel}_{ts}{ext}"
            archive.write_text(content, encoding="utf-8")

            # Метаданные
            meta = {
                "channel": channel,
                "format": format,
                "timestamp": datetime.now().isoformat(),
                "length": len(content),
                "file": str(current),
            }
            meta_file = self._bridge_dir / f"{channel}.meta.json"
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

            return {"success": True, "channel": channel, "file": str(current), "length": len(content)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def bridge_read(self, channel: str) -> Dict[str, Any]:
        """Прочитать данные из моста (от VS Code или другого агента)."""
        try:
            # Ищем файл канала
            for ext in [".md", ".txt", ".json"]:
                f = self._bridge_dir / f"{channel}{ext}"
                if f.exists():
                    content = f.read_text(encoding="utf-8")
                    meta_file = self._bridge_dir / f"{channel}.meta.json"
                    meta = {}
                    if meta_file.exists():
                        meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    return {
                        "success": True,
                        "channel": channel,
                        "content": content,
                        "length": len(content),
                        "meta": meta,
                    }
            return {"success": False, "error": f"Канал '{channel}' пуст"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def bridge_list(self) -> Dict[str, Any]:
        """Список активных каналов моста."""
        try:
            channels = []
            for f in self._bridge_dir.glob("*.meta.json"):
                meta = json.loads(f.read_text(encoding="utf-8"))
                channels.append(meta)
            return {"success": True, "channels": channels, "count": len(channels), "bridge_dir": str(self._bridge_dir)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def bridge_clipboard(self, channel: str = "response") -> Dict[str, Any]:
        """Скопировать содержимое канала в буфер обмена (для вставки в VS Code)."""
        try:
            result = self.bridge_read(channel)
            if not result.get("success"):
                return result
            content = result["content"]
            cb_result = self.clipboard_write(content)
            return {
                "success": cb_result.get("success", False),
                "channel": channel,
                "length": len(content),
                "message": "Скопировано в буфер обмена",
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Среда пользователя: устройства, программы, активность
    # ═══════════════════════════════════════════════

    def active_window_get(self) -> Dict[str, Any]:
        """Получить текущее активное окно с деталями: заголовок, процесс, PID, путь."""
        try:
            if not self._is_windows:
                return {"success": False, "error": "Только для Windows"}
            cmd = '''powershell -NoProfile -Command "
Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public class WinAPI {
    [DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow();
    [DllImport(\"user32.dll\")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport(\"user32.dll\")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
}
'@
$h = [WinAPI]::GetForegroundWindow()
$sb = New-Object System.Text.StringBuilder 256
[void][WinAPI]::GetWindowText($h, $sb, 256)
$pid = 0; [void][WinAPI]::GetWindowThreadProcessId($h, [ref]$pid)
$p = Get-Process -Id $pid -ErrorAction SilentlyContinue
@{
    title=$sb.ToString()
    pid=[int]$pid
    process=$p.ProcessName
    path=$p.Path
    memory_mb=[math]::Round($p.WorkingSet64/1MB,1)
} | ConvertTo-Json -Compress
"'''
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
            if r.stdout.strip():
                data = json.loads(r.stdout)
                data["success"] = True
                return data
            return {"success": False, "error": "Не удалось получить активное окно"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def installed_programs(self, filter: str = "") -> Dict[str, Any]:
        """Список установленных программ из реестра Windows. Фильтр по имени."""
        try:
            if not self._is_windows:
                return {"success": False, "error": "Только для Windows"}
            cmd = '''powershell -NoProfile -Command "
$paths = @(
    'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
    'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
    'HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'
)
$all = $paths | ForEach-Object { Get-ItemProperty $_ -ErrorAction SilentlyContinue } |
    Where-Object { $_.DisplayName } |
    Select-Object DisplayName, DisplayVersion, Publisher, InstallDate, InstallLocation, EstimatedSize |
    Sort-Object DisplayName -Unique
$all | ConvertTo-Json -Compress
"'''
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
            items = json.loads(r.stdout) if r.stdout.strip() else []
            if not isinstance(items, list):
                items = [items]
            programs = []
            for p in items:
                name = p.get("DisplayName", "")
                if filter and filter.lower() not in name.lower():
                    continue
                programs.append({
                    "name": name,
                    "version": p.get("DisplayVersion", ""),
                    "publisher": p.get("Publisher", ""),
                    "install_date": p.get("InstallDate", ""),
                    "location": p.get("InstallLocation", ""),
                    "size_kb": p.get("EstimatedSize") or 0,
                })
            return {"success": True, "count": len(programs), "programs": programs}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def network_devices(self) -> Dict[str, Any]:
        """Сканировать устройства в локальной сети: ARP-таблица, Wi-Fi, сетевые адаптеры."""
        try:
            result = {"success": True}
            if not self._is_windows:
                return {"success": False, "error": "Только для Windows"}

            # 1. Сетевые адаптеры
            cmd_adapters = (
                'powershell -NoProfile -Command "Get-NetAdapter | '
                'Where-Object Status -eq Up | Select-Object '
                'Name, InterfaceDescription, MacAddress, LinkSpeed, Status | '
                'ConvertTo-Json -Compress"'
            )
            r = subprocess.run(cmd_adapters, shell=True, capture_output=True, text=True, timeout=10)
            adapters = json.loads(r.stdout) if r.stdout.strip() else []
            if not isinstance(adapters, list):
                adapters = [adapters]
            result["adapters"] = adapters

            # 2. IP-адреса
            cmd_ip = (
                'powershell -NoProfile -Command "Get-NetIPAddress -AddressFamily IPv4 | '
                'Where-Object { $_.PrefixOrigin -ne \'WellKnown\' } | '
                'Select-Object InterfaceAlias, IPAddress, PrefixLength | ConvertTo-Json -Compress"'
            )
            r2 = subprocess.run(cmd_ip, shell=True, capture_output=True, text=True, timeout=10)
            ips = json.loads(r2.stdout) if r2.stdout.strip() else []
            if not isinstance(ips, list):
                ips = [ips]
            result["ip_addresses"] = ips

            # 3. ARP-таблица (устройства в сети)
            cmd_arp = 'arp -a'
            r3 = subprocess.run(cmd_arp, shell=True, capture_output=True, text=True, timeout=10)
            arp_lines = []
            for line in r3.stdout.split("\n"):
                line = line.strip()
                if line and not line.startswith("Interface") and not line.startswith("Internet"):
                    parts = line.split()
                    if len(parts) >= 3 and "." in parts[0]:
                        arp_lines.append({
                            "ip": parts[0],
                            "mac": parts[1],
                            "type": parts[2] if len(parts) > 2 else ""
                        })
            result["arp_devices"] = arp_lines
            result["arp_count"] = len(arp_lines)

            # 4. Wi-Fi сети
            try:
                cmd_wifi = 'netsh wlan show interfaces'
                r4 = subprocess.run(cmd_wifi, shell=True, capture_output=True, text=True, timeout=10)
                wifi_info = {}
                for line in r4.stdout.split("\n"):
                    if ":" in line:
                        k, v = line.split(":", 1)
                        k = k.strip()
                        v = v.strip()
                        if k in ("SSID", "Signal", "Radio type", "Channel", "Band"):
                            wifi_info[k] = v
                if wifi_info:
                    result["wifi"] = wifi_info
            except Exception:
                pass

            return result
        except Exception as e:
            return {"success": False, "error": str(e)}

    def user_environment(self) -> Dict[str, Any]:
        """Полный снимок среды пользователя: ПК, ОС, пользователь, приложения и устройства."""
        try:
            env = {"success": True, "timestamp": datetime.now().isoformat()}

            if not self._is_windows:
                env["os"] = platform.platform()
                env["user"] = os.getenv("USER", "?")
                return env

            # 1. Информация о ПК
            cmd_pc = '''powershell -NoProfile -Command "
$cs = Get-CimInstance Win32_ComputerSystem
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
@{
    hostname = $cs.Name
    domain = $cs.Domain
    user = [Environment]::UserName
    user_domain = [Environment]::UserDomainName
    os_name = $os.Caption
    os_version = $os.Version
    cpu = $cpu.Name
    ram_gb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
    uptime_hours = [math]::Round(((Get-Date) - $os.LastBootUpTime).TotalHours, 1)
    is_laptop = ($cs.PCSystemType -eq 2)
} | ConvertTo-Json -Compress"'''
            r = subprocess.run(cmd_pc, shell=True, capture_output=True, text=True, timeout=15)
            if r.stdout.strip():
                env["pc"] = json.loads(r.stdout)

            # 2. Мониторы
            cmd_mon = (
                'powershell -NoProfile -Command "Get-CimInstance Win32_VideoController | '
                'Select-Object Name, CurrentHorizontalResolution, '
                'CurrentVerticalResolution, AdapterRAM | ConvertTo-Json -Compress"'
            )
            r2 = subprocess.run(cmd_mon, shell=True, capture_output=True, text=True, timeout=10)
            if r2.stdout.strip():
                monitors = json.loads(r2.stdout)
                if not isinstance(monitors, list):
                    monitors = [monitors]
                env["displays"] = monitors

            # 3. Активные приложения (окна с заголовками)
            cmd_win = (
                'powershell -NoProfile -Command "Get-Process | '
                'Where-Object {$_.MainWindowTitle -ne \'\'} | '
                'Select-Object ProcessName, MainWindowTitle, '
                '@{N=\'MemMB\';E={[math]::Round($_.WorkingSet64/1MB,1)}} | '
                'Sort-Object MemMB -Descending | ConvertTo-Json -Compress"'
            )
            r3 = subprocess.run(cmd_win, shell=True, capture_output=True, text=True, timeout=10)
            if r3.stdout.strip():
                apps = json.loads(r3.stdout)
                if not isinstance(apps, list):
                    apps = [apps]
                env["active_apps"] = apps

            # 4. Удалённые подключения (RDP, TeamViewer, AnyDesk, Ассистент, etc.)
            remote_procs = []
            remote_names = ["mstsc", "teamviewer", "anydesk", "assistant", "rustdesk",
                            "parsec", "chrome_remote", "vnc", "ultraVNC", "radmin",
                            "ammyyadmin", "supremo", "getscreen", "litemanager"]
            try:
                cmd_remote = (
                    'powershell -NoProfile -Command "Get-Process | '
                    'Select-Object ProcessName, MainWindowTitle, Path | ConvertTo-Json -Compress"'
                )
                r4 = subprocess.run(cmd_remote, shell=True, capture_output=True, text=True, timeout=15)
                if r4.stdout.strip():
                    all_procs = json.loads(r4.stdout)
                    if not isinstance(all_procs, list):
                        all_procs = [all_procs]
                    for p in all_procs:
                        pname = (p.get("ProcessName") or "").lower()
                        for rn in remote_names:
                            if rn.lower() in pname:
                                remote_procs.append({
                                    "process": p.get("ProcessName"),
                                    "window": p.get("MainWindowTitle", ""),
                                    "path": p.get("Path", ""),
                                })
                                break
            except Exception:
                pass
            env["remote_access"] = remote_procs

            # 5. USB-устройства (телефоны, накопители)
            try:
                cmd_usb = (
                    'powershell -NoProfile -Command "Get-PnpDevice -Class USB '
                    '-Status OK -ErrorAction SilentlyContinue | '
                    'Select-Object FriendlyName, InstanceId -First 20 | ConvertTo-Json -Compress"'
                )
                r5 = subprocess.run(cmd_usb, shell=True, capture_output=True, text=True, timeout=10)
                if r5.stdout.strip():
                    usb = json.loads(r5.stdout)
                    if not isinstance(usb, list):
                        usb = [usb]
                    env["usb_devices"] = [u.get("FriendlyName", "") for u in usb if u.get("FriendlyName")]
            except Exception:
                pass

            # 6. Bluetooth-устройства
            try:
                cmd_bt = (
                    'powershell -NoProfile -Command "Get-PnpDevice -Class Bluetooth '
                    '-Status OK -ErrorAction SilentlyContinue | '
                    'Select-Object FriendlyName -First 10 | ConvertTo-Json -Compress"'
                )
                r6 = subprocess.run(cmd_bt, shell=True, capture_output=True, text=True, timeout=10)
                if r6.stdout.strip():
                    bt = json.loads(r6.stdout)
                    if not isinstance(bt, list):
                        bt = [bt]
                    env["bluetooth"] = [b.get("FriendlyName", "") for b in bt if b.get("FriendlyName")]
            except Exception:
                pass

            return env
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ═══════════════════════════════════════════════
    #  Браузер пользователя
    # ═══════════════════════════════════════════════

    def open_in_browser(self, url: str) -> Dict[str, Any]:
        """Открыть URL в браузере пользователя (не Playwright, а реальный десктопный браузер)."""
        import webbrowser
        try:
            # Нормализация URL
            if not url.startswith(("http://", "https://", "file://")):
                url = "https://" + url

            browser_name = "default"

            if self._is_windows:
                # Определяем дефолтный браузер пользователя через реестр
                try:
                    import winreg
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
                    ) as key:
                        prog_id = winreg.QueryValueEx(key, "ProgId")[0]
                        # ProgId → человеческое имя
                        browser_map = {
                            "ChromeHTML": "Google Chrome",
                            "MSEdgeHTM": "Microsoft Edge",
                            "FirefoxURL": "Mozilla Firefox",
                            "OperaStable": "Opera",
                            "YandexBrowserHTML": "Yandex Browser",
                            "BraveHTML": "Brave",
                            "VivaldiHTM": "Vivaldi",
                        }
                        for key_part, name in browser_map.items():
                            if key_part.lower() in prog_id.lower():
                                browser_name = name
                                break
                        else:
                            browser_name = prog_id
                except Exception:
                    pass

                # os.startfile — открывает в дефолтном браузере через Windows shell
                os.startfile(url)
            else:
                # Linux/macOS — webbrowser.open использует xdg-open / open
                webbrowser.open(url)

            return {
                "success": True,
                "url": url,
                "browser": browser_name,
                "message": f"Открыто в {browser_name}"
            }
        except Exception as e:
            return {"success": False, "error": str(e), "url": url}
