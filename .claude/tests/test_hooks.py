"""Tests locaux du câblage Claude Code. Aucune commande de l'événement Bash ne tourne."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]
BLOCKED = 2


class HookTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "Projet Perso"
        self.cwd = self.root / "app"
        self.cwd.mkdir(parents=True)
        shutil.copytree(ROOT / ".claude/hooks", self.root / ".claude/hooks")
        shutil.copyfile(ROOT / "pyproject.toml", self.root / "pyproject.toml")

    def run_hook(self, tool: str, **inputs: str) -> subprocess.CompletedProcess[str]:
        event = "PreToolUse" if tool == "Bash" else "PostToolUse"
        (group,) = HOOKS[event]
        assert re.search(group["matcher"], tool)
        (hook,) = group["hooks"]
        assert hook["command"] == "python3"
        python = shutil.which(hook["command"])
        assert python is not None
        payload = {
            "hook_event_name": event,
            "tool_name": tool,
            "cwd": str(self.cwd),
            "tool_input": inputs,
        }
        args = [arg.replace("${CLAUDE_PROJECT_DIR}", str(self.root)) for arg in hook["args"]]
        return subprocess.run(  # noqa: S603
            [python, *args],
            cwd=self.cwd,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "PATH": ""},
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=hook["timeout"],
            check=False,
        )

    def test_block(self) -> None:
        for cmd in (
            "git push --force origin main",
            "git -C app push origin HEAD:main -f",
            "git push origin +HEAD:refs/heads/main",
            "git push --force-with-lease origin main",
            'bash -c "git push -f origin main"',
            "git reset --hard && docker compose -f dev.yml down --volumes",
            "docker compose down -v",
            "uv run alembic downgrade base",
            "uv run alembic -c alembic.ini downgrade base",
            "sudo rm -fr -- /",
            "rm -r -f .",
            "rm --recursive --force ./*",
            "git status\nrm -rf *",
            'psql -c "drop database pos"',
            'echo "DROP DATABASE pos" | psql',
            'psql -c \'Delete   from "public"."sales"\'',
            'psql -c "TRUNCATE TABLE sales CASCADE"',
            'psql -c "TRUNCATE TABLE products, public.sales"',
        ):
            with self.subTest(cmd=cmd):
                result = self.run_hook("Bash", command=cmd)
                assert result.returncode == BLOCKED, result.stderr
                assert "bloquée" in result.stderr
                assert cmd not in result.stderr

    def test_missing_command(self) -> None:
        assert self.run_hook("Bash").returncode == BLOCKED
        assert HOOKS["PreToolUse"][0]["hooks"][0]["onFailure"] == "block"

    def test_ask(self) -> None:
        for cmd in (
            "git reset --hard",
            "uv run alembic downgrade -1",
            "psql -c 'DROP TABLE tmp'",
            "git push -f",
        ):
            with self.subTest(cmd=cmd):
                result = self.run_hook("Bash", command=cmd)
                assert result.returncode == 0, result.stderr
                output = json.loads(result.stdout)["hookSpecificOutput"]
                assert output["hookEventName"] == "PreToolUse"
                assert output["permissionDecision"] == "ask"

    def test_normal_permissions_unchanged(self) -> None:
        for cmd in (
            "git status",
            "git push origin main",
            "git push -f origin feature/main",
            "docker compose down",
            "rm -rf .pytest_cache",
            "rg 'DELETE FROM sales' tests",
            'echo "DROP DATABASE pos"',
            "psql -c 'DELETE FROM sales_archive'",
            "make lint && make type-check",
        ):
            with self.subTest(cmd=cmd):
                result = self.run_hook("Bash", command=cmd, description="rm -rf /")
                assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

    def install_ruff(self) -> None:
        binary = ROOT / ".venv/bin/ruff"
        assert binary.is_file(), "Exécuter make install avant les tests de formatage"
        dest = self.root / ".venv/bin/ruff"
        dest.parent.mkdir(parents=True)
        dest.symlink_to(binary)

    def test_format_from_subdirectory(self) -> None:
        self.install_ruff()
        path = self.cwd / "un fichier.py"
        for tool, name in (("Write", str(path)), ("Edit", path.name)):
            with self.subTest(tool=tool):
                path.write_text("import os\nx=  1\n")
                result = self.run_hook(tool, file_path=name)
                assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
                assert path.read_text() == "x = 1\n"

    def test_out_of_scope(self) -> None:
        self.install_ruff()
        outside = self.root.parent / "outside.py"
        link = self.cwd / "link.py"
        link.symlink_to(outside)
        for path in (outside, link, self.root / "alembic/versions/test.py", self.cwd / "text.md"):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x=  1\n")
                result = self.run_hook("Write", file_path=str(path))
                assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
                assert path.read_text() == "x=  1\n"

    def test_missing_ruff_reports_without_blocking(self) -> None:
        path = self.cwd / "example.py"
        path.write_text("x=  1\n")
        result = self.run_hook("Edit", file_path=path.name)
        assert result.returncode == 0
        output = json.loads(result.stdout)["hookSpecificOutput"]
        assert output["hookEventName"] == "PostToolUse"
        assert "Ruff absent" in output["additionalContext"]

    def test_ruff_error_does_not_expose_source(self) -> None:
        self.install_ruff()
        path = self.cwd / "broken.py"
        path.write_text("private_marker = (\n")
        result = self.run_hook("Edit", file_path=path.name)
        assert result.returncode == 0
        assert "private_marker" not in result.stdout + result.stderr
        assert "Échec Ruff" in json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


if __name__ == "__main__":
    unittest.main()
