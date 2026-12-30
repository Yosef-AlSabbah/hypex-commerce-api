"""Compare the responses of the API with its OpenAPI description. The tests do this for every request."""

import re
from functools import lru_cache

from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.settings import patched_settings
from jsonschema import Draft202012Validator


def close_objects(schema):
    """Prepare for JSON Schema. A property that is not described is a mistake too."""
    if isinstance(schema, dict):
        if schema.pop('nullable', False) is True and 'type' in schema:
            schema['type'] = [schema['type'], 'null']
        if 'object' in (schema.get('type') or ()) and 'properties' in schema:
            schema.setdefault('additionalProperties', False)
        for value in schema.values():
            close_objects(value)
    elif isinstance(schema, list):
        for value in schema:
            close_objects(value)


@lru_cache(maxsize=1)
def get_description():
    """The description of the API, and its paths as patterns. Fixed paths come before those with parameters."""
    # From version 3.1 on, OpenAPI uses the standard JSON Schema.
    with patched_settings({'OAS_VERSION': '3.1.0'}):
        description = SchemaGenerator().get_schema(request=None, public=True)
    close_objects(description['components']['schemas'])
    close_objects(description['paths'])
    paths = [
        (re.compile(re.sub(r'\\{\w+\\}', '[^/]+', re.escape(path)) + '$'), operations)
        for path, operations in sorted(description['paths'].items(), key=lambda item: item[0].count('{'))
    ]
    return description, paths


def check_response(method, path, response):
    """Raise AssertionError if the description of the API does not allow this response."""
    description, paths = get_description()
    operations = next((operations for pattern, operations in paths if pattern.match(path)), None)
    if operations is None or path.startswith('/api/schema/'):
        return
    operation = operations.get(method.lower())
    if operation is None:
        assert response.status_code in (401, 403, 404, 405, 429), f'{method} {path} is not described.'
        return
    code = str(response.status_code)
    expected = operation['responses'].get(code)
    assert expected is not None, f'{method} {path} answered with {code}, which is not described.'
    schema = expected.get('content', {}).get('application/json', {}).get('schema')
    if schema is None:
        assert not response.content, f'{method} {path} answered {code} with a body, which is not described.'
        return
    validator = Draft202012Validator({**schema, 'components': description['components']})
    errors = [f'{error.json_path}: {error.message[:300]}' for error in validator.iter_errors(response.json())]
    assert not errors, f'{method} {path} ({code}) differs from its description:\n' + '\n'.join(errors[:5])
