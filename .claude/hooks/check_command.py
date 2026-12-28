"""PreToolUse · repérer les opérations à risque sans exécuter la commande reçue."""

import json
import re
import shlex
import sys
from collections.abc import Iterator
from itertools import chain


def commands(command: str) -> Iterator[list[str]]:
    # Conserver les arguments cités, y compris une requête SQL passée à psql -c.
    separators = ";&|()\n"
    lexer = shlex.shlex(command.replace("\\\n", ""), posix=True, punctuation_chars=separators)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words: list[str] = []
    for part in chain(lexer, ["\n"]):
        if part and all(char in separators for char in part):
            # Un exemple imprimé seul est inoffensif, mais une sortie peut alimenter psql.
            if words and (part == "|" or words[0] not in {"echo", "printf"}):
                yield words
            words = []
        else:
            words.append(part)


def block(reason: str) -> None:
    print(f"Commande bloquée. {reason}", file=sys.stderr)
    sys.exit(2)


def check_push(args: list[str]) -> str:
    force = any(
        arg.split("=")[0] in {"--force", "--force-with-lease", "--mirror"}
        or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", arg)
        for arg in args
    )
    for arg in args:
        target = arg.lstrip("+").split(":")[-1]
        if (force or arg.startswith("+")) and target in {"main", "refs/heads/main"}:
            block("Push forcé sur main interdit.")
    refs = [arg for arg in args if not arg.startswith("-")][1:]
    if force and (not refs or "--all" in args or "--mirror" in args):
        return "Vérifier la destination du push forcé. La branche main est protégée."
    return ""


def check_rm(args: list[str]) -> None:
    flags = "".join(arg[1:] for arg in args if re.fullmatch(r"-[a-zA-Z]+", arg))
    recursive = "r" in flags.lower() or "--recursive" in args
    if not recursive or ("f" not in flags and "--force" not in args):
        return
    for arg in args:
        if arg.startswith(("/", "*", "./*", "../", "~/", "$HOME", "$PWD", ".git/")) or arg in {
            ".",
            "./",
            "..",
            ".git",
            "~",
            ".*",
        }:
            block("Suppression récursive forcée sur une cible sensible ou trop large.")


def check_sql(text: str) -> None:
    sql = text.replace('"', "")
    if re.search(r"\bdrop\s+database\b", sql, re.I):
        block("Suppression manuelle de base interdite.")
    if re.search(
        r"\b(?:delete\s+from|truncate(?:\s+table)?)\s+"
        r"(?:(?:only\s+)?(?:\w+\.)?\w+\s*,\s*)*(?:only\s+)?(?:\w+\s*\.\s*)?sales\b",
        sql,
        re.I,
    ):
        block("Les ventes sont immuables.")


def check(words: list[str]) -> str:
    if words[0] in {"grep", "rg"}:
        return ""
    if words[0].rsplit("/", 1)[-1] in {"sh", "bash", "zsh"}:
        for index, flag in enumerate(words[1:-1], start=1):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", flag):
                return inspect_command(words[index + 1])
    text = " ".join(words)
    check_sql(text)
    if re.search(r"\balembic\b.*\bdowngrade\s+base\b", text):
        block("Retour à la base de toutes les migrations interdit.")
    if re.search(r"\bdocker(?:\s+|-)compose\b.*\bdown\b.*\s(?:-v|--volumes)\b", text):
        block("La suppression des volumes Compose efface les données PostgreSQL.")
    for index, word in enumerate(words):
        if word.rsplit("/", 1)[-1] == "rm":
            check_rm(words[index + 1 :])
            break

    if re.search(r"\bgit\b.*\bpush\b", text) and "push" in words:
        return check_push(words[words.index("push") + 1 :])
    if re.search(r"\bgit\b.*\breset\b.*\s--hard\b", text):
        return "Vérifier que le reset ne fera perdre aucun travail local."
    if re.search(r"\balembic\b.*\bdowngrade\b|\bDROP\s+TABLE\b", text, re.I):
        return "Vérifier la base cible et la possibilité de restauration avant cette opération."
    return ""


def inspect_command(command: str) -> str:
    # Une interdiction prime sur une confirmation, quel que soit l'ordre des commandes.
    reason = ""
    for words in commands(command):
        reason = check(words) or reason
    return reason


def main() -> None:
    try:
        command = json.load(sys.stdin)["tool_input"]["command"]
        if not isinstance(command, str) or not command.strip():
            raise ValueError
    except (KeyError, TypeError, ValueError):
        block("Entrée Bash absente ou invalide.")

    try:
        reason = inspect_command(command)
    except ValueError:
        reason = "Analyse Bash incomplète. Vérifier la commande avant exécution."
    if reason:
        output = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
        print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
