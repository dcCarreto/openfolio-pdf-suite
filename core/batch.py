"""Processamento em lote (A05): a mesma operação aplicada a vários PDFs, um de cada vez.

Um arquivo que falha não interrompe o lote: o erro fica no resultado dele e o próximo
segue. Cancelar interrompe na hora (o arquivo em andamento não é gravado, como em qualquer
operação) e os já processados ficam na pasta de saída.

Com subpastas, a saída repete as pastas da entrada. PDFs protegidos entram com a senha
informada: a operação roda numa cópia sem senha, numa pasta temporária, e o resultado sai
protegido de novo com a mesma senha (que abre e dá acesso total; as restrições de uso do
original não são copiadas). Sem a senha, eles falham como antes, sem perder a proteção.
"""

import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .progress import OperationCancelled, Progress, ensure_progress

# operação(entrada, saída, progresso): o progresso só serve para checar o cancelamento.
FileOperation = Callable[[str, str, Progress], object]


@dataclass
class BatchFileResult:
    input_path: str
    output_path: str = ""  # vazio se falhou
    error: BaseException | None = None


def pdfs_in_folder(folder: str, subfolders: bool = False, skip: str | None = None) -> list[str]:
    """Os PDFs da pasta (e, com `subfolders`, das subpastas), em ordem alfabética. `skip` é uma
    pasta a deixar de fora (a de saída, quando fica dentro da de entrada)."""
    skipped = os.path.normcase(os.path.abspath(skip)) if skip else None
    found = []
    for path in Path(folder).rglob("*") if subfolders else Path(folder).iterdir():
        if not (path.is_file() and path.suffix.lower() == ".pdf"):
            continue
        if skipped and os.path.normcase(os.path.abspath(path)).startswith(skipped + os.sep):
            continue
        found.append(str(path))
    return sorted(found, key=str.lower)


def _is_encrypted(path: str) -> bool:
    from pypdf import PdfReader

    return PdfReader(path).is_encrypted


class BatchProcess:
    def run(
        self,
        input_paths: list[str],
        output_dir: str,
        operation: FileOperation,
        suffix: str,
        progress: Progress | None = None,
        password: str = "",
        base_dir: str | None = None,
    ) -> list[BatchFileResult]:
        """`base_dir`: a pasta de entrada, quando os arquivos vêm também das subpastas dela; a
        saída repete essas subpastas. `password`: a dos PDFs protegidos."""
        progress = ensure_progress(progress)
        if not input_paths:
            raise ValueError("Nenhum PDF para processar.")
        os.makedirs(output_dir, exist_ok=True)
        # Nunca grava por cima de um arquivo que já existe (nem de uma entrada), em cada pasta.
        used: dict[str, set[str]] = {}
        results = []
        for input_path in progress.steps(input_paths, message="Processando os arquivos"):
            folder = output_dir
            if base_dir is not None:
                relative = os.path.relpath(os.path.dirname(input_path), base_dir)
                folder = os.path.normpath(os.path.join(output_dir, relative)) if relative != os.curdir else output_dir
            if folder not in used:
                os.makedirs(folder, exist_ok=True)
                used[folder] = {name.lower() for name in os.listdir(folder)}
            stem = Path(input_path).stem
            name, counter = f"{stem}_{suffix}.pdf", 2
            while name.lower() in used[folder]:  # o Windows não diferencia maiúsculas
                name, counter = f"{stem}_{suffix} ({counter}).pdf", counter + 1
            used[folder].add(name.lower())
            output_path = os.path.join(folder, name)
            try:
                if password and _is_encrypted(input_path):
                    _run_protected(operation, input_path, output_path, password, progress.silent())
                else:
                    operation(input_path, output_path, progress.silent())
            except OperationCancelled:
                raise
            except Exception as exc:
                results.append(BatchFileResult(input_path, error=exc))
                continue
            results.append(BatchFileResult(input_path, output_path))
        return results


def _run_protected(operation: FileOperation, input_path: str, output_path: str, password: str, progress: Progress) -> None:
    """A operação numa cópia sem senha (temporária) e o resultado protegido com a mesma senha.
    Se a própria operação protege (Proteger com senha), o resultado dela fica como está."""
    from .protect import ProtectPDF, UnlockPDF

    with tempfile.TemporaryDirectory(prefix="openfolio-lote-") as work:
        unlocked, result = os.path.join(work, "aberto.pdf"), os.path.join(work, "resultado.pdf")
        UnlockPDF().run(input_path, unlocked, password)
        operation(unlocked, result, progress)
        if _is_encrypted(result):
            os.replace(result, output_path)
        else:
            ProtectPDF().run(result, output_path, password)
