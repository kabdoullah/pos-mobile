"""PostToolUse · ne traiter que le fichier Python édité dans ce dépôt."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def notify(message: str) -> None:
    output = {"hookEventName": "PostToolUse", "additionalContext": message}
    print(json.dumps({"hookSpecificOutput": output}))


def main() -> None:
    event = json.load(sys.stdin)
    name = event["tool_input"]["file_path"]
    if not name.endswith(".py"):
        return
    path = (Path(event.get("cwd", ROOT)) / name).resolve()
    if not path.is_relative_to(ROOT) or not path.is_file() or path.suffix != ".py":
        return

    local = ROOT / ".venv/bin/ruff"
    ruff = str(local) if local.is_file() else shutil.which("ruff")
    if not ruff:
        notify(
            "Ruff absent. Installer les dépendances avec make install avant de vérifier le diff."
        )
        return

    # Ne pas synchroniser l'environnement uv à chaque édition ni afficher le code en erreur.
    failed = []
    for args in (["check", "--fix", "--no-unsafe-fixes"], ["format"]):
        result = subprocess.run(  # noqa: S603
            [ruff, *args, "--force-exclude", "--", str(path)],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        if result.returncode:
            failed.append(args[0])
    if failed:
        notify(f"Échec Ruff ({', '.join(failed)}). Vérifier le fichier édité avec make lint.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        notify("Formatage impossible. Vérifier l'événement PostToolUse et l'installation de Ruff.")
