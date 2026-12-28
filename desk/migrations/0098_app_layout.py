from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("desk", "0097_holiday_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="metaapp",
            name="layout",
            field=models.JSONField(blank=True, default=dict, null=True),
        ),
    ]
