#!/usr/bin/env bash
# Sauvegarde chiffrée de la base : pg_dump → GPG → copie locale + Backblaze B2.
#
# Usage : scripts/backup-now.sh [manual|daily]   (défaut : manual)
# À lancer avant toute migration en production (voir docs/runbook.md).
#
# Réglages (environnement, sinon .env du dépôt) :
#   BACKUP_GPG_RECIPIENT  clé publique de chiffrement (la clé privée n'est jamais sur le VPS)
#   BACKUP_RCLONE_DEST    destination rclone, ex. b2:pos-backups
#   BACKUP_DIR            copie locale, défaut $HOME/backups
#   COMPOSE_ARGS          arguments docker compose supplémentaires (tests)
#
# Affiche le chemin du fichier créé sur la sortie standard.
set -euo pipefail
umask 077

cd "$(dirname "$0")/.."

kind="${1:-manual}"
case "$kind" in
    manual | daily) ;;
    *) echo "Usage : $0 [manual|daily]" >&2; exit 2 ;;
esac

# Variables BACKUP_* du .env, sans écraser celles déjà définies.
if [[ -f .env ]]; then
    while IFS='=' read -r key value; do
        case "$key" in
            BACKUP_GPG_RECIPIENT | BACKUP_RCLONE_DEST | BACKUP_DIR)
                [[ -n "${!key:-}" ]] || export "$key=$value" ;;
        esac
    done < <(grep -E '^BACKUP_[A-Z_]+=' .env || true)
fi

: "${BACKUP_GPG_RECIPIENT:?BACKUP_GPG_RECIPIENT manquant}"
: "${BACKUP_RCLONE_DEST:?BACKUP_RCLONE_DEST manquant}"
backup_dir="${BACKUP_DIR:-$HOME/backups}/$kind"
read -ra compose_args <<< "${COMPOSE_ARGS:-}"

gpg --batch --list-keys "$BACKUP_GPG_RECIPIENT" > /dev/null 2>&1 \
    || { echo "Clé GPG introuvable : $BACKUP_GPG_RECIPIENT" >&2; exit 1; }

mkdir -p "$backup_dir"
out="$backup_dir/pos-$(date -u +%Y-%m-%dT%H%M%SZ).dump.gpg"
partial="$out.partial"
trap 'rm -f "$partial"' EXIT

# Le dump n'existe jamais en clair sur le disque.
docker compose ${compose_args[@]+"${compose_args[@]}"} exec -T postgres pg_dump -U pos -Fc pos \
    | gpg --batch --yes --trust-model always \
        --encrypt --recipient "$BACKUP_GPG_RECIPIENT" --output "$partial"
mv "$partial" "$out"

rclone copy "$out" "$BACKUP_RCLONE_DEST/$kind/"

echo "$out"
