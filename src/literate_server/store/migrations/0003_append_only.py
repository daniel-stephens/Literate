"""The log tables and ``document_versions`` refuse ``UPDATE`` and ``DELETE`` (AGENTS.md §4): a
trigger raises before any row changes, whoever writes, the ORM or plain SQL. ``TRUNCATE`` is not
refused: it is an administrator's command (and how the test database is emptied), not a write."""

from django.db import migrations

APPEND_ONLY = (
    "log_decisions",
    "log_answers",
    "log_chat",
    "log_events",
    "log_costs",
    "log_retrievals",
    "log_studies",
    "log_appraisals",
    "document_versions",
)

FUNCTION = """
CREATE FUNCTION literate_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % refused', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END $$;
"""

TRIGGER = (
    "CREATE TRIGGER {0}_append_only BEFORE UPDATE OR DELETE ON {0} "
    "FOR EACH ROW EXECUTE FUNCTION literate_refuse_change();"
)


class Migration(migrations.Migration):
    dependencies = [("store", "0002_logs_and_versions")]

    operations = [
        migrations.RunSQL(FUNCTION, "DROP FUNCTION literate_refuse_change();"),
        *(
            migrations.RunSQL(
                TRIGGER.format(table), f"DROP TRIGGER {table}_append_only ON {table};"
            )
            for table in APPEND_ONLY
        ),
    ]
