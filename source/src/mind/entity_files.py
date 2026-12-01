"""Файлы сущностей (ARCH-3437 С11, решение Р3; ответ владельца «Q-170 в»).

Большие файлы — видео и кадры записей глаз — в базу не кладутся: сущность хранит описание и
ссылку, файл лежит в папке, которой владеет тип сущности. Удаление сущности удаляет её файлы.

- Тип владеет папками (`own`): у записей глаз это `<корень данных>/instruments/eyes/captures`.
  Ссылаться сущность может только на папку или файл прямо внутри них.
- Какие файлы принадлежат сущности, знает только это хранилище (`claim`, таблица `entity_files`
  в koan.db): поле `files` в сведениях сущности — подпись для человека, и правка сведений через
  окно или инструмент не даёт сущности чужих файлов.
- Удалить сущность с файлами решает человек. Инструмент удаления Koan для такого типа ничего не
  стирает, а оставляет просьбу (`delete_request` в сведениях); запись и её файлы уходят только по
  кнопке «Удалить» человека в окне Koan («Q-170 в»).
- Перед удалением тип может назвать занятое (`guard`): у глаз — записи, которые сейчас держит
  непрерывная запись. Занятое не удаляется, сущность остаётся.
- Ссылки (символьные, junction) внутри удаляемого не обходятся: такое удаление отказано.
"""
import os
import shutil
import stat
import time
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional

#: Ссылки сущности — пути от корня данных, через `/`.
SCHEMA = """CREATE TABLE IF NOT EXISTS entity_files (
    type_id TEXT NOT NULL, entry_id INTEGER NOT NULL, path TEXT NOT NULL,
    PRIMARY KEY (type_id, path))"""


class FilesRefused(PermissionError):
    """Отказ хранилища; `reason` — короткая причина для ответа окну."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def _linked(path: Path) -> bool:
    """Ссылка или junction: за них удаление не ходит."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


class EntityFiles:
    """Хранилище файлов сущностей над корнем данных DATA_ROOT и базой DB (KoanDatabase)."""

    def __init__(self, db, data_root):
        self._db = db
        self.data_root = Path(data_root).resolve()
        self._roots: Dict[str, List[Path]] = {}
        self._guards: Dict[str, Callable[[str], Optional[str]]] = {}
        with self._db.atomic_write():
            self._db.execute(SCHEMA)

    # ── владение ──

    def own(self, type_id: str, roots: Iterable, guard: Optional[Callable[[str], Optional[str]]] = None):
        """Тип TYPE_ID владеет папками ROOTS под корнем данных; GUARD(путь) → причина занятости."""
        owned = []
        for root in roots:
            root = Path(root).resolve()
            if root == self.data_root or self.data_root not in root.parents:
                raise FilesRefused("root_outside_data", str(root))
            owned.append(root)
        if not owned:
            raise FilesRefused("no_roots", type_id)
        self._roots[type_id] = owned
        if guard is not None:
            self._guards[type_id] = guard

    def owns(self, type_id: str) -> bool:
        return type_id in self._roots

    def _place(self, type_id: str, link: str) -> Path:
        """Путь ссылки LINK на диске; отказ, если он не прямо внутри папки типа."""
        if not self.owns(type_id):
            raise FilesRefused("type_without_files", type_id)
        rel = PurePosixPath(str(link))
        if (not str(link) or "\\" in str(link) or rel.is_absolute() or ".." in rel.parts
                or ":" in rel.parts[0]):
            raise FilesRefused("not_a_data_path", str(link))
        path = self.data_root.joinpath(*rel.parts)
        if path.parent.resolve() not in self._roots[type_id] or _linked(path):
            raise FilesRefused("outside_type_folder", str(link))
        return path

    # ── ссылки сущности ──

    def claim(self, type_id: str, entry_id: int, links: Iterable[str]) -> List[str]:
        """Файлы сущности ENTRY_ID — ровно LINKS; чужая ссылка — отказ `claimed_by_other`."""
        links = sorted({PurePosixPath(str(link)).as_posix() for link in links})
        for link in links:
            self._place(type_id, link)
        with self._db.atomic_write():
            for link in links:
                row = self._db.execute("SELECT entry_id FROM entity_files WHERE type_id=? AND path=?",
                                       (type_id, link)).fetchone()
                if row is not None and int(row[0]) != int(entry_id):
                    raise FilesRefused("claimed_by_other", link)
            self._db.execute("DELETE FROM entity_files WHERE type_id=? AND entry_id=?", (type_id, int(entry_id)))
            for link in links:
                self._db.execute("INSERT INTO entity_files (type_id, entry_id, path) VALUES (?, ?, ?)",
                                 (type_id, int(entry_id), link))
        return links

    def claims(self, type_id: str, entry_id: int) -> List[str]:
        rows = self._db.execute("SELECT path FROM entity_files WHERE type_id=? AND entry_id=? ORDER BY path",
                                (type_id, int(entry_id))).fetchall()
        return [str(row[0]) for row in rows]

    def check_release(self, type_id: str, entry_id: int) -> List[Path]:
        """Что удалит RELEASE; отказ, если занято или внутри есть ссылка. Ничего не трогает."""
        places = []
        guard = self._guards.get(type_id)
        for link in self.claims(type_id, entry_id):
            path = self._place(type_id, link)
            if guard is not None:
                busy = guard(link)
                if busy:
                    raise FilesRefused("in_use", f"{link}: {busy}")
            if path.is_dir():
                for inner in path.rglob("*"):
                    if _linked(inner):
                        raise FilesRefused("linked_path", link)
            places.append(path)
        return places

    def release(self, type_id: str, entry_id: int) -> List[str]:
        """Удалить файлы сущности ENTRY_ID и её ссылки; ответ — удалённые ссылки."""
        removed = []
        for path in self.check_release(type_id, entry_id):
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
            removed.append(path.relative_to(self.data_root).as_posix())
        self.forget(type_id, entry_id)
        return removed

    def forget(self, type_id: str, entry_id: Optional[int] = None):
        """Снять ссылки сущности (или всего типа) без удаления файлов."""
        with self._db.atomic_write():
            if entry_id is None:
                self._db.execute("DELETE FROM entity_files WHERE type_id=?", (type_id,))
            else:
                self._db.execute("DELETE FROM entity_files WHERE type_id=? AND entry_id=?",
                                 (type_id, int(entry_id)))

    @staticmethod
    def request(reason: str = "") -> Dict:
        """Сведения просьбы Koan удалить сущность с файлами: ждёт кнопки человека."""
        return dict(requested_at=time.strftime("%Y-%m-%d %H:%M:%S"), reason=str(reason or "")[:300])
