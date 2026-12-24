"""Attempts (H13-4): a project may be an attempt of another, from a branch point. Two nullable
columns on ``projects``, which is not an append-only table; no row of any table is changed."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("store", "0005_members")]

    operations = [
        migrations.AddField(
            model_name="project",
            name="attempt_of",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="attempts",
                to="store.project",
            ),
        ),
        migrations.AddField(
            model_name="project",
            name="branch_point",
            field=models.IntegerField(null=True),
        ),
    ]
