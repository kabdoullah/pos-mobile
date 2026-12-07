"""Événements du catalogue dans store_activity_log (phase 9 de Business).

Revision ID: c0c200c8fae6
Revises: 261eda2b9f21
Create Date: 2026-12-07

Phase 9 de Ma Caisse Business (§11 du document de conception) : « qui a
modifié un produit ou un prix ? ». Un trigger AFTER INSERT OR UPDATE sur
products et categories écrit product_created / product_updated /
product_deleted / product_restored (idem category_*) dans le journal
immuable, avec pour acteur le membre de la requête (actor_member_of,
migration 5c1e8a2f4b90). Un seul point pour les routes directes, la synchro
et l'import.

- aucun événement quand seul le stock change (les ventes décrémentent
  current_stock) : le trigger ne porte que sur les colonnes suivies, et
  n'écrit rien si aucune n'a changé de valeur ;
- details en liste blanche : identifiant, nom, colonnes modifiées, prix de
  vente avant/après. Le prix d'achat n'apparaît que par son nom.

Downgrade : triggers et fonction retirés ; les événements déjà écrits
restent (journal immuable).

ATTENTION : SQL raw (fonction, triggers) non détecté par autogenerate.
Sauvegarde obligatoire avant application en production.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c0c200c8fae6"
down_revision: str | None = "261eda2b9f21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Colonnes suivies par table (premier argument du trigger : préfixe des événements).
_TRACKED = {
    "products": (
        "product",
        "name",
        "barcode",
        "selling_price",
        "purchase_price",
        "category_id",
        "min_stock",
        "image_version",
    ),
    "categories": ("category", "name"),
}


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION log_catalog_activity()
        RETURNS TRIGGER AS $$
        DECLARE
            kind    text := TG_ARGV[0];
            n       jsonb := to_jsonb(NEW);
            o       jsonb;
            changed text[] := ARRAY[]::text[];
            event   text;
            details jsonb;
            col     text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                event := kind || '_created';
            ELSE
                o := to_jsonb(OLD);
                IF NEW.deleted_at IS NOT NULL AND OLD.deleted_at IS NULL THEN
                    event := kind || '_deleted';
                ELSIF NEW.deleted_at IS NULL AND OLD.deleted_at IS NOT NULL THEN
                    event := kind || '_restored';
                END IF;
                FOR i IN 1 .. TG_NARGS - 1 LOOP
                    col := TG_ARGV[i];
                    IF n -> col IS DISTINCT FROM o -> col THEN
                        changed := array_append(changed, col);
                    END IF;
                END LOOP;
                IF event IS NULL THEN
                    IF cardinality(changed) = 0 THEN
                        RETURN NULL;
                    END IF;
                    event := kind || '_updated';
                END IF;
            END IF;

            details := jsonb_build_object(kind || '_id', NEW.id, 'name', NEW.name);
            IF TG_OP = 'UPDATE' THEN
                details := details || jsonb_build_object('changed', to_jsonb(changed));
                IF 'selling_price' = ANY(changed) THEN
                    details := details || jsonb_build_object(
                        'selling_price',
                        jsonb_build_object('old', o ->> 'selling_price', 'new', n ->> 'selling_price')
                    );
                END IF;
            ELSIF n ? 'selling_price' THEN
                details := details || jsonb_build_object('selling_price', n ->> 'selling_price');
            END IF;

            INSERT INTO store_activity_log (id, store_id, actor_member_id, event_type, details)
            VALUES (gen_random_uuid(), NEW.store_id, actor_member_of(NEW.store_id), event, details);
            RETURN NULL;
        END;
        $$ language 'plpgsql';
    """)
    for table, (kind, *columns) in _TRACKED.items():
        args = ", ".join(f"'{a}'" for a in (kind, *columns))
        cols = ", ".join((*columns, "deleted_at"))
        op.execute(f"""
            CREATE TRIGGER trg_{table}_activity
                AFTER INSERT OR UPDATE OF {cols} ON {table}
                FOR EACH ROW EXECUTE FUNCTION log_catalog_activity({args});
        """)


def downgrade() -> None:
    for table in _TRACKED:
        op.execute(f"DROP TRIGGER trg_{table}_activity ON {table};")
    op.execute("DROP FUNCTION log_catalog_activity();")
