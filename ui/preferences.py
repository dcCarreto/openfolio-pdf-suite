"""Preferências do usuário guardadas entre sessões: arquivos recentes, última pasta, idioma,
tema, verificação de atualização, atalhos de teclado e a assinatura e as iniciais do "Preencher e assinar".

Ficam no mesmo QSettings da geometria da janela. Sem QSettings (testes), as preferências
vivem só na memória do processo.
"""

import json
import os
import time
from pathlib import Path

_MAX_RECENT = 10
_MAX_POSITIONS = 200


class Preferences:
    def __init__(self, settings=None):
        self._settings = settings
        self._memory: dict[str, object] = {}

    def _get(self, key: str, default=None):
        if self._settings is None:
            return self._memory.get(key, default)
        value = self._settings.value(key, default)
        return default if value is None else value

    def _set(self, key: str, value) -> None:
        if self._settings is None:
            self._memory[key] = value
        else:
            self._settings.setValue(key, value)

    # -- arquivos recentes --------------------------------------------------------

    def recent_files(self) -> list[str]:
        value = self._get("files/recent", [])
        if isinstance(value, str):
            value = [value]  # o QSettings devolve uma lista de um item como texto
        return [path for path in (value or []) if os.path.isfile(path)]

    def add_recent_file(self, path: str) -> None:
        path = os.path.abspath(path)
        recent = [p for p in self.recent_files() if os.path.normcase(p) != os.path.normcase(path)]
        self._set("files/recent", [path, *recent][:_MAX_RECENT])
        self.set_last_folder(str(Path(path).parent))

    def remove_recent_file(self, path: str) -> None:
        key = os.path.normcase(os.path.abspath(path))
        self._set("files/recent", [p for p in self.recent_files() if os.path.normcase(p) != key])

    def clear_recent_files(self) -> None:
        self._set("files/recent", [])

    # -- última pasta -------------------------------------------------------------

    def last_folder(self) -> str:
        folder = str(self._get("files/last_folder", "") or "")
        return folder if folder and os.path.isdir(folder) else ""

    def set_last_folder(self, folder: str) -> None:
        if folder:
            self._set("files/last_folder", folder)

    # -- idioma -------------------------------------------------------------------

    def language(self) -> str | None:
        value = self._get("ui/language")
        return str(value) if value else None

    def set_language(self, language: str) -> None:
        self._set("ui/language", language)

    # -- tema (A14) ---------------------------------------------------------------

    def theme(self) -> str:
        """"dark" (padrão), "light" ou "system" (ver `ui/theme.py`)."""
        value = str(self._get("ui/theme", "dark") or "dark")
        return value if value in ("dark", "light", "system") else "dark"

    def set_theme(self, theme: str) -> None:
        self._set("ui/theme", theme)

    def animations(self) -> bool:
        """Exibir > Animações da interface: ligadas até o usuário desligar."""
        return str(self._get("ui/animations", "true")).lower() != "false"

    def set_animations(self, enabled: bool) -> None:
        self._set("ui/animations", "true" if enabled else "false")

    # -- ferramentas ------------------------------------------------------------------

    def quick_tools(self) -> list[str]:
        """As ferramentas fixadas na coluna rápida (ids de `ui.tools.TOOLS`), na ordem dela."""
        from ui.tools import DEFAULT_QUICK, TOOLS

        value = self._get("tools/quick")
        if value is None:
            return list(DEFAULT_QUICK)
        if isinstance(value, str):
            value = [value] if value else []  # o QSettings devolve um item só como texto
        return [tool for tool in value if tool in TOOLS]

    def set_quick_tools(self, tools: list[str]) -> None:
        self._set("tools/quick", list(tools) or "")

    def tool_uses(self) -> dict[str, int]:
        """Quantas vezes cada ferramenta foi aberta: daí saem as "Mais usadas"."""
        from ui.tools import TOOLS

        uses = {}
        for tool in TOOLS:
            count = self._get(f"tools/uses/{tool}")
            if count is not None:
                uses[tool] = int(count)
        return uses

    def note_tool_use(self, tool: str) -> None:
        self._set(f"tools/uses/{tool}", self.tool_uses().get(tool, 0) + 1)

    def advanced_open(self, tool: str) -> bool:
        """Se as "Opções avançadas" da ferramenta ficaram abertas da última vez."""
        return str(self._get(f"tools/advanced/{tool}", "false")).lower() == "true"

    def set_advanced_open(self, tool: str, opened: bool) -> None:
        self._set(f"tools/advanced/{tool}", "true" if opened else "false")

    # -- visualizador ---------------------------------------------------------------

    def page_layout(self) -> str | None:
        """O modo de exibição que o usuário escolheu por último (ver `ui/viewer/pdf_viewer.py`)."""
        value = self._get("viewer/layout")
        return None if value is None else str(value)

    def set_page_layout(self, layout: str) -> None:
        self._set("viewer/layout", layout)

    def reading_position(self, path: str) -> tuple[int, float] | None:
        """Onde o documento estava da última vez: a página (a partir de 0) e quanto dela já
        tinha passado no alto da tela (0 a 1); None se ele estava no começo ou é novo."""
        position = self._reading_positions().get(os.path.normcase(os.path.abspath(path)))
        if position is None:
            return None
        try:
            return int(position[0]), float(position[1])
        except (TypeError, ValueError, IndexError):
            return None

    def view_rotation(self, path: str) -> int:
        """A rotação da tela (0, 90, 180 ou 270) em que o documento foi lido da última vez."""
        position = self._reading_positions().get(os.path.normcase(os.path.abspath(path)))
        try:
            return int(position[2]) % 360 if position else 0
        except (TypeError, ValueError, IndexError):
            return 0

    def set_reading_position(self, path: str, page: int, fraction: float = 0.0, rotation: int = 0) -> None:
        """O começo do documento sem rotação não é guardado: é onde ele abre de qualquer jeito. Os
        documentos lidos há mais tempo saem da lista, que não cresce sem limite."""
        key = os.path.normcase(os.path.abspath(path))
        positions = self._reading_positions()
        positions.pop(key, None)
        if page > 0 or fraction > 0 or rotation % 360:
            positions[key] = [page, round(fraction, 4), rotation % 360]
        self._set("viewer/positions", json.dumps(dict(list(positions.items())[-_MAX_POSITIONS:])))

    def _reading_positions(self) -> dict[str, list]:
        try:
            positions = json.loads(str(self._get("viewer/positions", "{}")))
        except ValueError:
            return {}
        return positions if isinstance(positions, dict) else {}

    # -- verificação de atualização (A17) -----------------------------------------

    def check_updates_on_start(self) -> bool:
        """Desligado até o usuário ligar: o app não acessa a rede por conta própria."""
        return str(self._get("updates/check_on_start", "false")).lower() == "true"

    def set_check_updates_on_start(self, enabled: bool) -> None:
        self._set("updates/check_on_start", "true" if enabled else "false")

    def update_check_due(self, now: float | None = None) -> bool:
        """Se a verificação ao iniciar deve consultar o GitHub: no máximo uma vez por dia (a
        API aceita 60 consultas por hora por IP, e uma atualização não sai a cada abertura)."""
        try:
            last = float(self._get("updates/last_check"))
        except (TypeError, ValueError):
            return True
        elapsed = (time.time() if now is None else now) - last
        return not 0 <= elapsed < 24 * 60 * 60  # relógio voltou atrás: consulta

    def set_last_update_check(self, when: float | None = None) -> None:
        self._set("updates/last_check", str(time.time() if when is None else when))

    # -- anotações (M27) ----------------------------------------------------------

    def annotation_author(self) -> str | None:
        """O autor das anotações novas, ou None se ainda não foi escolhido (usa o do sistema)."""
        value = self._get("annotations/author")
        return None if value is None else str(value)

    def set_annotation_author(self, author: str) -> None:
        self._set("annotations/author", author)

    # -- menu de aplicativos do Linux (AppImage) -----------------------------------

    def app_menu_offered(self) -> bool:
        """Se o AppImage já perguntou se deve aparecer no menu de aplicativos (pergunta uma vez)."""
        return str(self._get("linux/app_menu_offered", "false")).lower() == "true"

    def set_app_menu_offered(self, offered: bool) -> None:
        self._set("linux/app_menu_offered", "true" if offered else "false")

    # -- atalhos de teclado (A18) -------------------------------------------------

    def shortcut(self, command: str) -> str | None:
        """Atalho escolhido para `command` ("" = nenhum), ou None se ficou o de fábrica."""
        value = self._get(f"shortcuts/{command}")
        return None if value is None else str(value)

    def set_shortcut(self, command: str, keys: str | None) -> None:
        key = f"shortcuts/{command}"
        if keys is not None:
            self._set(key, keys)
        elif self._settings is None:
            self._memory.pop(key, None)
        else:
            self._settings.remove(key)

    # -- assinatura e iniciais (A04) ----------------------------------------------

    def saved_image(self, kind: str) -> bytes:
        """PNG/JPEG guardado para `kind` ("signature" ou "initials"), ou b"" se não houver."""
        value = self._get(f"fill_sign/{kind}")
        return bytes(value) if value else b""

    def set_saved_image(self, kind: str, data: bytes) -> None:
        self._set(f"fill_sign/{kind}", data)

    def text_size(self) -> int:
        """A letra, em pt, do texto e das marcas postos com um clique (Preencher e botão direito)."""
        try:
            return int(self._get("fill_sign/text_size", 12))
        except (TypeError, ValueError):
            return 12

    def set_text_size(self, size: int) -> None:
        self._set("fill_sign/text_size", size)

    def night_mode(self) -> bool:
        """Páginas escuras no visualizador (as cores do documento invertidas, só na tela)."""
        return str(self._get("viewer/night", "false")).lower() == "true"

    def set_night_mode(self, enabled: bool) -> None:
        self._set("viewer/night", "true" if enabled else "false")

    def print_actual_size(self) -> bool:
        """Imprimir no tamanho real (100%) em vez de ajustar a página ao papel."""
        return str(self._get("print/actual_size", "false")).lower() == "true"

    def set_print_actual_size(self, enabled: bool) -> None:
        self._set("print/actual_size", "true" if enabled else "false")

    def print_per_sheet(self) -> int:
        """Páginas do documento em cada folha impressa: 1, 2 ou 4."""
        try:
            value = int(self._get("print/per_sheet", 1))
        except (TypeError, ValueError):
            return 1
        return value if value in (1, 2, 4) else 1

    def set_print_per_sheet(self, count: int) -> None:
        self._set("print/per_sheet", count)

    def text_color(self) -> str:
        """A cor (hexadecimal, sem "#") do texto escrito com um clique."""
        return str(self._get("fill_sign/text_color", "000000"))

    def set_text_color(self, color: str) -> None:
        self._set("fill_sign/text_color", color)


_current = Preferences()


def preferences() -> Preferences:
    return _current


def use_preferences(prefs: Preferences) -> None:
    """A janela principal instala as preferências ligadas ao QSettings do app."""
    global _current
    _current = prefs


def start_folder(path: str | None = None) -> str:
    """Pasta inicial para um diálogo de arquivo: a de `path`, se houver, senão a última
    usada."""
    if path:
        return path
    return preferences().last_folder()


def remember_folder_of(path: str) -> None:
    if path:
        target = Path(path)
        preferences().set_last_folder(str(target if target.is_dir() else target.parent))
