from django.db import migrations


def seed_branch_calendar_ids(apps, schema_editor):
    Branch = apps.get_model('proprint3d', 'Branch')
    mapping = {
        'espana': '37e3ee0c5ed6a300b5677a8ca95b2c6e8f3470ae7bfa6f7ecbbb6aac339c6811@group.calendar.google.com',
        'canarias': 'b42cff7e2d2caf24dcc6ef036b02f44184364a21ae39aa4d62195cd273092c35@group.calendar.google.com',
    }
    for slug, cal_id in mapping.items():
        Branch.objects.filter(slug=slug, google_calendar_id='').update(google_calendar_id=cal_id)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('proprint3d', '0039_branch_google_calendar_id_and_more'),
    ]

    operations = [
        migrations.RunPython(seed_branch_calendar_ids, noop),
    ]
