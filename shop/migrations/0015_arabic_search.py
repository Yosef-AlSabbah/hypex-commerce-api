from django.db import migrations

# English rules for words in Latin letters, and Arabic ones for the rest. The Arabic rules leave other scripts alone.
CONFIGURATION = """
    CREATE TEXT SEARCH CONFIGURATION shop_search (COPY = pg_catalog.arabic);
    ALTER TEXT SEARCH CONFIGURATION shop_search
        ALTER MAPPING FOR asciiword, asciihword, hword_asciipart WITH english_stem;
"""
# The expression of SEARCH_VECTOR in shop/utils.py
INDEX = """
    CREATE INDEX shop_product_search ON shop_product USING gin ((
        setweight(to_tsvector('{config}'::regconfig, COALESCE(name, '')), 'A')
        || setweight(to_tsvector('{config}'::regconfig, COALESCE(description, '')), 'B')
    ))"""


def replace_index(schema_editor, config):
    schema_editor.execute('DROP INDEX IF EXISTS shop_product_search')
    schema_editor.execute(INDEX.format(config=config))


def create(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(CONFIGURATION)
        replace_index(schema_editor, 'shop_search')


def drop(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        replace_index(schema_editor, 'english')
        schema_editor.execute('DROP TEXT SEARCH CONFIGURATION shop_search')


class Migration(migrations.Migration):
    dependencies = [
        ('shop', '0014_catalogue'),
    ]

    operations = [
        migrations.RunPython(create, drop, elidable=False),
    ]
